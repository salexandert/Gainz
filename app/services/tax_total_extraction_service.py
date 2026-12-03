import csv
import math
import os
import re
from pathlib import Path

from openpyxl import load_workbook

from app.services.tax_evidence_service import (
    tax_evidence_type_label,
)
from utils import currency, parse_float_value


MAX_TEXT_ROWS = 250
MAX_PDF_PAGES = 20
MAX_PDF_BYTES = 32 * 1024 * 1024
MAX_WORKBOOK_ROWS = 250
MAX_WORKBOOK_SHEETS = 8

MONEY_RE = re.compile(r"\(?-?\$?\s*[0-9][0-9,]*(?:\.[0-9]{1,2})?\)?")
YEAR_RE = re.compile(r"(?:19|20)\d{2}")
PDF_YEAR_RE = re.compile(r"(?:tax|filing|reporting) year\s*:?\s*(20\d{2})", re.IGNORECASE)
PDF_TOTAL_FIELDS = {
    'total proceeds': 'reported_proceeds', 'reported proceeds': 'reported_proceeds',
    'total cost basis': 'reported_cost_basis', 'reported cost basis': 'reported_cost_basis',
    'total gain/loss': 'reported_gain_loss', 'reported gain/loss': 'reported_gain_loss',
    'total gain or loss': 'reported_gain_loss', 'net gain/loss': 'reported_gain_loss',
}
PDF_TOTAL_RE = re.compile(
    r"(" + "|".join(map(re.escape, PDF_TOTAL_FIELDS)) + r")\s*:\s*"
    r"(\(?-?\$?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,2})?\)?)",
    re.IGNORECASE,
)

FIELD_KEYWORDS = {
    "reported_proceeds": (
        "proceeds",
        "sales proceeds",
        "gross proceeds",
        "total proceeds",
        "amount realized",
    ),
    "reported_cost_basis": (
        "cost basis",
        "basis",
        "cost or other basis",
        "total cost",
        "adjusted basis",
    ),
    "reported_gain_loss": (
        "gain/loss",
        "gain or loss",
        "capital gain",
        "net gain",
        "net loss",
        "gain loss",
        "short term gain",
        "long term gain",
    ),
    "tax_paid": (
        "tax paid",
        "payment",
        "amount paid",
        "direct pay",
        "eftps",
        "balance paid",
    ),
}

HIGH_CONFIDENCE_TYPES = {"filed_return", "form_8949", "schedule_d", "crypto_workbook"}
REVIEWABLE_TOTAL_TYPES = set(HIGH_CONFIDENCE_TYPES)
GENERATED_OUTPUT_TERMS = {
    "audit packet",
    "cpa handoff",
    "gainz product review",
    "inventory",
    "manifest",
    "packet status",
    "readme first",
    "reconciliation work order",
    "suggested filed totals",
}


def _empty_candidate(record):
    evidence_path = str(record.get("evidence_path") or "")
    evidence_label = record.get("evidence_label") or (Path(evidence_path).name if evidence_path else "Evidence item")
    return {
        "year": record.get("year"),
        "evidence_id": record.get("evidence_id", ""),
        "source_label": evidence_label,
        "source_path": evidence_path,
        "evidence_type": record.get("evidence_type", "other"),
        "evidence_type_label": tax_evidence_type_label(record.get("evidence_type")),
        "reported_proceeds": None,
        "reported_cost_basis": None,
        "reported_gain_loss": None,
        "tax_paid": None,
        "reported_proceeds_display": "",
        "reported_cost_basis_display": "",
        "reported_gain_loss_display": "",
        "tax_paid_display": "",
        "confidence": "Low",
        "confidence_class": "status-needs-review",
        "notes": "",
        "combined_suggestions_count": 1,
        "duplicate_count": 1,
        "_conflict_counts": {},
        "_has_conflicts": False,
        "matched_fields": [],
        "field_provenance": {},
    }


def _normalize_text(value):
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _money_from_text(value):
    text = str(value or "")
    matches = MONEY_RE.findall(text)
    if not matches:
        return None

    return _parse_money(matches[-1])


