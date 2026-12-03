import io
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from openpyxl import Workbook

from Tests.test_cpa_review_brief import client
from Tests.test_pdf_evidence_runtime import TOTALS
from app.services.evidence_provenance_service import document_facts, record_document_fact, review_document_detection
from app.services.tax_evidence_service import classify_tax_evidence
from app.tax_filing_review import routes
from scripts.synthetic_evidence_pdf import synthetic_pdf
from transactions import TAX_EVIDENCE_RECORD_COLUMNS
from transactions import Transactions


def test_evidence_only_case_reopens_with_reviewed_details(tmp_path, monkeypatch):
    monkeypatch.setattr('transactions.basedir', str(tmp_path))
    source = tmp_path / 'synthetic_schedule_d.pdf'
    synthetic_pdf(source, ['Tax Year 2024', *TOTALS])
    case = Transactions()
    record = case.set_tax_evidence_record(evidence_type='schedule_d', evidence_path=str(source))
    review_document_detection(case, record, '2024', 'schedule_d')
    reopened = Transactions()
    assert reopened.transactions == []
    assert reopened.tax_year_records == []
    [record] = reopened.tax_evidence_records
    assert record['year'] == 2024 and record['detection_reviewed_at']
    assert not record['copy_to_packet']


def test_pdf_import_optional_verification_is_separate_from_filed_totals(client, tmp_path):
    source = tmp_path / 'synthetic_2024_schedule_d.pdf'
    synthetic_pdf(source, ['Tax Year 2024', *TOTALS])
    response = client.post('/tax_filing_review/evidence', data={
        'evidence_file': (io.BytesIO(source.read_bytes()), source.name),
    })
    evidence_id = parse_qs(urlsplit(response.location).query)['review_document'][0]
    data = client.application.config['transactions']
    original = next(record for record in data.tax_evidence_records if record['evidence_id'] == evidence_id)
    assert original['year'] == 2024 and not original['copy_to_packet']
    assert not original['detection_reviewed_at']
    page = client.get(response.location)
    assert b'Review detected details' in page.data
    assert b'Reference only' in page.data
    assert b'Review required' in page.data and b'Page 1:' in page.data
    assert b'name="reported_proceeds" type="number" step="0.01" class="form-control" value="1250.0"' not in page.data
    assert b'Confirm / Edit' not in page.data
    assert data.tax_year_records == []

    fact_url = f'/tax_filing_review/evidence/{evidence_id}/facts?review_detection=1'
    page = client.get(fact_url)
    assert b'Year clues' in page.data and b'Continue without checking' in page.data
    assert b'Review individual document facts' in page.data
    assert b'Record reviewed fact' not in page.data
    assert b'Total proceeds: $1,250.00' in page.data
    record_document_fact(data, evidence_id, 2024, 'filed_proceeds', '1250', 'Synthetic example', 'Page 1', 'Test reviewer')
    response = client.post(fact_url, data={'action': 'review_detection', 'detected_year': '2023', 'detected_type': 'other'})
    assert b'No filed totals or facts were changed.' in response.data
    corrected = next(record for record in data.tax_evidence_records if record['evidence_id'] == evidence_id)
    assert corrected['year'] == 2023 and corrected['evidence_type'] == 'other'
    assert corrected['detection_reviewed_at'] and corrected['detection_source_sha256']
    assert not corrected['copy_to_packet']
    assert document_facts(corrected)[0]['year'] == 2024
    assert data.tax_year_records == []

    workbook = Workbook()
    sheet = workbook.create_sheet('Tax Evidence Records')
    sheet.append(TAX_EVIDENCE_RECORD_COLUMNS)
    sheet.append([corrected[column] for column in TAX_EVIDENCE_RECORD_COLUMNS])
    [reloaded] = data._load_tax_evidence_records(workbook)
    assert reloaded['detection_source_sha256'] == corrected['detection_source_sha256']
    assert reloaded['year'] == 2023

    response = client.post('/tax_filing_review/scan_evidence_folder', data={'scan_location': 'uploaded_evidence'})
    assert response.status_code == 302
    assert len([row for row in data.tax_evidence_records if row['evidence_path'] == corrected['evidence_path']]) == 1
    Path(corrected['evidence_path']).write_bytes(b'Changed synthetic source')
    assert b'source has changed' in client.get(fact_url).data


def test_pdf_confirmation_endpoint_rejects_pdf_even_with_spreadsheet_label(client, tmp_path):
    source = tmp_path / 'synthetic_schedule_d.pdf'
    synthetic_pdf(source, ['Tax Year 2024', *TOTALS])
    data = client.application.config['transactions']
    record = data.set_tax_evidence_record(year=2024, evidence_type='schedule_d', evidence_path=str(source))
    response = client.post('/tax_filing_review/suggested_totals/confirm', data={
        'year': '2024', 'evidence_id': record['evidence_id'], 'source_reference': 'pretend.csv',
        'reported_proceeds': '1250', 'reported_cost_basis': '1300', 'reported_gain_loss': '-50',
    })
    assert response.status_code == 400
    assert data.tax_year_records == []


def test_filename_does_not_confirm_zero_crypto_activity():
    assert classify_tax_evidence('2024_no_crypto_zero_confirmation.pdf') == 'other'
    assert classify_tax_evidence('2024_no_crypto_zero_confirmation.pdf', selected_type='zero_confirmation') == 'zero_confirmation'


@pytest.mark.parametrize('filename, contents, text', [
    ('synthetic.exe', b'not an evidence document', b'Choose a PDF'),
    ('synthetic.pdf', b'', b'The selected file is empty'),
    ('synthetic.pdf', b'9' * 129, b'The selected file is over'),
])
def test_invalid_document_upload_shows_actionable_error_without_adding_evidence(client, monkeypatch, filename, contents, text):
    monkeypatch.setattr(routes, 'MAX_EVIDENCE_UPLOAD_BYTES', 128)
    data = client.application.config['transactions']
    before = list(data.tax_evidence_records)
    response = client.post('/tax_filing_review/evidence', data={
        'evidence_file': (io.BytesIO(contents), filename),
    }, follow_redirects=True)
    assert response.status_code == 200 and text in response.data
    assert data.tax_evidence_records == before


def test_guided_upload_offers_review_without_interrupting_next_question(client, tmp_path):
    source = tmp_path / 'synthetic_schedule_d.pdf'
    synthetic_pdf(source, ['Tax Year 2024', *TOTALS])
    app = client.application
    with app.test_request_context('/tax_filing_review/guided/question', method='POST', data={
        'year': '2024', 'question': 'documents', 'answer': 'choose_file', 'document_type': 'auto',
        'evidence_file': (io.BytesIO(source.read_bytes()), source.name),
    }):
        response = routes.save_guided_tax_question.__wrapped__()
    query = parse_qs(urlsplit(response.location).query)
    assert query['guided'] == ['1'] and query['question'] == ['payment']
    assert query['review_document']
