import copy
import hashlib
import json
import os

from app.services.import_service import ImportService
from app.services.auto_link_service import AutoLinkService
from app.services.source_controls_service import source_digest_conflicts
from parsers import import_transactions


def source_repair_candidates(transactions, changed_sources=None):
    """Offer only source-backed corrections, never overwrite professional direction."""
    items = list(getattr(transactions, 'transactions', []) or [])
    protected = {str(row.get('target_transaction_uid')) for row in
                 getattr(transactions, 'work_order_reviews', []) or []
                 if row.get('calculation_applied') == 'Yes' or str(row.get('professional_attestation') or '').lower() in {'yes', 'true', '1'}}
    paths = {str(item.source) for item in items}
    paths.update(str(row.get('source')) for row in getattr(transactions, 'import_receipts', []) or [])
    candidates = []
    for path in sorted(paths):
        if not os.path.isfile(path) or not path.lower().endswith('.csv'):
            continue
        try:
            analysis = ImportService(os.path.dirname(path)).analyze_import_file(path)
        except (OSError, ValueError):
            continue
        digest = analysis.get('_source_sha256')
        if source_digest_conflicts(getattr(transactions, 'import_receipts', []), path, digest):
            if changed_sources is not None:
                changed_sources.append(os.path.basename(path))
            continue
        rows = analysis.get('_normalized_rows') or []
        if not rows and analysis.get('detected_format') == 'cashapp':
            import pandas as pd
            from parsers import transform_cashapp_to_standard
            raw = pd.read_csv(path, skiprows=analysis['header_row'] - 1, dtype=str, keep_default_na=False)
            raw['__gainz_source_row__'] = range(analysis['data_start_row'], analysis['data_start_row'] + len(raw))
            normalized = transform_cashapp_to_standard(raw)
            rows = normalized.astype(object).where(pd.notna(normalized), None).to_dict(orient='records')
        for row in rows:
            identity = str(row.get('Source Transaction ID') or '')
            source_row = row.get('Source Row')
            symbol = row.get('Asset Type')
            expected_type = str(row.get('Transaction Type') or '').lower()
            matches = [item for item in items if str(item.source) == path
                       and item.symbol == symbol
                       and (str(getattr(item, 'source_transaction_id', '')) == identity if identity
                            else getattr(item, 'source_row', None) == source_row)
                       and getattr(item, 'source_leg', '') == str(row.get('Source Leg') or '')]
            target = matches[0] if len(matches) == 1 else None
            if target and target.trans_type == 'sell' and expected_type == 'send':
                if target.uid in protected or str(target.source).startswith('Gainz professional'):
                    continue
                reason = 'Earlier import treated a source Send/Withdrawal as a sale.'
            elif not target and identity and any(
                str(receipt.get('source')) == path and receipt.get('outcome') == 'Skipped'
                and receipt.get('reason') == 'Duplicate or companion-source activity already imported.'
                and not receipt.get('duplicate_of_uid')
                and str(receipt.get('source_transaction_id')) == identity
                for receipt in getattr(transactions, 'import_receipts', []) or []
            ) and not any(str(getattr(item, 'source_transaction_id', '')) == identity and item.symbol == symbol for item in items):
                reason = 'Distinct source transaction was excluded by the earlier duplicate detector.'
            else:
                continue
            payload = json.dumps([path, digest, source_row, identity, expected_type, getattr(target, 'uid', ''), row], sort_keys=True, default=str)
            candidates.append({
                'repair_id': hashlib.sha256(payload.encode()).hexdigest(),
                'source': path, 'source_name': os.path.basename(path),
                'source_row': source_row, 'identity': identity, 'asset': symbol,
                'quantity': row.get('Asset Amount'), 'gross_usd': row.get('Gross USD'),
                'fee_usd': row.get('Fee USD'), 'net_usd': row.get('Net USD'),
                'previous_type': getattr(target, 'trans_type', 'Excluded'),
                'corrected_type': expected_type, 'reason': reason,
                'target_uid': getattr(target, 'uid', ''), '_row': row,
                '_format': analysis.get('detected_format'),
                '_digest': digest,
            })
    return candidates


def apply_source_repair(transactions, repair_id):
    candidate = next((row for row in source_repair_candidates(transactions) if row['repair_id'] == repair_id), None)
    if not candidate:
        raise ValueError('This source changed or the correction no longer applies. Review the source again.')
    staged = copy.copy(transactions)
    staged.transactions = copy.deepcopy(transactions.transactions)
    target_uid = candidate['target_uid']
    staged.transactions = [item for item in staged.transactions if item.uid != target_uid]
    for item in staged.transactions:
        item.links = [link for link in item.links if getattr(link.buy, 'uid', '') != target_uid and getattr(link.sell, 'uid', '') != target_uid]
    staged.import_warnings = list(getattr(transactions, 'import_warnings', []) or [])
    staged.import_receipts = list(getattr(transactions, 'import_receipts', []) or [])
    staged.save = lambda description=None: None
    imported, _ = import_transactions(candidate['source'], staged, prepared_rows=[candidate['_row']], prepared_format=candidate['_format'])
    if imported != 1:
        raise ValueError('The source row could not be restored. No correction was applied.')
    new_receipts = [row for row in staged.import_receipts if str(row.get('source')) == candidate['source']
                    and row.get('source_row') == candidate['source_row']
                    and str(row.get('source_transaction_id', '')) == candidate['identity']]
    if len(new_receipts) != 1 or new_receipts[0].get('source_sha256') != candidate['_digest']:
        raise ValueError('Source verification failed. No correction was applied. Review the original file again.')
    staged.import_receipts = [row for row in transactions.import_receipts if not (
        str(row.get('source')) == candidate['source'] and str(row.get('source_row')) == str(candidate['source_row'])
        and str(row.get('source_transaction_id', '')) == candidate['identity'])] + new_receipts
    for row in new_receipts:
        row.update(repair_receipt=candidate['reason'], previous_type=candidate['previous_type'])
    recalculation = AutoLinkService().auto_link_unlinked_sales(staged, rebuild=True)
    for row in new_receipts:
        row['recalculation_revision'] = int(getattr(transactions, 'revision_num', 0) or 0) + 1
    previous = {key: getattr(transactions, key, None) for key in ('transactions', 'import_warnings', 'import_receipts')}
    try:
        for key in previous:
            setattr(transactions, key, getattr(staged, key))
        save_path = transactions.save(description='Restored source row / corrected transfer; rebuilt FIFO allocations')
    except Exception:
        for key, value in previous.items():
            setattr(transactions, key, value)
        raise
    return {'source_row': candidate['source_row'], 'asset': candidate['asset'], 'quantity': candidate['quantity'],
            'previous_type': candidate['previous_type'], 'corrected_type': candidate['corrected_type'],
            'gross_usd': candidate['gross_usd'], 'fee_usd': candidate['fee_usd'], 'net_usd': candidate['net_usd'],
            'revision': transactions.revision_num, 'save_path': save_path, 'recalculation': recalculation}