def _parse_money(value):
    if value is None:
        return None

    text = str(value).strip()
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()").replace("$", "").replace(",", "").replace(" ", "")
    parsed = parse_float_value(text)
    if parsed is None:
        return None
    return -parsed if negative else parsed


def _numbers_from_row(row):
    numbers = []
    for cell in row:
        if isinstance(cell, (int, float)) and not isinstance(cell, bool):
            numbers.append(float(cell))
            continue
        parsed = _money_from_text(cell)
        if parsed is not None:
            numbers.append(parsed)
    return numbers


def _row_year_matches(row, year):
    if year in (None, ""):
        return True

    text = " ".join(str(cell or "") for cell in row)
    years = {int(match) for match in YEAR_RE.findall(text)}
    return not years or int(year) in years


def _merge_candidate_value(candidate, field, value, source_note):
    if value is None:
        return

    provenance = candidate.setdefault("field_provenance", {}).setdefault(field, [])
    source_note = str(source_note or "source value").strip()
    if source_note and source_note not in provenance:
        provenance.append(source_note)

    current = candidate.get(field)
    if current is None:
        candidate[field] = value
        candidate["matched_fields"].append(field)
        return

    if round(float(current), 2) == round(float(value), 2):
        return

    conflict_counts = candidate.setdefault("_conflict_counts", {})
    conflict_counts[field] = conflict_counts.get(field, 1) + 1
    candidate["_has_conflicts"] = True


def _finalize_candidate_notes(candidate):
    notes = []
    for note in str(candidate.get("notes") or "").split(";"):
        note = note.strip()
        if note and note not in notes:
            notes.append(note)

    for field, count in sorted(candidate.get("_conflict_counts", {}).items()):
        label = field.replace("_", " ")
        notes.append(f"Multiple {label} values found ({count} candidates); review source.")

    candidate["notes"] = "; ".join(notes)
    candidate["_has_conflicts"] = bool(candidate.get("_conflict_counts"))
    candidate.pop("_conflict_counts", None)


def _allowed_fields_for_candidate(candidate):
    evidence_type = str(candidate.get("evidence_type") or "other")
    if evidence_type == "payment_receipt":
        return {"tax_paid"}
    if evidence_type == 'account_transcript':
        return set()
    if evidence_type in REVIEWABLE_TOTAL_TYPES:
        return {"reported_proceeds", "reported_cost_basis", "reported_gain_loss"}
    return set()


def _scan_rows_for_totals(rows, candidate):
    year = candidate.get("year")
    allowed_fields = _allowed_fields_for_candidate(candidate)
    if not allowed_fields:
        return
    header_indices = {}
    for row_number, row in enumerate(rows, start=1):
        if not row:
            continue

        normalized_cells = [_normalize_text(cell) for cell in row]
        detected_indices = {}
        for index, cell_text in enumerate(normalized_cells):
            for field, keywords in FIELD_KEYWORDS.items():
                if field not in allowed_fields:
                    continue
                if any(keyword in cell_text for keyword in keywords):
                    detected_indices[field] = index

        if len(detected_indices) >= 2:
            header_indices = detected_indices
            continue

        if header_indices and _row_year_matches(row, year):
            for field, index in header_indices.items():
                if index < len(row):
                    _merge_candidate_value(
                        candidate,
                        field,
                        _parse_money(row[index]),
                        f"row {row_number}: {field.replace('_', ' ')} column",
                    )

        if not _row_year_matches(row, year):
            continue

        row_text = _normalize_text(" ".join(str(cell or "") for cell in row))
        row_numbers = _numbers_from_row(row)
        if not row_numbers:
            continue

        for field, keywords in FIELD_KEYWORDS.items():
            if field not in allowed_fields:
                continue
            if any(keyword in row_text for keyword in keywords):
                matched_keyword = next((kw for kw in keywords if kw in row_text), field)
                _merge_candidate_value(candidate, field, row_numbers[-1], f"row {row_number}: {matched_keyword}")


def _read_csv_rows(path):
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as file:
        reader = csv.reader(file)
        for index, row in enumerate(reader):
            if index >= MAX_TEXT_ROWS:
                break
            rows.append(row)
    return rows


