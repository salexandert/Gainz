import csv
import datetime
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from Tests.test_import_and_exports import empty_transactions
from app import create_app
from app.extensions import db
from configs.config import config_dict
from app.services.audit_packet_service import AuditPacketService
from app.services.cpa_review_service import cpa_review_brief, cpa_review_markdown
from app.services.packet_plan_service import get_packet_preview, transaction_source_inventory
from app.services.evidence_provenance_service import record_document_fact
from transaction import Buy, Sell
from utils import get_audit_readiness_summary


def synthetic_case():
    data = empty_transactions()
    data.transactions = [Sell('BTC', .25, datetime.datetime(2024, 6, 1), 100, 'Gainz App Manual Add')]
    data.set_holdings('BTC', 0)
    return data


def test_unknown_basis_brief_names_the_year_quantity_and_records_to_request():
    data = synthetic_case()
    summary = cpa_review_brief(data, get_audit_readiness_summary(data))
    assert summary['status'] == 'Draft - not filing ready'
    assert [row['year'] for row in summary['years']] == [2024]
    year = summary['years'][0]
    assert year['status'] == 'Acquisition support incomplete'
    assert year['excluded_quantities'] == {'BTC': .25}
    assert year['sales_missing_basis_count'] == 1
    assert any(row['asset'] == 'BTC' and row['year'] == '2024' for row in summary['taxpayer_requests'])
    text = cpa_review_markdown(summary)
    assert 'not a filing approval' in text
    assert 'does not prove crypto acquisition basis' in text


def test_filing_fact_does_not_resolve_missing_basis_or_invent_tax_due():
    data = synthetic_case()
    record = data.set_tax_evidence_record(evidence_label='Synthetic account transcript')
    record_document_fact(data, record['evidence_id'], 2024, 'federal_filing_confirmed', '',
                         'Federal all income', 'Page 1', 'Synthetic reviewer')
    brief = cpa_review_brief(data, get_audit_readiness_summary(data))
    assert brief['years'][0]['filing_facts']['federal_filing_confirmed']
    assert brief['years'][0]['status'] == 'Acquisition support incomplete'
    assert 'tax_due' not in brief
    assert data.tax_year_records == []


def test_empty_case_has_no_invented_year_or_ready_claim():
    data = empty_transactions()
    brief = cpa_review_brief(data, get_audit_readiness_summary(data))
    assert brief['years'] == []
    assert brief['status'] == 'Draft - not filing ready'
    assert 'No tax years are established' in cpa_review_markdown(brief)


def test_missing_source_stays_in_preview_manifest_and_recovery_clears_warning(tmp_path):
    data = synthetic_case()
    source = tmp_path / 'synthetic_original.csv'
    data.transactions[0].source = str(source)
    readiness = get_audit_readiness_summary(data)
    preview = get_packet_preview(data, readiness, str(tmp_path))
    assert preview['copied_files_count'] == 0
    assert preview['missing_transaction_source_count'] == 1
    assert preview['is_draft']
    assert readiness['blocker_groups'][0]['key'] == 'missing_source_files'
    with patch('socket.socket.connect', side_effect=AssertionError('Network must stay offline')):
        packet = Path(AuditPacketService(tmp_path / 'packets', tmp_path / 'exports').create_packet(data))
    with (packet / '03_manifests/evidence_manifest.csv').open(newline='', encoding='utf-8') as file:
        rows = list(csv.DictReader(file))
    assert len([row for row in rows if row['category'] == 'source_file' and row['status'] == 'MISSING']) == 1
    assert len([row for row in rows if row['status'] == 'COPIED']) == preview['copied_files_count']
    stored = json.loads((packet / '03_manifests/cpa_review_brief.json').read_text())
    assert stored == preview['cpa_review_brief']
    assert (packet / 'CPA_REVIEW_BRIEF.md').read_text() == cpa_review_markdown(stored)
    assert 'Missing transaction source files: 1' in (packet / 'PACKET_STATUS.md').read_text()
    for line in (packet / '03_manifests/SHA256SUMS.txt').read_text().splitlines():
        digest, relative = line.split('  ', 1)
        assert hashlib.sha256((packet / relative).read_bytes()).hexdigest() == digest
    source.write_text('Synthetic source restored', encoding='utf-8')
    restored = get_audit_readiness_summary(data)
    assert not restored['missing_records']['source_files']
    assert transaction_source_inventory(data)[0]['status'] == 'AVAILABLE'


