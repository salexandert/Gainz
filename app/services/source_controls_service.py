"""Source coverage and non-destructive duplicate investigations."""
import hashlib
import json
import math
import os
from datetime import timezone
from collections import defaultdict
from functools import lru_cache

import pandas as pd


@lru_cache(maxsize=24)
def _source_rows(path, modified, size, header_row=None, data_start_row=None, mapping_json='{}'):
    import parsers
    mapping = json.loads(mapping_json or '{}')
    analysis = parsers.analyze_csv_import(path, header_row=header_row, data_start_row=data_start_row,
                                         column_mapping=mapping or None)
    rows = analysis.get('_normalized_rows')
    if rows:
        return rows
    header = analysis.get('header_row', 1)
    start = analysis.get('data_start_row', header + 1)
    raw = pd.read_csv(path, skiprows=header - 1, dtype=str, keep_default_na=False)
    raw = raw.iloc[max(start - header - 1, 0):].reset_index(drop=True)
    raw['__gainz_source_row__'] = range(start, start + len(raw))
    transforms = {'cashapp': parsers.transform_cashapp_to_standard,
                  'coinbase': parsers.transform_coinbase_to_standard,
                  'gdax': parsers.transform_gdax_to_standard}
    frame = (parsers.transform_generic_to_standard(raw, column_mapping=mapping) if mapping else
             transforms.get(analysis.get('detected_format'), parsers.transform_generic_to_standard)(raw))
    if not parsers.STANDARD_IMPORT_COLUMNS.issubset(frame.columns):
        raise ValueError('Source needs its original column mapping to check coverage.')
    return frame.astype(object).where(pd.notna(frame), None).to_dict(orient='records')


def _number(value):
    from parsers import parse_money_value
    if value is None or not str(value).strip() or not any(character.isdigit() for character in str(value)):
        return None
    try:
        number = float(parse_money_value(value))
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _row_number(value):
    try:
        return str(int(float(value)))
    except (ValueError, TypeError):
        return str(value or '')


def _event_key(row):
    return (_row_number(row.get('Source Row')), str(row.get('Source Leg') or ''),
            str(row.get('Asset Type') or '').upper())


def _item_source(item):
    source = str(item.source)
    prefix = 'Gainz professional documented disposition from '
    return source[len(prefix):].strip() if source.startswith(prefix) else source


def source_digest_conflicts(receipts, path, digest):
    return any(str(row.get('source')) == path and row.get('source_sha256')
               and row['source_sha256'] != digest for row in receipts)


def source_coverage(transactions):
    from flask import g, has_request_context
    if not has_request_context():
        return _build_source_coverage(transactions)
    key = (id(transactions), getattr(transactions, 'revision_num', 0), len(transactions.transactions),
           len(getattr(transactions, 'import_receipts', [])))
    cached = getattr(g, '_source_coverage_cache', None)
    if cached and cached[0] == key:
        return cached[1]
    result = _build_source_coverage(transactions)
    g._source_coverage_cache = (key, result)
    return result