def _read_xlsx_rows(path):
    rows = []
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        for sheet_index, sheet in enumerate(workbook.worksheets):
            if sheet_index >= MAX_WORKBOOK_SHEETS:
                break
            for row_index, row in enumerate(sheet.iter_rows(values_only=True)):
                if row_index >= MAX_WORKBOOK_ROWS:
                    break
                rows.append(list(row))
    finally:
        workbook.close()
    return rows


def _read_pdf_pages(path):
    reader_class = None
    try:
        from pypdf import PdfReader  # type: ignore

        reader_class = PdfReader
    except Exception:
        try:
            from PyPDF2 import PdfReader  # type: ignore

            reader_class = PdfReader
        except Exception:
            return [], "PDF text extraction is not available in this environment."

    pages = []
    blank_pages = False
    remaining_lines = MAX_TEXT_ROWS
    try:
        with Path(path).open('rb') as stream:
            if os.fstat(stream.fileno()).st_size > MAX_PDF_BYTES:
                return [], 'The PDF is too large for local text extraction. Review it manually.'
            reader = reader_class(stream)
            page_count = len(reader.pages)
            truncated = page_count > MAX_PDF_PAGES
            for index in range(min(page_count, MAX_PDF_PAGES)):
                text = reader.pages[index].extract_text() or ""
                lines = [line.strip() for line in text.splitlines() if line.strip()]
                blank_pages |= not lines
                truncated |= len(lines) > remaining_lines
                pages.append(lines[:remaining_lines])
                remaining_lines -= len(pages[-1])
                if truncated and not remaining_lines:
                    break
    except Exception:
        return [], "Could not read PDF text; review this evidence manually."

    if truncated:
        return pages, "The PDF exceeds the local scan limit (20 pages or 250 text lines). Review the full document manually."
    if not any(pages):
        return [], "No searchable text was found in this PDF. It may be scanned or image-only; review the evidence manually."
    if blank_pages:
        return pages, "Some pages have no searchable text. Review the full document manually."
    return pages, ""


def _read_pdf_lines(path):
    pages, note = _read_pdf_pages(path)
    return [[line] for lines in pages for line in lines], note


def get_pdf_totals_review(record):
    """Return read-only PDF findings; only manually reviewed facts can be recorded."""
    path = Path(record.get('evidence_path') or '')
    if path.suffix.lower() != '.pdf':
        return None
    review = {'candidate': None, 'note': ''}

    def withhold(note):
        return {**review, 'note': note}

    if not path.is_file():
        return withhold('The source PDF is unavailable. Restore the original before recording document facts.')
    pages, note = _read_pdf_pages(path)
    if note:
        return withhold(note)
    if record.get('evidence_type') not in REVIEWABLE_TOTAL_TYPES:
        return withhold('This document type has no automatic PDF totals. Review the original to record specific facts.')
    year = str(record.get('year') or '')
    if not year:
        return withhold('The tax year is not assigned. Check the original before recording a fact and its year.')

    blocks = []
    for page, lines in enumerate(pages, start=1):
        headers = [(index, match[1]) for index, line in enumerate(lines)
                   if (match := PDF_YEAR_RE.fullmatch(line))]
        if year not in {value for _, value in headers}:
            continue
        if any(value != year for _, value in headers):
            return withhold('A page lists multiple tax years. Review each amount in its original section.')
        block = {}
        for line in lines[headers[0][0] + 1:]:
            match = PDF_TOTAL_RE.fullmatch(line)
            if not match:
                if block:
                    blocks.append(block)
                    block = {}
                continue
            field = PDF_TOTAL_FIELDS[match[1].lower()]
            amount = match[2]
            if amount.startswith('(') != amount.endswith(')') or amount.startswith('(-'):
                continue
            value = _parse_money(amount)
            if value is None or not math.isfinite(value):
                continue
            if field in block and block[field][0] != value:
                return withhold('Conflicting amounts appear for the same field. Check the original sections before recording totals.')
            block[field] = (value, f'Page {page}: {line}')
        if block:
            blocks.append(block)

    if not blocks:
        return withhold('No clearly labeled amounts were found beneath an explicit tax year on the same page. Review the source manually.')
    fields = {field: value for field, (value, _) in blocks[0].items()}
    if any(fields != {field: value for field, (value, _) in block.items()} for block in blocks[1:]):
        return withhold('The PDF contains separate or conflicting amounts. Gainz did not combine them into one set of totals.')

    candidate = _empty_candidate(record)
    candidate['review_only'] = True
    for block in blocks:
        for field, (value, source) in block.items():
            _merge_candidate_value(candidate, field, value, source)
    candidate['matched_fields'].sort()
    candidate['notes'] = 'PDF suggestion only. Check page, tax year, filing status, and scope against the original.'
    _apply_confidence(candidate)
    candidate.update(confidence='Review required', confidence_class='status-needs-review')
    return {'candidate': candidate, 'note': candidate['notes']}