def test_source_inventory_keeps_import_receipts_and_avoids_synthetic_labels(tmp_path):
    data = empty_transactions()
    source = str(tmp_path / 'synthetic.csv')
    data.transactions = [Buy('BTC', 1, datetime.datetime(2024, 1, 1), 1,
                             f'Gainz professional documented disposition from {source}'),
                         Buy('BTC', 1, datetime.datetime(2024, 1, 1), 1, 'Gainz App Manual Add')]
    data.import_receipts = [{'source': source}, {'source': 'relative_import.csv'}]
    inventory = transaction_source_inventory(data)
    assert len(inventory) == 2
    assert {row['source_path'] for row in inventory} == {source, 'relative_import.csv'}
    assert all(row['status'] == 'MISSING' for row in inventory)


def test_resolved_label_cannot_hide_an_existing_basis_gap():
    data = synthetic_case()
    readiness = get_audit_readiness_summary(data)
    brief = cpa_review_brief(data, readiness)
    item = next(row for row in brief['taxpayer_requests'] if row['category'] == 'Missing acquisition basis')
    data.set_work_order_review(item['item_id'], decision='resolved', note='Synthetic unsupported label')
    updated = cpa_review_brief(data, get_audit_readiness_summary(data))
    assert updated['years'][0]['status'] == 'Acquisition support incomplete'
    assert any(row['item_id'] == item['item_id'] for row in updated['taxpayer_requests'])


