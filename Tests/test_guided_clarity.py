import datetime
import json
from pathlib import Path

from Tests.test_cpa_review_brief import client
from app.export.routes import _review_queue_context
from transaction import Send


def test_holdings_gap_explains_amounts_and_omits_inapplicable_transfer_actions(client):
    data = client.application.config['transactions']
    with client.application.test_request_context('/export/review_queue?guided=1'):
        context = _review_queue_context(data, guided_scope=True)
        data.set_work_order_review(context['item']['item_id'], decision='needs_research', note='Synthetic unknown basis')
        next_context = _review_queue_context(data, guided_scope=True)
        assert next_context['index'] == 2
        assert next_context['unreviewed_count'] == 1
        assert next_context['deferred_count'] == 1
        item = next_context['item']
        assert item['holdings_comparison']['declared'] == '0'
        assert item['holdings_comparison']['calculated'] == '-0.25'
        assert item['holdings_comparison']['difference'] == '0.25'
        assert item['holdings_comparison']['has_missing_basis']
        assert not {'classify_documented_disposal', 'keep_owner_transfer'} & {row['value'] for row in next_context['choices']}
        data.transactions.append(Send('BTC', .1, datetime.datetime(2024, 3, 1), 100, 'Gainz App Manual Add'))
        with_send = _review_queue_context(data, item_id=item['item_id'], guided_scope=True)
        assert {'classify_documented_disposal', 'keep_owner_transfer'} <= {row['value'] for row in with_send['choices']}


def test_completed_queue_does_not_claim_it_moved_to_another_gap(client):
    data = client.application.config['transactions']
    with client.application.test_request_context('/export/review_queue?guided=1'):
        for row in _review_queue_context(data, guided_scope=True)['rows']:
            data.set_work_order_review(row['item_id'], decision='needs_research', note='Synthetic research')
    response = client.get('/export/review_queue?guided=1&saved=1')
    assert response.status_code == 200
    assert b'All guided items now have a recorded outcome' in response.data
    assert b'moved to the next unresolved item' not in response.data
    assert b'Continue to Tax Evidence' in response.data


def test_cutoff_results_do_not_claim_zero_holdings_today(client):
    data = client.application.config['transactions']
    data.set_tax_evidence_record(year=2024, evidence_type='review_scope', evidence_label='Synthetic cutoff',
                                 notes=json.dumps({'target_year': 2024, 'balance_cutoff': '2024-12-31'}))
    response = client.get('/results/?guided=1&question=review')
    assert response.status_code == 200
    assert b'You declared zero crypto holdings for 2024-12-31' in response.data
    assert b'You declared no current crypto holdings' not in response.data
    assert b'not confirmation it is still owned today' in response.data
    assert b'Only the supported portion of sales' in response.data


def test_holdings_scope_question_comes_before_quantity_instructions(client):
    data = client.application.config['transactions']
    data.asset_objects = []
    response = client.get('/holdings_accounting/?guided=1&mode=declare')
    assert response.status_code == 200
    assert b'Which year and balance date are you reconciling?' in response.data
    assert b'Question 1 of 2' in response.data
    assert b'hold today' not in response.data
    assert b'Use the bulk tool if one asset' not in response.data


def test_import_receipt_updates_completed_copy_and_hides_demo_choices():
    script = Path('app/base/static/assets/js/custom.js').read_text(encoding='utf-8')
    receipt = script.split('function gainzUpdateSourceReceipt(summary)', 1)[1].split('function gainzShowImportResult', 1)[0]
    assert '#import_source_heading' in receipt
    assert '#import_source_description' in receipt
    assert 'Source files in this review' in receipt
    assert '.removeClass("d-flex").prop("hidden", true)' in receipt
