from pathlib import Path
import io

from packaging.requirements import Requirement
import pytest

from app.services.tax_evidence_service import infer_tax_evidence_years_from_file
from app.services.tax_total_extraction_service import _read_pdf_lines, get_pdf_totals_review
from scripts.synthetic_evidence_pdf import synthetic_pdf


def test_pdf_reader_is_a_runtime_dependency():
    pins = [Requirement(line) for line in Path('requirements.txt').read_text().splitlines()
            if line.strip() and not line.startswith('#')]
    assert any(item.name == 'pypdf' and '7.1.1' in item.specifier for item in pins)
    for name in ('scripts/build_windows_exe.ps1', 'scripts/build_macos_app.sh'):
        script = Path(name).read_text()
        assert '--hidden-import pypdf' in script
        assert '(7, 1, 1)' in script


@pytest.mark.parametrize('filename', ['synthetic_record_captured_2026.pdf',
                                     'synthetic_record_generated_in_2026.pdf',
                                     'tax_year_2024_downloaded_2026.pdf'])
def test_pdf_text_and_tax_year_are_available_without_network_or_capture_year_inference(tmp_path, filename):
    path = tmp_path / filename
    synthetic_pdf(path, ['SYNTHETIC TEST DOCUMENT - NOT A TAX RETURN', 'Tax Year 2024',
                         'Federal filing confirmation - synthetic example'])
    rows, note = _read_pdf_lines(path)
    assert not note
    assert any('Tax Year 2024' in row[0] for row in rows)
    assert infer_tax_evidence_years_from_file(path) == [2024]


def test_image_only_pdf_has_manual_review_message_instead_of_empty_success(tmp_path):
    path = tmp_path / 'synthetic_image_only.pdf'
    synthetic_pdf(path)
    rows, note = _read_pdf_lines(path)
    assert rows == []
    assert 'No searchable text' in note
    assert 'review the evidence manually' in note


def test_damaged_pdf_does_not_become_zero_value_evidence(tmp_path):
    path = tmp_path / 'synthetic_damaged.pdf'
    path.write_bytes(b'Not a real PDF')
    rows, note = _read_pdf_lines(path)
    assert rows == []
    assert 'Could not read PDF text' in note


def test_manual_pdf_upload_uses_document_tax_year_not_capture_year(tmp_path):
    from app import create_app
    from app.tax_filing_review import routes
    from configs.config import config_dict
    from Tests.test_import_and_exports import empty_transactions

    source = tmp_path / 'synthetic_record_captured_2026.pdf'
    synthetic_pdf(source, ['Tax Year 2024', 'Synthetic evidence only'])
    data = empty_transactions()
    app = create_app(config_dict['Debug'], selenium=True)
    app.config.update(transactions=data, INSTANCE_PATH=str(tmp_path / 'instance'))
    with app.test_request_context('/tax_filing_review/evidence', method='POST', data={
        'evidence_file': (io.BytesIO(source.read_bytes()), source.name),
        'evidence_year': '', 'evidence_type': 'auto',
    }):
        response = routes.save_tax_evidence_record.__wrapped__()
    assert response.status_code == 302
    assert len(data.tax_evidence_records) == 1
    assert data.tax_evidence_records[0]['year'] == 2024
    assert not data.tax_evidence_records[0]['copy_to_packet']


def test_ambiguous_uploaded_document_does_not_get_capture_year(tmp_path):
    from app.tax_filing_review.routes import _add_tax_evidence_record
    from Tests.test_import_and_exports import empty_transactions

    source = tmp_path / 'synthetic_record_captured_2026.pdf'
    synthetic_pdf(source)
    data = empty_transactions()
    record = _add_tax_evidence_record(data, None, str(source), 'auto', '', trusted_path=True)
    assert record['year'] is None


TOTALS = ['Total proceeds: $1,250.00', 'Total cost basis: $1,300.00', 'Total gain/loss: ($50.00)']


@pytest.mark.parametrize('pages, expected_page', [
    ([['Tax Year 2024', *TOTALS]], 1),
    ([['Synthetic cover sheet'], ['Tax Year: 2024', *TOTALS]], 2),
    ([['Tax Year 2023', 'Total proceeds: $80.00'], ['Tax Year 2024', *TOTALS]], 2),
])
def test_pdf_clean_totals_have_exact_amounts_and_page_provenance(tmp_path, pages, expected_page):
    document = tmp_path / '2024_schedule_d_captured_2026.pdf'
    synthetic_pdf(document, pages=pages)
    result = get_pdf_totals_review({'evidence_path': str(document), 'year': 2024, 'evidence_type': 'schedule_d'})
    candidate = result['candidate']
    assert candidate['reported_proceeds'] == 1250.00
    assert candidate['reported_cost_basis'] == 1300.00
    assert candidate['reported_gain_loss'] == -50.00
    assert candidate['tax_paid'] is None
    assert candidate['review_only']
    assert candidate['confidence'] == 'Review required'
    assert candidate['field_provenance']['reported_proceeds'] == [f'Page {expected_page}: {TOTALS[0]}']


@pytest.mark.parametrize('pages, evidence_type, reason', [
    ([['Tax year 2024', 'Line 8a Total proceeds 1250.00 1300.00 -50.00']], 'schedule_d', 'No clearly labeled'),
    ([['Tax year 2024', 'Total proceeds: $12.00 $25.00']], 'schedule_d', 'No clearly labeled'),
    ([['Total proceeds: $1,250.00', 'Captured in 2024']], 'schedule_d', 'No clearly labeled'),
    ([['Tax year 2023', *TOTALS]], 'schedule_d', 'No clearly labeled'),
    ([['Tax year 2024', 'Tax year 2023', *TOTALS]], 'schedule_d', 'multiple tax years'),
    ([['Tax year 2024', 'Short term', *TOTALS, 'Long term', 'Total proceeds: $10.00']], 'schedule_d', 'separate or conflicting'),
    ([['Tax year 2024', TOTALS[0]], ['Tax year 2024', TOTALS[1]]], 'schedule_d', 'did not combine'),
    ([['Tax year 2024', TOTALS[0], 'Total proceeds: $50.00']], 'schedule_d', 'Conflicting amounts'),
    ([['Tax year 2024', 'Payment: $50.00', 'Account balance: $0.00']], 'account_transcript', 'no automatic PDF totals'),
    ([['Tax year 2024', 'Payment: $50.00']], 'payment_receipt', 'no automatic PDF totals'),
    ([['Tax year 2024', *TOTALS], []], 'schedule_d', 'Some pages have no searchable text'),
    ([['Tax year 2024', *TOTALS]] + [['Synthetic appendix']] * 20, 'schedule_d', 'scan limit'),
    ([['Tax year 2024', *TOTALS] + ['Synthetic appendix'] * 250], 'schedule_d', 'scan limit'),
])
def test_pdf_unclear_or_incomplete_inputs_do_not_create_suggested_totals(tmp_path, pages, evidence_type, reason):
    document = tmp_path / '2024_synthetic_document.pdf'
    synthetic_pdf(document, pages=pages)
    review = get_pdf_totals_review({'evidence_path': str(document), 'year': 2024, 'evidence_type': evidence_type})
    assert review['candidate'] is None
    assert reason in review['note']