def _apply_confidence(candidate):
    matched = set(candidate["matched_fields"])
    totals_complete = {
        "reported_proceeds",
        "reported_cost_basis",
        "reported_gain_loss",
    }.issubset(matched)
    evidence_type = candidate.get("evidence_type")
    gain_consistent = False
    if totals_complete:
        expected = round(candidate["reported_proceeds"] - candidate["reported_cost_basis"], 2)
        reported = round(candidate["reported_gain_loss"], 2)
        gain_consistent = abs(expected - reported) <= max(0.02, abs(reported) * 0.005)

    nonzero_totals = [
        round(float(candidate.get(field) or 0), 2)
        for field in ("reported_proceeds", "reported_cost_basis", "reported_gain_loss")
    ]
    suspicious_equal_totals = totals_complete and nonzero_totals[0] != 0 and len(set(nonzero_totals)) == 1
    has_conflicts = bool(candidate.get("_has_conflicts"))

    if (
        totals_complete
        and gain_consistent
        and not suspicious_equal_totals
        and not has_conflicts
        and evidence_type in HIGH_CONFIDENCE_TYPES
    ):
        candidate["confidence"] = "High"
        candidate["confidence_class"] = "status-verified"
    elif len(matched) >= 2 and evidence_type in REVIEWABLE_TOTAL_TYPES and not suspicious_equal_totals:
        candidate["confidence"] = "Medium"
        candidate["confidence_class"] = "status-unlinked-sales"
    elif len(matched) >= 1:
        candidate["confidence"] = "Low"
        candidate["confidence_class"] = "status-needs-review"

    for field in ("reported_proceeds", "reported_cost_basis", "reported_gain_loss", "tax_paid"):
        value = candidate.get(field)
        candidate[f"{field}_display"] = currency(value) if value is not None else ""


def _candidate_from_record(record):
    candidate = _empty_candidate(record)
    if candidate.get("year") in (None, ""):
        return None

    path = str(record.get("evidence_path") or "")
    if not path or not os.path.exists(path):
        candidate["notes"] = "Evidence path is not available on disk."
        return None

    searchable_name = _normalize_text(f"{Path(path).name} {record.get('evidence_label') or ''}")
    if any(term in searchable_name for term in GENERATED_OUTPUT_TERMS):
        return None
    allowed_evidence_types = REVIEWABLE_TOTAL_TYPES | {"payment_receipt", "account_transcript"}
    if str(record.get("evidence_type") or "") not in allowed_evidence_types:
        return None

    suffix = Path(path).suffix.lower()
    if suffix == '.pdf':
        return get_pdf_totals_review(record)['candidate']
    try:
        if suffix == ".csv":
            rows = _read_csv_rows(path)
        elif suffix == ".xlsx":
            rows = _read_xlsx_rows(path)
        else:
            candidate["notes"] = "This evidence type is listed but not parsed for totals yet."
            return None
    except Exception as exc:
        candidate["notes"] = f"Could not scan this file for totals: {exc}"
        return None

    _scan_rows_for_totals(rows, candidate)
    if not candidate["matched_fields"]:
        return None

    candidate["matched_fields"] = sorted(set(candidate["matched_fields"]))
    _finalize_candidate_notes(candidate)
    if not candidate["notes"]:
        candidate["notes"] = "Review source before confirming; extracted values are suggestions."
    _apply_confidence(candidate)
    return candidate


