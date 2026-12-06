import argparse
import csv
import http.cookiejar
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path


DEFAULT_REPO = "salexandert/Gainz"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 5000
SMOKE_USERNAME = "release_qa_admin"
SMOKE_PASSWORD = "release-qa-password"


def download(url, destination):
    with urllib.request.urlopen(url, timeout=60) as response:
        destination.write_bytes(response.read())


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest().lower()


def checksum_value(path):
    return path.read_text(encoding="utf-8").strip().split()[0].lower()


def verify_packet_checksums(packet):
    checksum_file = packet / "03_manifests" / "SHA256SUMS.txt"
    declared = {}
    for line in checksum_file.read_text(encoding="utf-8").splitlines():
        digest, relative_path = line.split("  ", 1)
        if relative_path in declared:
            raise AssertionError("Packet checksum list contains a duplicate path.")
        declared[relative_path] = digest
    actual = {
        path.relative_to(packet).as_posix(): sha256(path)
        for path in packet.rglob("*") if path.is_file() and path != checksum_file
    }
    if not actual or actual != declared:
        raise AssertionError("Packet checksum list does not match the generated files and their contents.")


def assert_port_available(host, port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1)
        if sock.connect_ex((host, port)) == 0:
            raise AssertionError(
                f"{host}:{port} is already in use. Stop Gainz before running launch smoke."
            )


def stop_gainz_processes_from_dir(root_dir):
    if os.name != "nt":
        return

    script = r"""
$root = [System.IO.Path]::GetFullPath($env:GAINZ_RELEASE_QA_ROOT)
Get-Process -Name Gainz -ErrorAction SilentlyContinue |
    Where-Object {
        $_.Path -and
        ([System.IO.Path]::GetFullPath($_.Path)).StartsWith(
            $root,
            [System.StringComparison]::OrdinalIgnoreCase
        )
    } |
    Stop-Process -Force
"""
    env = {**os.environ, "GAINZ_RELEASE_QA_ROOT": str(Path(root_dir))}
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def wait_for_healthz(expected_version, timeout):
    health_url = f"http://{DEFAULT_HOST}:{DEFAULT_PORT}/healthz"
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=2) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if payload.get("status") != "ok":
                raise AssertionError(f"Unexpected health payload: {payload}")
            if payload.get("version") != expected_version:
                raise AssertionError(
                    f"Running app version {payload.get('version')} does not match {expected_version}"
                )
            return payload
        except Exception as exc:
            last_error = exc
            time.sleep(0.5)

    raise AssertionError(f"Timed out waiting for {health_url}: {last_error}")


def read_json_response(response):
    return json.loads(response.read().decode("utf-8"))


def post_form(opener, url, data):
    encoded = urllib.parse.urlencode(data).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=encoded,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    return opener.open(request, timeout=60)


def post_json(opener, url, data):
    encoded = json.dumps(data).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=encoded,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    return opener.open(request, timeout=120)


def post_file(opener, url, file_path, form_data=None, *, field_name="file", content_type="text/csv"):
    boundary = f"gainz-release-qa-{int(time.time() * 1000)}"
    body = bytearray()

    for name, value in (form_data or {}).items():
        body.extend(f"--{boundary}\r\n".encode("ascii"))
        body.extend(
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8")
        )
        body.extend(str(value).encode("utf-8"))
        body.extend(b"\r\n")

    body.extend(f"--{boundary}\r\n".encode("ascii"))
    body.extend(
        (
            f'Content-Disposition: form-data; name="{field_name}"; filename="{file_path.name}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
    )
    body.extend(file_path.read_bytes())
    body.extend(b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode("ascii"))

    request = urllib.request.Request(
        url,
        data=bytes(body),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    return opener.open(request, timeout=120)


def assert_post_json_status(opener, url, data, expected_status):
    try:
        response = post_json(opener, url, data)
        status = response.status
        payload = read_json_response(response)
    except urllib.error.HTTPError as exc:
        status = exc.code
        payload = read_json_response(exc)

    if status != expected_status:
        raise AssertionError(f"{url} returned {status}; expected {expected_status}: {payload}")
    return payload


def release_smoke_base_url():
    return f"http://{DEFAULT_HOST}:{DEFAULT_PORT}"


def build_authenticated_opener():
    cookie_jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookie_jar))
    base_url = release_smoke_base_url()
    post_form(
        opener,
        f"{base_url}/login",
        {
            "username": SMOKE_USERNAME,
            "password": SMOKE_PASSWORD,
            "login": "1",
        },
    )
    return opener