def _build_source_coverage(transactions):
    from parsers import FIAT_EXCLUSION_REASON, _file_sha256
    items = list(transactions.transactions)
    receipts = getattr(transactions, 'import_receipts', []) or []
    paths = {_item_source(item) for item in items} | {str(row.get('source')) for row in receipts}
    retained_ids = {str(item.uid) for item in items}
    output = []
    for source in sorted(paths):
        if not source.lower().endswith('.csv'):
            continue
        result = {'source': source, 'name': os.path.basename(source), 'assets': [], 'issues': []}
        try:
            stat = os.stat(source)
            if source_digest_conflicts(receipts, source, _file_sha256(source)):
                reason = 'The retained CSV differs from its saved import receipt. Locate the original file before relying on this revision.'
                output.append({**result, 'status': reason, 'source_rows': None, 'normalized_legs': None,
                               'pending_legs': None, 'issues': [{'reason': reason, 'source_wide': True}]})
                continue
            settings = next((row for row in reversed(receipts) if str(row.get('source')) == source), {})
            header = int(float(settings['header_row'])) if settings.get('header_row') else None
            start = int(float(settings['data_start_row'])) if settings.get('data_start_row') else None
            rows = _source_rows(source, stat.st_mtime_ns, stat.st_size, header, start,
                                settings.get('column_mapping_json') or '{}')
        except (OSError, ValueError, KeyError):
            output.append({**result, 'status': 'Source coverage unavailable; review mapping or re-import',
                           'source_rows': None, 'normalized_legs': None, 'pending_legs': None})
            continue
        retained = defaultdict(list)
        for item in items:
            if _item_source(item) == source:
                retained[(_row_number(getattr(item, 'source_row', '')),
                          str(getattr(item, 'source_leg', '') or ''), item.symbol)].append(item)
        excluded = {(_row_number(row.get('source_row')), str(row.get('asset') or '').upper()): row
                    for row in receipts if str(row.get('source')) == source and row.get('outcome') == 'Skipped'}
        totals = defaultdict(lambda: {'source_quantity': 0., 'retained_quantity': 0., 'excluded_quantity': 0.,
                                      'pending_quantity': 0., 'source_net_usd': 0., 'retained_net_usd': 0.,
                                      'excluded_net_usd': 0., 'pending_net_usd': 0., 'unknown_values': 0})
        counts = defaultdict(int)
        row_states = defaultdict(set)
        for row in rows:
            key = _event_key(row)
            matches = retained.get(key, [])
            # Legacy receipts predate leg metadata; only accept a unique source-row match.
            if not matches:
                matches = [item for group_key, group in retained.items() if not group_key[1] and group_key[0] == key[0]
                           and group_key[2] == key[2] for item in group]
            quantity = abs(_number(row.get('Asset Amount')) or 0)
            value = _number(row.get('Net USD'))
            if value is None:
                spot = _number(row.get('USD Spot'))
                value = abs(spot * quantity) if spot is not None else None
            bucket = totals[key[2] or 'Unknown']
            bucket['source_quantity'] += quantity
            if value is None:
                bucket['unknown_values'] += 1
            else:
                bucket['source_net_usd'] += abs(value)
            if len(matches) == 1:
                state = 'retained'
                row_state = 'imported'
                bucket['retained_quantity'] += matches[0].quantity
                bucket['retained_net_usd'] += abs(_number(getattr(matches[0], 'net_usd_total', None))
                                                    or matches[0].usd_total)
            elif (key[0], key[2]) in excluded:
                state = 'excluded'
                receipt = excluded[(key[0], key[2])]
                if str(receipt.get('duplicate_of_uid') or '') in retained_ids:
                    row_state = 'duplicate'
                elif receipt.get('reason') == FIAT_EXCLUSION_REASON:
                    row_state = 'intentional'
                else:
                    row_state = 'unresolved'
                    result['issues'].append({'source_row': key[0], 'asset': key[2], 'quantity': quantity,
                                             'reason': receipt.get('reason') or 'Exclusion is not verified'})
                bucket['excluded_quantity'] += quantity
                bucket['excluded_net_usd'] += abs(value or 0)
            else:
                state = 'pending'
                row_state = 'unresolved'
                bucket['pending_quantity'] += quantity
                bucket['pending_net_usd'] += abs(value or 0)
                result['issues'].append({'source_row': key[0], 'asset': key[2], 'quantity': quantity,
                           'reason': 'No unique retained event or exclusion receipt'})
            counts[state] += 1
            row_states[key[0]].add(row_state)
        # Count a swap once, and never hide a missing leg behind its retained partner.
        priority = ('unresolved', 'imported', 'duplicate', 'intentional')
        row_counts = dict.fromkeys(priority, 0)
        for states in row_states.values():
            row_counts[next(state for state in priority if state in states)] += 1
        result['row_counts'] = row_counts
        result.update(source_rows=len({str(row.get('Source Row', index)) for index, row in enumerate(rows)}),
                      normalized_legs=len(rows), retained_legs=counts['retained'],
                      excluded_legs=counts['excluded'], pending_legs=counts['pending'])
        for symbol, bucket in sorted(totals.items()):
            bucket['asset'] = symbol
            bucket['quantity_difference'] = bucket['source_quantity'] - sum(bucket[f'{state}_quantity'] for state in ('retained', 'excluded', 'pending'))
            bucket['net_usd_difference'] = bucket['source_net_usd'] - sum(bucket[f'{state}_net_usd'] for state in ('retained', 'excluded', 'pending'))
            result['assets'].append(bucket)
        result['status'] = 'Accounted for; exclusions still need review' if counts['excluded'] else 'Source coverage agrees'
        if row_counts['unresolved'] or any(abs(row['quantity_difference']) > 1e-8 or abs(row['net_usd_difference']) > .02 for row in result['assets']):
            result['status'] = 'Source coverage needs review'
        output.append(result)
    return output


