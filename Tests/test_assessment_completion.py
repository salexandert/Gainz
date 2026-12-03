import datetime
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

import pytest

from Tests.test_import_and_exports import empty_transactions
from Tests.test_rebase_integrity import RAW_HEADERS, write_rows
from app.services.evidence_provenance_service import record_document_fact, document_facts, retract_document_fact
from app.services.source_controls_service import source_coverage, duplicate_candidates, record_duplicate_decision
from app.services.tax_evidence_service import get_tax_evidence_inventory_summary
from parsers import import_transactions
from transaction import Buy, Sell
from utils import get_stats_table_data, get_unrealized_chart_data


def test_source_coverage_accounts_for_rows_quantities_fees_and_reimport():
    data = empty_transactions()
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / 'synthetic_native.csv'
        write_rows(source, RAW_HEADERS, [
            ['2024-01-01 00:00:00 UTC', 'Buy', 'synthetic-buy', 'BTC', '.1', '101', '', '', '', ''],
            ['2024-02-01 00:00:00 UTC', 'Send', 'synthetic-send', '', '', '', 'BTC', '.01', '20', ''],
        ])
        import_transactions(str(source), data)
        row = source_coverage(data)[0]
        assert row['source_rows'] == 2
        assert row['retained_legs'] == 2
        assert row['pending_legs'] == 0
        assert row['assets'][0]['quantity_difference'] == pytest.approx(0)
        assert row['assets'][0]['net_usd_difference'] == pytest.approx(0)
        import_transactions(str(source), data)
        assert source_coverage(data)[0]['retained_legs'] == 2
        data.transactions.pop()
        # Exact re-import has a documented exclusion; its source amount is still accounted for.
        assert source_coverage(data)[0]['excluded_legs'] == 1
        data.import_receipts = []
        row = source_coverage(data)[0]
        assert row['pending_legs'] == 1
        assert row['issues'][0]['asset'] == 'BTC'


def test_ambiguous_cross_source_events_have_review_receipts_without_deletion():
    data = empty_transactions()
    left = Buy('BTC', .1, datetime.datetime(2024, 1, 1), 100, 'synthetic-one.csv')
    right = Buy('BTC', .1, datetime.datetime(2024, 1, 1, 0, 0, 37), 100, 'synthetic-two.csv')
    left.set_economics(fee=2, gross_usd_total=10, net_usd_total=12)
    data.transactions = [left, right]
    candidate = duplicate_candidates(data)[0]
    assert candidate['left']['fee_usd'] == 2
    assert candidate['left']['net_usd'] == 12
    record_duplicate_decision(data, candidate['item_id'], 'keep_both', 'Synthetic independent exchange orders.')
    assert len(data.transactions) == 2
    assert not duplicate_candidates(data)
    assert duplicate_candidates(data, True)[0]['review']['decision'] == 'resolved'
    from app.services.source_overlap_service import detect_source_overlaps
    assert not detect_source_overlaps(data)


def test_one_document_supports_multiple_years_and_field_provenance_without_tax_payment_invention():
    data = empty_transactions()
    document = data.set_tax_evidence_record(evidence_label='Synthetic multi-year account transcript')
    for year, field, value in [(2022, 'federal_filing_confirmed', ''), (2024, 'federal_filing_confirmed', ''),
                                (2024, 'account_balance', '0'), (2024, 'federal_liability', '1234')]:
        record_document_fact(data, document['evidence_id'], year, field, value,
                             'Federal account; all reported income', 'Page 2 line 3', 'Synthetic reviewer')
    rows = get_tax_evidence_inventory_summary(data)['rows']
    assert {row['year'] for row in rows} == {2022, 2024}
    assert all(row['filing_facts']['federal_filing_confirmed'] for row in rows)
    assert all('Form 8949 detail' in row['status'] for row in rows)
    assert all(not row['filing_facts']['payment_evidence_present'] for row in rows)
    assert data.tax_year_records == []
    assert len(document_facts(document)) == 4
    assert all(fact['source_locator'] == 'Page 2 line 3' for fact in document_facts(document))


def test_changed_document_invalidates_reviewed_facts_and_save_failures_roll_back():
    data = empty_transactions()
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / 'synthetic.txt'
        source.write_text('Synthetic transcript version one')
        record = data.set_tax_evidence_record(evidence_path=str(source))
        args = (data, record['evidence_id'], 2024, 'federal_filing_confirmed', '', 'Federal', 'Page 1', 'Reviewer')
        record_document_fact(*args)
        assert document_facts(record)[0]['active']
        source.write_text('Changed synthetic transcript version two')
        assert not document_facts(record)[0]['active']
        previous = record['reviewed_facts_json']
        with patch.object(data, 'save', side_effect=OSError('Synthetic save failure')):
            with pytest.raises(OSError):
                record_document_fact(*args)
        assert record['reviewed_facts_json'] == previous