def count_manifest_rows(packet_path):
    manifest_path = Path(packet_path) / "03_manifests" / "evidence_manifest.csv"
    with open(manifest_path, newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))

    return {
        "copied_sources": len([
            row for row in rows
            if row["category"] == "source_file" and row["status"] == "COPIED"
        ]),
        "copied_tax_evidence": len([
            row for row in rows
            if row["category"] == "tax_evidence" and row["status"] == "COPIED"
        ]),
        "reference_only_tax_evidence": len([
            row for row in rows
            if row["category"] == "tax_evidence" and row["status"] == "REFERENCE_ONLY"
        ]),
        "legacy_reference_tax_evidence": len([
            row for row in rows
            if row["category"] == "tax_evidence" and row["status"] == "REFERENCE"
        ]),
        "missing_tax_evidence": len([
            row for row in rows
            if row["category"] == "tax_evidence" and row["status"] == "MISSING"
        ]),
        "missing_transaction_sources": len([
            row for row in rows
            if row['category'] == 'source_file' and row['status'] == 'MISSING'
        ]),
    }


def read_csv_rows(path):
    with open(path, newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def assert_money(actual, expected, label):
    if abs(float(actual) - float(expected)) > 0.005:
        raise AssertionError(f"{label} was {actual}; expected {expected:.2f}.")


def exercise_pdf_evidence_intake(opener, base_url, evidence_dir):
    if __package__:
        from .synthetic_evidence_pdf import synthetic_pdf
    else:
        from synthetic_evidence_pdf import synthetic_pdf

    clean = evidence_dir / "synthetic_2023_schedule_d_captured_2026.pdf"
    ambiguous = evidence_dir / "synthetic_2024_ambiguous_schedule_d.pdf"
    synthetic_pdf(clean, ["Tax Year 2024", "Total proceeds: $1,250.00",
                          "Total cost basis: $1,300.00", "Total gain/loss: ($50.00)"])
    synthetic_pdf(ambiguous, ["Tax Year 2024", "Line 8a Total proceeds 1250.00 1300.00 -50.00"])

    def import_pdf(path):
        with post_file(opener, f"{base_url}/tax_filing_review/evidence", path,
                       field_name="evidence_file", content_type="application/pdf") as response:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(response.geturl()).query)
            page = response.read().decode("utf-8")
        if "Review detected details" not in page or not query.get("review_document"):
            raise AssertionError("Packaged evidence import did not offer optional document review.")
        evidence_id = query["review_document"][0]
        url = f"{base_url}/tax_filing_review/evidence/{urllib.parse.quote(evidence_id, safe='')}/facts?review_detection=1"
        return evidence_id, url, page

    clean_id, review_url, initial = import_pdf(clean)
    if "Year unassigned" not in initial:
        raise AssertionError("Conflicting PDF filename and document years were assigned without review.")
    with post_form(opener, review_url, {"action": "review_detection", "detected_year": "2024",
                                       "detected_type": "schedule_d"}) as response:
        checked = response.read().decode("utf-8")
    for expected in ("No filed totals or facts were changed", "Page 1: Total proceeds: $1,250.00",
                     "PDF text findings (unverified)"):
        if expected not in checked:
            raise AssertionError(f"Packaged PDF review is missing: {expected}")

    try:
        with post_form(opener, f"{base_url}/tax_filing_review/suggested_totals/confirm", {
                "year": "2024", "evidence_id": clean_id, "reported_proceeds": "1250"}):
            pass
    except urllib.error.HTTPError as exc:
        if exc.code != 400:
            raise
    else:
        raise AssertionError("The spreadsheet shortcut accepted a read-only PDF suggestion.")

    ambiguous_id, ambiguous_url, _ = import_pdf(ambiguous)
    with opener.open(ambiguous_url, timeout=30) as response:
        if "No clearly labeled amounts were found" not in response.read().decode("utf-8"):
            raise AssertionError("Ambiguous PDF did not direct the reviewer to the original document.")
    return clean_id, ambiguous_id, {clean.name, ambiguous.name}