def duplicate_candidates(transactions, include_reviewed=False):
    """Similarity creates a question, never an exclusion. Different IDs in one file remain distinct."""
    groups = defaultdict(list)
    for item in transactions.transactions:
        if item.trans_type in {'buy', 'sell', 'send', 'receive'}:
            groups[(item.symbol, item.trans_type)].append(item)
    candidates = []
    def timestamp(item):
        value = item.time_stamp
        return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value
    for rows in groups.values():
        rows.sort(key=timestamp)
        for index, left in enumerate(rows):
            for right in rows[index + 1:]:
                seconds = abs((timestamp(right) - timestamp(left)).total_seconds())
                if seconds > 300:
                    break
                if str(left.source) == str(right.source):
                    continue
                if abs(left.quantity - right.quantity) > max(1e-8, min(left.quantity, right.quantity) * .0001):
                    continue
                identity = '|'.join(sorted([left.uid, right.uid]))
                item_id = 'source-duplicate-' + hashlib.sha256(identity.encode()).hexdigest()[:24]
                review = transactions.get_work_order_review(item_id) or {}
                if review.get('decision') and not include_reviewed:
                    continue
                def detail(item):
                    return {'uid': item.uid, 'source': os.path.basename(str(item.source)), 'source_path': str(item.source),
                            'row': getattr(item, 'source_row', None), 'id': getattr(item, 'source_transaction_id', ''),
                            'date': str(item.time_stamp), 'type': item.trans_type, 'asset': item.symbol,
                            'quantity': item.quantity, 'gross_usd': getattr(item, 'gross_usd_total', None),
                            'fee_usd': getattr(item, 'fee', None), 'net_usd': item.net_usd_total}
                candidates.append({'item_id': item_id, 'left': detail(left), 'right': detail(right),
                                   'seconds_apart': seconds, 'review': review})
    return candidates


def record_duplicate_decision(transactions, item_id, decision, note):
    candidate = next((row for row in duplicate_candidates(transactions, True) if row['item_id'] == item_id), None)
    if not candidate or decision not in {'keep_both', 'needs_research'}:
        raise ValueError('Review a current candidate and choose a displayed decision.')
    if not str(note or '').strip():
        raise ValueError('Record the evidence or reason for this decision.')
    current = candidate.get('review') or {}
    state = 'resolved' if decision == 'keep_both' else 'needs_research'
    if current.get('decision') == state and current.get('note') == note.strip():
        return transactions.revision_num
    previous = list(getattr(transactions, 'work_order_reviews', []) or [])
    transactions.set_work_order_review(item_id, decision=state,
                                       note=note, blocker_type='source_duplicate', asset=candidate['left']['asset'],
                                       source_file=candidate['left']['source_path'],
                                       calculation_receipt_json=json.dumps(candidate, default=str))
    try:
        transactions.save(description='Reviewed possible duplicate source events; no records deleted')
    except Exception:
        transactions.work_order_reviews = previous
        raise
    return transactions.revision_num
