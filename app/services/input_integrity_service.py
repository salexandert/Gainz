"""Source interpretation and completeness gates, separate from arithmetic checks."""
import os
from functools import lru_cache


@lru_cache(maxsize=24)
def _native_source_rows(path, modified, size):
    from parsers import analyze_csv_import
    try:
        analysis = analyze_csv_import(path)
        if analysis.get('detected_format') != 'coinbase_raw':
            return {}
        return {
            (int(row['Source Row']), str(row.get('Asset Type')), str(row.get('Source Leg'))): row
            for row in analysis.get('_normalized_rows', [])
            if row.get('Source Row') is not None
        }
    except (OSError, ValueError, KeyError):
        return {}


def input_integrity_issues(transactions, asset=None, year=None):
    """Never repair old interpretations silently; expose a source-backed repair task."""
    issues = []
    items = list(getattr(transactions, 'transactions', []) or [])
    directed = {str(row.get('target_transaction_uid')) for row in getattr(transactions, 'work_order_reviews', [])
                if row.get('calculation_applied') == 'Yes'}
    for item in items:
        if asset and item.symbol != asset:
            continue
        if year and item.time_stamp.year != int(year) and not (
            item.trans_type in {'buy', 'receive'} and item.time_stamp.year < int(year)
        ):
            continue
        reason = ''
        kind = 'arithmetic'
        if getattr(item, 'input_reliability_status', '') == 'BLOCKING':
            reason = 'Source quantity and economic value failed consistency checks.'
        elif getattr(item, 'economics_warning', ''):
            reason = item.economics_warning
            kind = 'valuation'
        if item.trans_type == 'sell' and str(item.uid) not in directed and str(getattr(item, 'economics_source', '')).startswith('Coinbase raw'):
            original = str(getattr(item, 'source_event_type', '') or '').lower()
            if not original and os.path.isfile(str(item.source)):
                stat = os.stat(item.source)
                native = _native_source_rows(str(item.source), stat.st_mtime_ns, stat.st_size)
                source_row = native.get((int(getattr(item, 'source_row', 0) or 0), item.symbol, 'disposed'), {})
                original = str(source_row.get('Source Event Type') or '').lower()
            original = original or str(getattr(item, 'source_notes', '')).lower()
            if any(term in original for term in ('send', 'withdraw', 'transfer')):
                reason = 'An earlier importer treated a transfer as a sale. Review the original event and correct or re-import this source; keep any recorded professional decision.'
                kind = 'classification'
        if reason:
            issues.append({
                'source_file': item.source, 'source_row': getattr(item, 'source_row', None),
                'source_transaction_id': getattr(item, 'source_transaction_id', ''),
                'asset': item.symbol, 'quantity': item.quantity, 'date': str(item.time_stamp),
                'kind': kind, 'reason': reason, 'input_reliability_status': 'BLOCKING',
            })
    for receipt in getattr(transactions, 'import_receipts', []) or []:
        if receipt.get('outcome') != 'Skipped' or 'Duplicate or companion-source' not in str(receipt.get('reason', '')):
            continue
        identity = str(receipt.get('source_transaction_id') or '')
        if not identity or any(str(getattr(item, 'source_transaction_id', '')) == identity
                               and item.symbol == receipt.get('asset') for item in items):
            continue
        if asset and receipt.get('asset') != asset:
            continue
        issues.append({
            **receipt, 'source_file': receipt.get('source'), 'kind': 'completeness',
            'reason': 'A source row with a distinct transaction ID was excluded by the earlier duplicate detector. Restore the original source row before relying on totals.',
            'input_reliability_status': 'BLOCKING',
        })
    from app.services.source_controls_service import source_coverage
    for source in source_coverage(transactions):
        for row in source.get('issues', []):
            if asset and not row.get('source_wide') and row.get('asset') != asset:
                continue
            if not any(str(existing.get('source_file')) == source['source']
                       and str(existing.get('source_row')) == str(row.get('source_row')) for existing in issues):
                issues.append({**row, 'source_file': source['source'], 'kind': 'completeness',
                               'input_reliability_status': 'BLOCKING'})
        for row in source.get('assets', []):
            if asset and row['asset'] != asset:
                continue
            if abs(row['quantity_difference']) > 1e-8 or abs(row['net_usd_difference']) > .02:
                issues.append({'source_file': source['source'], 'asset': row['asset'], 'kind': 'coverage',
                               'reason': 'Retained source quantities or values do not match the source coverage controls.',
                               'input_reliability_status': 'BLOCKING'})
    return issues


def calculation_scope(transactions, asset=None, year=None):
    issues = input_integrity_issues(transactions, asset=asset, year=year)
    sales = [item for item in getattr(transactions, 'transactions', []) or []
             if item.trans_type == 'sell' and (not asset or item.symbol == asset)
             and (not year or item.time_stamp.year == int(year))]
    unsupported = [item for item in sales if item.unlinked_quantity > 0.000000009]
    return {
        'status': 'Withheld: source repair needed' if issues else ('Incomplete supported portion' if unsupported else 'Linked records only; review readiness'),
        'source_issue_count': len(issues), 'sale_transaction_count': len(sales),
        'sales_missing_basis_count': len(unsupported),
        'excluded_quantities': {symbol: sum(item.unlinked_quantity for item in unsupported if item.symbol == symbol)
                                for symbol in sorted({item.symbol for item in unsupported})},
        'issues': issues,
    }