def assert_pdf_receipt_in_packet(packet_path, clean_id, ambiguous_id, filenames):
    manifests = packet_path / "03_manifests"
    suggestions = json.loads((manifests / "suggested_filed_totals.json").read_text(encoding="utf-8"))
    candidate = next((row for row in suggestions if row.get("evidence_id") == clean_id), None)
    if not candidate or candidate.get("year") != 2024 or not candidate.get("review_only"):
        raise AssertionError("Packet did not preserve the checked PDF year and unverified suggestion status.")
    assert_money(candidate["reported_proceeds"], 1250, "PDF suggested proceeds")
    assert_money(candidate["reported_cost_basis"], 1300, "PDF suggested cost basis")
    assert_money(candidate["reported_gain_loss"], -50, "PDF suggested loss")
    if candidate.get("tax_paid") is not None or any(row.get("evidence_id") == ambiguous_id for row in suggestions):
        raise AssertionError("Packet promoted an ambiguous PDF amount or inferred payment.")
    rows = [row for row in read_csv_rows(manifests / "evidence_manifest.csv")
            if Path(row["source_path"]).name in filenames]
    if len(rows) != len(filenames) or any(row["status"] != "REFERENCE_ONLY" or row["packet_relative_path"]
                                         for row in rows):
        raise AssertionError("New PDF evidence was not preserved as reference-only.")


def apply_synthetic_professional_resolution(opener, base_url):
    queue_response = opener.open(f"{base_url}/export/review_queue?guided=1", timeout=30)
    queue_html = queue_response.read().decode("utf-8")
    if "Resolve BCH missing cost basis" not in queue_html:
        raise AssertionError("Packaged review queue did not show the synthetic BCH basis gap.")
    if not re.search(r"\b0\.3(?:0{0,7})\s+BCH\b", queue_html):
        raise AssertionError("Packaged review queue did not show the exact 0.30000000 BCH gap.")

    item_match = re.search(
        r'<input[^>]+name=["\']item_id["\'][^>]+value=["\']([^"\']+)["\']',
        queue_html,
        flags=re.IGNORECASE,
    )
    if not item_match:
        raise AssertionError("Packaged review queue did not expose the current work-order item id.")

    resolution_data = {
        "item_id": item_match.group(1),
        "decision": "conservative_max_gain",
        "proceeds_method": "source_reported",
        "proceeds_value": "297.00",
        "evidence_reference": "Synthetic release QA source and professional workpaper",
        "reviewer_name": "Release QA Professional",
        "reviewer_role": "cpa_ea_tax_professional",
        "professional_attestation": "yes",
    }
    preview_response = post_form(
        opener,
        f"{base_url}/export/review_queue/save",
        {**resolution_data, "workflow_action": "preview"},
    )
    preview_html = preview_response.read().decode("utf-8")
    for expected_text in ("Review impact before applying", "$297.00", "$469.50"):
        if expected_text not in preview_html:
            raise AssertionError(
                f"Professional resolution preview is missing expected text: {expected_text}"
            )

    post_form(
        opener,
        f"{base_url}/export/review_queue/save",
        {
            **resolution_data,
            "workflow_action": "apply",
            "preview_confirmed": "yes",
        },
    )


def assert_synthetic_fee_reports(packet_path):
    economics_rows = read_csv_rows(packet_path / "01_reports" / "import_economics.csv")
    fixture_rows = [
        row
        for row in economics_rows
        if Path(row.get("source_file", "")).name == "coinbase_partial_basis_fee_sample.csv"
    ]
    if len(fixture_rows) != 2:
        raise AssertionError(
            f"Import economics contained {len(fixture_rows)} synthetic fee rows; expected 2."
        )

    buy = next(row for row in fixture_rows if row["transaction_type"] == "buy")
    sell = next(row for row in fixture_rows if row["transaction_type"] == "sell")
    assert_money(buy["gross_usd"], 25.00, "Synthetic buy gross value")
    assert_money(buy["fee_usd"], 0.50, "Synthetic buy fee")
    assert_money(buy["net_tax_usd"], 25.50, "Synthetic buy tax cost")
    assert_money(sell["gross_usd"], 500.00, "Synthetic sell gross value")
    assert_money(sell["fee_usd"], 5.00, "Synthetic sell fee")
    assert_money(sell["net_tax_usd"], 495.00, "Synthetic sell net proceeds")

    total_row = next(
        row
        for row in read_csv_rows(packet_path / "01_reports" / "form_8949_totals.csv")
        if row["term"] == "total"
    )
    assert_money(total_row["proceeds"], 495.00, "Golden Form 8949 proceeds")
    assert_money(total_row["cost_basis"], 25.50, "Golden Form 8949 cost basis")
    assert_money(total_row["gain_loss"], 469.50, "Golden Form 8949 gain/loss")

    workpaper_rows = read_csv_rows(
        packet_path / "01_reports" / "cpa_resolution_workpapers.csv"
    )
    if len(workpaper_rows) != 1:
        raise AssertionError("Golden packet should contain one professional resolution workpaper.")
    if workpaper_rows[0].get("resolution_status_label") != "Professional direction recorded by user":
        raise AssertionError("Professional workpaper did not retain the user-recorded status label.")