def test_unreliable_inputs_suppress_expert_values_charts_and_model_results():
    from app.model.routes import _model_sale_payload
    data = empty_transactions()
    buy = Buy('BTC', 1, datetime.datetime(2024, 1, 1), 100, 'synthetic.csv')
    sale = Sell('BTC', .5, datetime.datetime(2024, 2, 1), 200, 'synthetic.csv')
    buy.economics_warning = 'Synthetic unresolved cost'
    data.transactions = [buy, sale]
    data.asset_objects = []
    stats = get_stats_table_data(data)[0]
    assert 'Withheld' in stats['total_purchased_usd']
    assert 'Withheld' in stats['total_profit_loss']
    assert get_unrealized_chart_data(data, 'BTC', 300)['points'] == []
    with pytest.raises(ValueError, match='Correct source'):
        _model_sale_payload(data, 'BTC', 300, quantity=.1)


def test_document_fact_schema_survives_saved_revision():
    data = empty_transactions()
    record = data.set_tax_evidence_record(evidence_label='Synthetic provenance')
    record_document_fact(data, record['evidence_id'], 2024, 'refund', '23.45', 'Federal', 'Page 3', 'Reviewer')
    # Exercise the same record loader used for saved local workbooks.
    from openpyxl import Workbook
    from transactions import TAX_EVIDENCE_RECORD_COLUMNS
    workbook = Workbook()
    sheet = workbook.create_sheet('Tax Evidence Records')
    sheet.append(TAX_EVIDENCE_RECORD_COLUMNS)
    sheet.append([record.get(key, '') for key in TAX_EVIDENCE_RECORD_COLUMNS])
    restored = data._load_tax_evidence_records(workbook)[0]
    assert document_facts(restored)[0]['value'] == 23.45


def test_retracting_incorrect_year_keeps_history_and_removes_filing_confirmation():
    data = empty_transactions()
    record = data.set_tax_evidence_record(evidence_label='Synthetic year correction')
    fact = record_document_fact(data, record['evidence_id'], 2026, 'federal_filing_confirmed', '',
                                'Federal', 'Page 1', 'Reviewer')
    retract_document_fact(data, record['evidence_id'], fact['fact_id'], 'Capture year was mistaken for tax year.', 'Reviewer')
    assert not document_facts(record)[0]['active']
    assert document_facts(record)[0]['retraction_reason']
    assert get_tax_evidence_inventory_summary(data)['rows'] == []


def test_advanced_mapping_is_preserved_for_source_coverage():
    data = empty_transactions()
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / 'synthetic_mapped.csv'
        write_rows(source, ['When', 'What', 'Coin', 'Units', 'Quote'],
                   [['2024-01-01', 'Buy', 'BTC', '.1', '100']])
        mapping = {'date': 'When', 'transaction_type': 'What', 'asset_type': 'Coin',
                   'asset_amount': 'Units', 'asset_price': 'Quote'}
        import_transactions(str(source), data, column_mapping=mapping)
        assert data.import_receipts[0]['column_mapping_json']
        assert source_coverage(data)[0]['retained_legs'] == 1


def test_opposing_short_long_differences_cannot_disappear_in_total_alignment():
    from utils import get_tax_filing_alignment_summary
    data = empty_transactions()
    buy = Buy('BTC', 1, datetime.datetime(2024, 1, 1), 100, 'synthetic.csv')
    sale = Sell('BTC', 1, datetime.datetime(2024, 6, 1), 200, 'synthetic.csv')
    sale.link_transaction(buy, 1)
    data.transactions = [buy, sale]
    data.set_tax_year_record(2024, 200, 100, 100, filing_status='Filed',
                             reported_short_gain_loss=50, reported_long_gain_loss=50,
                             totals_scope='all_capital_assets')
    row = get_tax_filing_alignment_summary(data)['rows'][0]
    assert row['difference_gain_loss'] == 0
    assert row['short_term_comparison']['difference'] == 50
    assert row['long_term_comparison']['difference'] == -50
    assert row['status'] != 'Aligned'


def test_warning_source_lookup_checks_each_file_once_not_once_per_transaction():
    from app.services.import_warning_service import _candidate_source_paths
    data = empty_transactions()
    data.transactions = [Buy('BTC', .01, datetime.datetime(2024, 1, 1), 100, 'synthetic.csv') for _ in range(1700)]
    with patch('app.services.import_warning_service.os.path.exists', return_value=True) as exists:
        assert len(_candidate_source_paths(data, 'synthetic.csv')) == 1
        assert exists.call_count <= 2


def test_import_completion_receipt_includes_saved_revision_but_not_preview():
    from app.import_transactions.routes import _public_import_response
    data = empty_transactions()
    data.revision_num = 23
    assert _public_import_response(data, {'imported_count': 1})['revision'] == 23
    assert 'revision' not in _public_import_response(data, {'native_preview_required': True})