def _candidate_dedupe_key(candidate):
    return (
        candidate.get("year"),
        str(candidate.get("source_label") or "").strip().lower(),
        str(candidate.get("evidence_type") or "").strip().lower(),
        tuple(candidate.get("matched_fields") or []),
        (candidate.get('evidence_id') or candidate.get('source_path')) if candidate.get('review_only') else None,
    )


def _split_notes(notes):
    parts = []
    for note in str(notes or "").split(";"):
        note = note.strip()
        if note and note not in parts:
            parts.append(note)
    return parts


def _merge_unique_values(candidates, field):
    values = []
    for candidate in candidates:
        value = candidate.get(field)
        if value is None:
            continue
        rounded = round(float(value), 2)
        if all(round(float(existing), 2) != rounded for existing in values):
            values.append(value)
    return values


def _merge_candidate_group(candidates):
    if len(candidates) == 1:
        return candidates[0]

    confidence_rank = {"High": 0, "Medium": 1, "Low": 2}
    ordered = sorted(
        candidates,
        key=lambda item: (
            confidence_rank.get(item.get("confidence"), 9),
            str(item.get("source_path") or ""),
            str(item.get("evidence_id") or ""),
        ),
    )
    merged = dict(ordered[0])
    merged["combined_suggestions_count"] = len(candidates)
    merged["duplicate_count"] = len(candidates)

    notes = []
    for candidate in candidates:
        for note in _split_notes(candidate.get("notes")):
            if note not in notes:
                notes.append(note)

    for field in ("reported_proceeds", "reported_cost_basis", "reported_gain_loss", "tax_paid"):
        values = _merge_unique_values(candidates, field)
        if not values:
            merged[field] = None
            continue
        merged[field] = values[0]
        if len(values) > 1:
            merged["_has_conflicts"] = True
            label = field.replace("_", " ")
            notes.append(
                f"Multiple {label} values found across duplicate evidence rows "
                f"({len(values)} values); review source."
            )

    source_paths = []
    evidence_ids = []
    for candidate in candidates:
        source_path = str(candidate.get("source_path") or "").strip()
        if source_path and source_path not in source_paths:
            source_paths.append(source_path)
        evidence_id = str(candidate.get("evidence_id") or "").strip()
        if evidence_id and evidence_id not in evidence_ids:
            evidence_ids.append(evidence_id)

    if len(source_paths) == 1:
        merged["source_path"] = source_paths[0]
    elif source_paths:
        merged["source_path"] = "; ".join(source_paths)

    if len(evidence_ids) == 1:
        merged["evidence_id"] = evidence_ids[0]
    elif evidence_ids:
        merged["evidence_id"] = "; ".join(evidence_ids)

    merged_provenance = {}
    for candidate in candidates:
        for field, sources in (candidate.get("field_provenance") or {}).items():
            target = merged_provenance.setdefault(field, [])
            for source in sources:
                if source not in target:
                    target.append(source)
    merged["field_provenance"] = merged_provenance

    if "Similar suggestions were combined for this source." not in notes:
        notes.append("Similar suggestions were combined for this source.")
    merged["notes"] = "; ".join(note for note in notes if note)
    _apply_confidence(merged)
    return merged


def _dedupe_candidates(candidates):
    grouped = {}
    for candidate in candidates:
        grouped.setdefault(_candidate_dedupe_key(candidate), []).append(candidate)
    return [_merge_candidate_group(group) for group in grouped.values()]


def get_suggested_filed_totals(transactions):
    candidates = []
    records_by_key = {}
    for record in getattr(transactions, "tax_evidence_records", []) or []:
        key = record.get("evidence_id") or (
            record.get("year"),
            record.get("evidence_type"),
            record.get("evidence_label"),
            record.get("evidence_path"),
        )
        records_by_key[key] = record

    for record in records_by_key.values():
        candidate = _candidate_from_record(record)
        if candidate:
            candidates.append(candidate)

    confidence_rank = {"High": 0, "Medium": 1, "Low": 2}
    candidates = _dedupe_candidates(candidates)
    return sorted(
        candidates,
        key=lambda item: (
            -(int(item["year"]) if item.get("year") else 0),
            confidence_rank.get(item["confidence"], 9),
            item["source_label"],
        ),
    )