def workbook_sheet_names(workbook_path):
    with zipfile.ZipFile(workbook_path) as archive:
        root = ET.fromstring(archive.read("xl/workbook.xml"))
    namespace = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    return [
        sheet.attrib["name"]
        for sheet in root.findall("main:sheets/main:sheet", namespace)
    ]


def assert_packaged_suppression_contract(opener, base_url, temp_path, output_dir):
    unreliable_path = temp_path / "cash_app_unreliable_value.csv"
    unreliable_path.write_text(
        "Transaction ID,Date,Transaction Type,Currency,Amount,Fee,Net Amount,"
        "Asset Type,Asset Price,Asset Amount,Status,Notes\n"
        "unreliable-1,2024-07-01T00:00:00Z,Bitcoin Buy,USD,$100,$0,$100,"
        "BTC,$10000,0.1,COMPLETED,Synthetic reliability failure\n",
        encoding="utf-8",
    )
    import_payload = read_json_response(
        post_file(opener, f"{base_url}/import_transactions/", unreliable_path)
    )
    if import_payload.get("imported_count") != 1:
        raise AssertionError(f"Reliability-fixture import failed: {import_payload}")
    if not import_payload.get("warnings"):
        raise AssertionError("Reliability-fixture import should produce a blocking warning.")

    packet_payload = assert_post_json_status(
        opener,
        f"{base_url}/export/audit_packet",
        {"output_location": "audit_packets", "draft_acknowledged": True},
        200,
    )
    packet_path = Path(packet_payload["path"])
    if packet_path.parent != output_dir.resolve():
        raise AssertionError("Suppression packet used an unexpected output folder.")

    totals_path = packet_path / "03_manifests" / "form_8949_totals.json"
    totals = json.loads(totals_path.read_text(encoding="utf-8"))
    if not totals.get("suppressed"):
        raise AssertionError("Unreliable input did not suppress Form 8949 totals.")
    if (packet_path / "01_reports" / "form_8949_totals.csv").exists():
        raise AssertionError("Suppressed packet published Form 8949 totals CSV.")

    workbooks = list((packet_path / "01_reports").glob("*.xlsx"))
    if len(workbooks) != 1:
        raise AssertionError(
            f"Suppression packet contained {len(workbooks)} workbooks; expected 1."
        )
    sheet_names = workbook_sheet_names(workbooks[0])
    if "Calculations Suppressed" not in sheet_names:
        raise AssertionError("Suppressed workbook is missing Calculations Suppressed sheet.")
    leaked = [
        name
        for name in sheet_names
        if name.endswith(" Gains") or name.endswith(" Sales") or "8949" in name
    ]
    if leaked:
        raise AssertionError(
            "Suppressed workbook leaked calculation sheets: " + ", ".join(leaked)
        )


