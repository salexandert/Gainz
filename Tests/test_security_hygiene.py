from pathlib import Path
from packaging.requirements import Requirement


REPO_ROOT = Path(__file__).resolve().parents[1]


def _read(path):
    return (REPO_ROOT / path).read_text(encoding="utf-8")


def test_urllib3_pin_includes_september_2026_security_fixes():
    requirements = [Requirement(line) for line in _read('requirements.txt').splitlines()
                    if line.strip() and not line.startswith('#')]
    urllib3 = next(item for item in requirements if item.name == 'urllib3')
    assert '2.8.0' in urllib3.specifier
    assert '2.7.0' not in urllib3.specifier
    werkzeug = next(item for item in requirements if item.name.lower() == 'werkzeug')
    assert '3.1.9' in werkzeug.specifier
    assert '3.1.6' not in werkzeug.specifier


def test_export_routes_do_not_open_browser_submitted_paths():
    text = _read("app/export/routes.py")

    assert 'request.form.get("folder")' not in text
    assert 'request.form.get("path")' not in text
    assert "request.referrer" not in text
    assert "packet_path=request" not in text
    assert "str(exc)" not in text


def test_certifi_fix_cannot_be_shadowed_by_a_vendored_bundle():
    requirements = [Requirement(line) for line in _read('requirements.txt').splitlines()
                    if line.strip() and not line.startswith('#')]
    certifi = next(item for item in requirements if item.name == 'certifi')
    assert '2026.10.23' in certifi.specifier
    assert '2026.10.18' not in certifi.specifier
    assert '2024.12.14' not in certifi.specifier
    assert not (REPO_ROOT / 'certifi/cacert.pem').exists()
    assert "os.environ['REQUESTS_CA_BUNDLE'] =" not in _read('utils.py')
    for script in ('scripts/build_windows_exe.ps1', 'scripts/build_macos_app.sh'):
        text = _read(script)
        assert '--collect-data certifi' in text
        assert '--add-data "certifi' not in text
        assert '(2026, 10, 19)' in text


def test_requests_trust_bundle_excludes_compromised_emsign_root():
    import certifi
    import requests
    import ssl

    assert Path(requests.certs.where()) == Path(certifi.where())
    context = ssl.create_default_context(cafile=certifi.where())
    certificates = context.get_ca_certs()
    assert certificates
    assert not any('emSign ECC Root CA - G3' in str(cert['subject'])
                   for cert in certificates)


def test_export_page_uses_output_location_tokens_not_raw_paths():
    route_text = _read("app/export/routes.py")
    script_text = _read("app/base/static/assets/js/custom.js")

    assert 'payload.get("output_dir")' not in route_text
    assert 'request.args.get("output_dir")' not in route_text
    assert 'request.form.get("output_dir")' not in route_text
    assert "'output_dir': $('#export_output_dir').val()" not in script_text
    assert "'output_location': $('#export_output_location').val()" in script_text


def test_tax_evidence_scan_uses_location_tokens_not_raw_folder_paths():
    route_text = _read("app/tax_filing_review/routes.py")
    template_text = _read("app/tax_filing_review/templates/tax_filing_review.html")

    assert 'request.form.get("evidence_folder")' not in route_text
    assert 'name="evidence_folder"' not in template_text
    assert 'name="scan_location"' in template_text


def test_password_reset_script_does_not_create_or_echo_temporary_password():
    text = _read("scripts/reset_admin_password.py")

    assert "--password" not in text
    assert "gainz-local-reset" not in text
    assert "No temporary or default password was created." in text