def test_relative_and_absolute_source_references_are_one_deliverable(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source = tmp_path / 'synthetic.csv'
    source.write_text('Synthetic source', encoding='utf-8')
    data = synthetic_case()
    data.transactions[0].source = os.path.relpath(source)
    data.import_receipts = [{'source': str(source)}]
    assert len(transaction_source_inventory(data)) == 1
    preview = get_packet_preview(data, get_audit_readiness_summary(data), str(tmp_path))
    assert preview['copied_files_count'] == 1


def test_rebuilt_inventory_has_current_hashes_without_self_reference(tmp_path):
    manifests = tmp_path / '03_manifests'
    manifests.mkdir()
    report = tmp_path / 'synthetic_report.txt'
    report.write_text('First synthetic version', encoding='utf-8')
    service = AuditPacketService(tmp_path, tmp_path)
    service._write_inventory(tmp_path)
    report.write_text('Revised synthetic version', encoding='utf-8')
    service._write_inventory(tmp_path)
    first_checksums = (manifests / 'SHA256SUMS.txt').read_bytes()
    service._write_inventory(tmp_path)
    assert (manifests / 'SHA256SUMS.txt').read_bytes() == first_checksums
    rows = (manifests / 'SHA256SUMS.txt').read_text().splitlines()
    assert not any(line.endswith('SHA256SUMS.txt') for line in rows)
    assert any(line.endswith('packet_inventory.csv') for line in rows)
    for line in rows:
        digest, path = line.split('  ', 1)
        assert hashlib.sha256((tmp_path / path).read_bytes()).hexdigest() == digest


@pytest.fixture
def client(tmp_path):
    class BriefTestConfig(config_dict['Debug']):
        TESTING = True
        WTF_CSRF_ENABLED = False
        SQLALCHEMY_DATABASE_URI = 'sqlite:///:memory:'
        INSTANCE_PATH = str(tmp_path / 'instance')
        UPLOAD_FOLDER = str(tmp_path / 'uploads')
        EXPORT_FOLDER = str(tmp_path / 'exports')
        AUDIT_PACKET_FOLDER = str(tmp_path / 'packets')

    app = create_app(BriefTestConfig, selenium=True)
    app.config['transactions'] = synthetic_case()
    with app.app_context():
        db.create_all()
    try:
        with app.test_client() as browser:
            with browser.session_transaction() as state:
                state['gainz_research_mode'] = True
            yield browser
    finally:
        with app.app_context():
            db.session.remove()
            db.engine.dispose()


def test_guided_and_expert_preview_show_the_same_brief(client):
    payload = client.get('/export/packet_preview.json').get_json()['packet_preview']
    assert payload['cpa_review_brief']['years'][0]['sales_missing_basis_count'] == 1
    for query in ('guided=1', 'expert=1'):
        response = client.get('/export/?' + query)
        assert response.status_code == 200
        assert b'CPA handoff brief' in response.data
        assert b'Acquisition support incomplete' in response.data
        assert b'CPA_REVIEW_BRIEF.md' in response.data


def test_missing_source_requires_acknowledgement_and_survives_packet_success(client, tmp_path):
    data = client.application.config['transactions']
    data.transactions[0].source = str(tmp_path / 'missing_synthetic.csv')
    no_ack = client.post('/export/audit_packet', json={'output_location': 'audit_packets'})
    assert no_ack.status_code == 400
    assert no_ack.get_json()['requires_draft_acknowledgement']
    with patch('socket.socket.connect', side_effect=AssertionError('Offline workflow')):
        response = client.post('/export/audit_packet?guided=1', json={
            'output_location': 'audit_packets', 'draft_acknowledged': True,
        })
    assert response.status_code == 200
    receipt = response.get_json()
    assert 'DRAFT' in Path(receipt['path']).name
    success = client.get(receipt['success_url'])
    assert success.status_code == 200
    assert b'Missing original transaction files' in success.data
    assert b'Copy CPA summary' in success.data
    assert b'CPA_REVIEW_BRIEF.md' in success.data


def test_1700_row_offline_handoff_preserves_transfers_and_suppression(tmp_path):
    from scripts.create_rebase_qa_data import create_sources
    from parsers import import_transactions
    from app.services.auto_link_service import AutoLinkService

    sources = create_sources(tmp_path / 'synthetic-sources')
    data = empty_transactions()
    with patch('socket.socket.connect', side_effect=AssertionError('Core handoff must remain offline')):
        for path in sorted(sources.glob('*.csv')):
            import_transactions(str(path), data)
        assert len(data.transactions) == 1700
        AutoLinkService().auto_link(data, rebuild=True)
        sent = next(item for item in data.transactions
                    if getattr(item, 'source_transaction_id', '') == 'synthetic-send')
        assert sent.trans_type == 'send'
        readiness = get_audit_readiness_summary(data)
        preview = get_packet_preview(data, readiness, str(tmp_path / 'packets'))
        assert preview['copied_files_count'] == 3
        assert readiness['input_reliability']['calculated_totals_suppressed']
        assert [row['year'] for row in preview['cpa_review_brief']['years']] == [2024]
        assert preview['cpa_review_brief']['years'][0]['status'] == 'Source correction required'
        packet = Path(AuditPacketService(tmp_path / 'packets', tmp_path / 'exports').create_packet(data))
    stored = json.loads((packet / '03_manifests/cpa_review_brief.json').read_text())
    assert stored == preview['cpa_review_brief']
    assert (packet / '01_reports/FORM_8949_SUPPRESSED.md').is_file()
    assert not (packet / '01_reports/form_8949_totals.csv').exists()
    counts = json.loads((packet / '03_manifests/audit_packet_summary.json').read_text())
    assert counts['copied_source_files'] == preview['copied_files_count']