def assert_packaged_native_movement_imports(opener, base_url, temp_path):
    fixtures = (
        (
            "coinbase_raw_movements.csv",
            "Timestamp,Transaction Type,Transaction ID,Asset Acquired,"
            "Quantity Acquired (Bought; Received; etc),Cost Basis (incl. fees and/or spread) (USD),"
            "Asset Disposed (Sold; Sent; etc),Quantity Disposed,Proceeds (excl. fees and/or spread) (USD),Notes\n"
            "2024-12-01 10:00:04 UTC,Send,qa-coinbase-send,,,,XRP,1.25,12.345678912345678,Synthetic movement\n",
            {"Send": 1},
        ),
        (
            "ledger_live_movements.csv",
            "Operation Date,Currency Ticker,Operation Type,Operation Amount,Operation Fees,"
            "Operation Hash,Account Name,Account xpub\n"
            "2024-12-01T10:00:00Z,XRP,IN,1.25,0,qa-ledger-hash,Wallet A,synthetic\n"
            "2024-12-01T10:00:00Z,XRP,OUT,-0.12345678912345678,0,qa-ledger-hash,Wallet A,synthetic\n",
            {"Receive": 1, "Send": 1},
        ),
    )
    for name, contents, counts in fixtures:
        source = temp_path / name
        source.write_text(contents, encoding="utf-8")
        first_receipts = None
        first_revision = None
        for attempt in ("first", "retry", "reload"):
            retry = attempt != "first"
            if attempt == "reload":
                saves = (temp_path / "data" / "saves").glob("saved_*.xlsx")
                latest = max(saves, key=lambda path: path.stat().st_mtime_ns)
                loaded = read_json_response(post_json(opener, f"{base_url}/history/load", {"data": [str(latest)]}))
                if loaded != "Revision loaded.":
                    raise AssertionError(f"Packaged app did not load the saved revision for {name}.")
            preview = read_json_response(post_file(opener, f"{base_url}/import_transactions/", source))
            summary = preview.get("import_preview", {})
            if (not preview.get("native_preview_required")
                    or summary.get("row_counts_by_type") != counts
                    or summary.get("source_reported_proceeds") != 0):
                raise AssertionError(f"Unexpected movement classifications in {name}: {summary}")
            result = read_json_response(
                post_json(opener, f"{base_url}/import_transactions/confirm_native_import", {})
            )
            expected = (0, sum(counts.values())) if retry else (sum(counts.values()), 0)
            actual = (result.get("imported_count"), result.get("skipped_count"))
            if actual != expected or result.get("source_failure"):
                raise AssertionError(
                    f"{name} import counts: expected {expected}, got {actual}; "
                    f"warnings: {result.get('warnings')}"
                )
            receipts = [row for row in result["data_summary"]["import_receipts"] if row["source_name"] == name]
            if len(receipts) != sum(counts.values()) or any(row["outcome"] != "Imported" for row in receipts):
                raise AssertionError(f"{name} is missing its original imported movement receipts.")
            identity_fields = ("source_sha256", "source_row", "source_transaction_id", "imported_type", "outcome")
            identities = [tuple(row[key] for key in identity_fields) for row in receipts]
            if retry and (identities != first_receipts or result["revision"] != first_revision):
                raise AssertionError(f"Retrying {name} changed the saved receipts or revision.")
            first_receipts, first_revision = identities, result["revision"]
        changed = temp_path / "changed-source" / name
        changed.parent.mkdir(exist_ok=True)
        changed.write_bytes(source.read_bytes() + b"\n")
        try:
            post_file(opener, f"{base_url}/import_transactions/", changed)
        except urllib.error.HTTPError as exc:
            if exc.code != 409 or "different filename" not in read_json_response(exc).get("error", ""):
                raise
        else:
            raise AssertionError("A changed same-name source was not rejected.")
        retained = temp_path / "uploads" / name
        if sha256(retained) != sha256(source):
            raise AssertionError("A changed upload overwrote the retained source.")
        try:
            retained.write_bytes(changed.read_bytes())
            with opener.open(f"{base_url}/import_transactions/source_repairs", timeout=30) as response:
                if f"Correction unavailable for {name}" not in response.read().decode("utf-8"):
                    raise AssertionError("An externally changed CSV was not flagged on the repair page.")
            with opener.open(f"{base_url}/import_transactions/source_controls", timeout=30) as response:
                if "Source counts could not be verified." not in response.read().decode("utf-8"):
                    raise AssertionError("Coverage accepted a source with mismatched receipt bytes.")
        finally:
            retained.write_bytes(source.read_bytes())


def run_packaged_workflow_smoke(temp_path, expected_version):
    base_url = release_smoke_base_url()
    opener = build_authenticated_opener()

    fixture_path = (
        Path(__file__).resolve().parents[1]
        / "demo_data"
        / "coinbase_partial_basis_fee_sample.csv"
    )
    import_payload = read_json_response(
        post_file(opener, f"{base_url}/import_transactions/", fixture_path)
    )
    if import_payload.get("imported_count") != 2:
        raise AssertionError(f"Synthetic fee import failed: {import_payload}")
    if import_payload.get("warnings"):
        raise AssertionError(f"Synthetic fee import produced warnings: {import_payload['warnings']}")

    post_form(
        opener,
        f"{base_url}/import_transactions/guided/complete_sources",
        {"guided": "1"},
    )
    with opener.open(f"{base_url}/holdings_accounting/?guided=1&mode=declare", timeout=30) as response:
        scope_html = response.read().decode("utf-8")
    if "Save review scope and continue" not in scope_html or "Save 0 Holdings" in scope_html:
        raise AssertionError("Guided holdings must ask for dated balance evidence before offering zero.")
    holdings_payload = read_json_response(
        post_json(
            opener,
            f"{base_url}/holdings_accounting/bulk_holdings",
            {"holdings": [{"asset": "BCH", "quantity": "0"}]},
        )
    )
    if holdings_payload.get("primary_asset") != "BCH":
        raise AssertionError(
            f"Synthetic holdings declaration failed: {holdings_payload}"
        )

    apply_synthetic_professional_resolution(opener, base_url)

    evidence_dir = temp_path / "synthetic-evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    pdf_receipt = exercise_pdf_evidence_intake(opener, base_url, evidence_dir)
    evidence_path = evidence_dir / "2024_crypto_workbook.csv"
    evidence_path.write_text(
        "Year,Reported Proceeds,Reported Cost Basis,Reported Gain Loss,Tax Paid\n"
        "2024,300.00,100.00,200.00,25.00\n",
        encoding="utf-8",
    )
    post_form(
        opener,
        f"{base_url}/tax_filing_review/evidence",
        {
            "evidence_year": "2024",
            "evidence_reference": str(evidence_path),
            "evidence_type": "crypto_workbook",
            "evidence_notes": "Synthetic release QA evidence.",
        },
    )

    output_dir = temp_path / "audit_packets"
    preview_response = post_json(
        opener,
        f"{base_url}/export/packet_preview.json",
        {"output_location": "audit_packets"},
    )
    preview_payload = read_json_response(preview_response)
    preview = preview_payload["packet_preview"]

    if preview["output_folder"] != str(output_dir.resolve()):
        raise AssertionError("Packet preview output folder did not match requested folder.")
    if not preview["is_draft"]:
        raise AssertionError("Release QA expected a draft packet for unresolved demo workflow.")
    if preview["reference_only_files_count"] < 1:
        raise AssertionError("Reference-only evidence count should include the synthetic evidence record.")

    assert_post_json_status(
        opener,
        f"{base_url}/export/save",
        {"output_location": "audit_packets"},
        400,
    )
    assert_post_json_status(
        opener,
        f"{base_url}/export/audit_packet",
        {"output_location": "audit_packets"},
        400,
    )
    packet_payload = assert_post_json_status(
        opener,
        f"{base_url}/export/audit_packet",
        {"output_location": "audit_packets", "draft_acknowledged": True},
        200,
    )
    success_url = packet_payload.get("success_url")
    if not success_url:
        raise AssertionError("Audit packet response did not include a packet success URL.")
    success_response = opener.open(urllib.parse.urljoin(base_url, success_url), timeout=30)
    success_html = success_response.read().decode("utf-8")
    if "Audit Packet Generated" not in success_html:
        raise AssertionError("Packet success screen did not render after packet generation.")
    if "FOR_CPAS.md" not in success_html:
        raise AssertionError("Packet success screen is missing CPA-first review guidance.")
    if "Copy Packet Path" not in success_html:
        raise AssertionError("Packet success screen is missing copy packet path action.")
    if "Copy CPA Summary" not in success_html:
        raise AssertionError("Packet success screen is missing copy CPA summary action.")
    if "Open README_FIRST" not in success_html:
        raise AssertionError("Packet success screen is missing README_FIRST open action.")

    packet_path = Path(packet_payload["path"])
    verify_packet_checksums(packet_path)
    if packet_path.parent != output_dir.resolve():
        raise AssertionError("Generated packet folder did not match requested output folder.")
    packet_prefix = preview["packet_name"].split("YYYY")[0]
    if not packet_path.name.startswith(packet_prefix):
        raise AssertionError(f"Packet name {packet_path.name} did not match preview prefix {packet_prefix}.")

    assert_pdf_receipt_in_packet(packet_path, *pdf_receipt)
    manifest_counts = count_manifest_rows(packet_path)
    copied_files_count = manifest_counts["copied_sources"] + manifest_counts["copied_tax_evidence"]
    if copied_files_count != preview["copied_files_count"]:
        raise AssertionError("Copied file count did not match packet preview.")
    if manifest_counts["reference_only_tax_evidence"] != preview["reference_only_files_count"]:
        raise AssertionError("Reference-only evidence count did not match packet preview.")
    if manifest_counts["legacy_reference_tax_evidence"] != 0:
        raise AssertionError("Manifest should use REFERENCE_ONLY, not legacy REFERENCE, for referenced tax evidence.")
    if manifest_counts["missing_tax_evidence"] != preview["missing_tax_evidence_count"]:
        raise AssertionError("Missing evidence count did not match packet preview.")
    if manifest_counts['missing_transaction_sources'] != preview['missing_transaction_source_count']:
        raise AssertionError('Missing original source count did not match packet preview.')
    brief_path = packet_path / '03_manifests' / 'cpa_review_brief.json'
    if json.loads(brief_path.read_text(encoding='utf-8')) != preview['cpa_review_brief']:
        raise AssertionError('CPA review brief did not match packet preview.')
    if not (packet_path / 'CPA_REVIEW_BRIEF.md').is_file():
        raise AssertionError('CPA review brief is missing from packet root.')

    assert_synthetic_fee_reports(packet_path)

    summary_path = packet_path / "03_manifests" / "audit_packet_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    if summary["readiness_is_ready"] == preview["is_draft"]:
        raise AssertionError("Draft/readiness status mismatch between preview and packet summary.")
    if len(summary.get("readiness_blocker_groups", [])) != preview["unresolved_blocker_group_count"]:
        raise AssertionError("Blocker group count did not match packet preview.")
    if summary["tax_evidence_packet_counts"]["reference_only"] != preview["reference_only_files_count"]:
        raise AssertionError("Summary reference-only count did not match packet preview.")
    if summary["tax_evidence_packet_counts"]["missing"] != preview["missing_tax_evidence_count"]:
        raise AssertionError("Summary missing evidence count did not match packet preview.")
    if ".building-" in summary_path.read_text(encoding="utf-8"):
        raise AssertionError("Packet summary retained a temporary build path.")

    manifest_path = packet_path / "03_manifests" / "evidence_manifest.csv"
    for row in read_csv_rows(manifest_path):
        source_path = row.get("source_path", "")
        if ".building-" in source_path:
            raise AssertionError("Packet manifest retained a temporary build path.")
        if row.get("status") == "GENERATED" and not Path(source_path).is_file():
            raise AssertionError("Generated workbook manifest path does not exist after publish.")

    for_cpas_path = packet_path / "FOR_CPAS.md"
    cpa_handoff_path = packet_path / "CPA_HANDOFF.md"
    privacy_handling_path = packet_path / "PRIVACY_AND_EVIDENCE_HANDLING.md"
    if not for_cpas_path.exists():
        raise AssertionError("Audit packet is missing FOR_CPAS.md.")
    if not cpa_handoff_path.exists():
        raise AssertionError("Audit packet is missing CPA_HANDOFF.md.")
    if not privacy_handling_path.exists():
        raise AssertionError("Audit packet is missing PRIVACY_AND_EVIDENCE_HANDLING.md.")
    for_cpas = for_cpas_path.read_text(encoding="utf-8")
    cpa_handoff = cpa_handoff_path.read_text(encoding="utf-8")
    privacy_handling = privacy_handling_path.read_text(encoding="utf-8")
    if "Suggested Review Order" not in for_cpas:
        raise AssertionError("FOR_CPAS.md is missing CPA review guidance.")
    if "Questions For The Taxpayer" not in for_cpas:
        raise AssertionError("FOR_CPAS.md is missing taxpayer questions for CPA review.")
    if "How This Packet Was Generated" not in cpa_handoff:
        raise AssertionError("CPA_HANDOFF.md is missing packet generation notes.")
    if "does not require a hosted account" not in privacy_handling:
        raise AssertionError("Privacy handling memo is missing offline/no-upload language.")
    if "Reference only means" not in privacy_handling:
        raise AssertionError("Privacy handling memo is missing reference-only evidence language.")

    assert_packaged_suppression_contract(opener, base_url, temp_path, output_dir)
    assert_packaged_native_movement_imports(opener, base_url, temp_path)

    health_payload = wait_for_healthz(expected_version, timeout=5)
    if health_payload.get("version") != expected_version:
        raise AssertionError("Packaged workflow smoke finished against the wrong app version.")


def release_asset_url(repo, asset, tag=None):
    if tag:
        return f"https://github.com/{repo}/releases/download/{tag}/{asset}"
    return f"https://github.com/{repo}/releases/latest/download/{asset}"


def find_member(extract_dir, member_name):
    matches = [path for path in extract_dir.rglob(member_name)]
    if not matches:
        raise AssertionError(f"Release zip is missing {member_name}")
    return matches[0]


def main():
    parser = argparse.ArgumentParser(
        description="Verify a local or published Gainz Windows release ZIP."
    )
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--version", required=True)
    parser.add_argument("--asset", default="Gainz-Windows.zip")
    parser.add_argument("--tag", help="Download from a specific release tag instead of latest.")
    parser.add_argument("--local-zip", type=Path, help="Verify this local ZIP instead of downloading it.")
    parser.add_argument(
        "--local-checksum",
        type=Path,
        help="Checksum file for --local-zip. Defaults to <local-zip>.sha256.",
    )
    parser.add_argument("--launch", action="store_true", help="Launch Gainz.exe and verify /healthz.")
    parser.add_argument("--timeout", type=int, default=90)
    args = parser.parse_args()

    temp_dir = tempfile.mkdtemp(prefix="gainz-release-qa-")
    launched = False
    try:
        # Use the same canonical spelling as the app's data directory on Windows.
        temp_path = Path(temp_dir).resolve()
        zip_path = temp_path / args.asset
        checksum_path = temp_path / f"{args.asset}.sha256"

        if args.local_checksum and not args.local_zip:
            raise AssertionError("--local-checksum requires --local-zip.")
        if args.local_zip:
            local_zip = args.local_zip.resolve()
            local_checksum = (
                args.local_checksum.resolve()
                if args.local_checksum
                else Path(f"{local_zip}.sha256")
            )
            if not local_zip.exists():
                raise AssertionError(f"Local release ZIP does not exist: {local_zip}")
            if not local_checksum.exists():
                raise AssertionError(f"Local checksum file does not exist: {local_checksum}")
            shutil.copy2(local_zip, zip_path)
            shutil.copy2(local_checksum, checksum_path)
        else:
            download(release_asset_url(args.repo, args.asset, args.tag), zip_path)
            download(release_asset_url(args.repo, f"{args.asset}.sha256", args.tag), checksum_path)

        expected_hash = checksum_value(checksum_path)
        actual_hash = sha256(zip_path)
        if actual_hash != expected_hash:
            raise AssertionError(
                f"Checksum mismatch for {args.asset}: expected {expected_hash}, got {actual_hash}"
            )

        extract_dir = temp_path / "extracted"
        with zipfile.ZipFile(zip_path) as archive:
            archive.extractall(extract_dir)

        version_path = find_member(extract_dir, "VERSION")
        packaged_version = version_path.read_text(encoding="utf-8").strip()
        if packaged_version != args.version:
            raise AssertionError(
                f"Packaged VERSION is {packaged_version}; expected {args.version}"
            )

        exe_path = find_member(extract_dir, "Gainz.exe")
        readme_path = find_member(extract_dir, "README.md")
        if args.version not in readme_path.read_text(encoding="utf-8", errors="replace"):
            raise AssertionError(f"Packaged README.md does not mention {args.version}")
        find_member(extract_dir, "LICENSE")

        if args.launch:
            assert_port_available(DEFAULT_HOST, DEFAULT_PORT)
            launched = True
            env = {
                **os.environ,
                "GAINZ_AUTO_OPEN": "0",
                "GAINZ_PORT": str(DEFAULT_PORT),
                "GAINZ_ADMIN_USERNAME": SMOKE_USERNAME,
                "GAINZ_ADMIN_PASSWORD": SMOKE_PASSWORD,
                "GAINZ_DATA_DIR": str(temp_path / "data"),
                "GAINZ_INSTANCE_PATH": str(temp_path / "instance"),
                "GAINZ_UPLOAD_FOLDER": str(temp_path / "uploads"),
                "GAINZ_EXPORT_FOLDER": str(temp_path / "exports"),
                "GAINZ_AUDIT_PACKET_FOLDER": str(temp_path / "audit_packets"),
                "GAINZ_SECRET_KEY": "release-qa-secret",
            }
            process = subprocess.Popen([str(exe_path)], cwd=str(exe_path.parent), env=env)
            try:
                wait_for_healthz(args.version, args.timeout)
                run_packaged_workflow_smoke(temp_path, args.version)
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()

        print(f"{args.asset} release ZIP verified for Gainz {args.version}.")
    finally:
        if launched:
            stop_gainz_processes_from_dir(temp_dir)
        shutil.rmtree(temp_dir, ignore_errors=True)

if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as exc:
        print(f"Packaged workflow failed at {exc.geturl()}: HTTP {exc.code}: "
              f"{exc.read(1000).decode('utf-8', errors='replace')}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"Downloaded release ZIP check failed: {exc}", file=sys.stderr)
        sys.exit(1)
