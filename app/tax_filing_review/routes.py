import os
from math import isfinite
from fnmatch import fnmatch
from pathlib import Path

from flask import abort, current_app, redirect, render_template, request, session, url_for
from flask_login import login_required
from werkzeug.utils import secure_filename

from utils import get_tax_filing_alignment_summary, parse_float_value
from app.services.tax_evidence_service import (
    TAX_EVIDENCE_TYPE_CHOICES,
    classify_tax_evidence,
    get_tax_evidence_inventory_summary,
    infer_tax_evidence_year,
    infer_tax_evidence_years_from_file,
    tax_evidence_type_label,
)
from app.services.tax_filing_import_service import import_tax_total_records
from app.services.tax_total_extraction_service import get_pdf_totals_review, get_suggested_filed_totals
from app.services.auto_link_service import AutoLinkService

from . import blueprint


TAX_EVIDENCE_SCAN_EXTENSIONS = {".pdf", ".csv", ".xlsx", ".xls", ".txt", ".png", ".jpg", ".jpeg"}
MAX_EVIDENCE_UPLOAD_BYTES = 32 * 1024 * 1024
EVIDENCE_UPLOAD_ERRORS = {
    'type': 'Choose a PDF, CSV, Excel workbook, text file, or JPEG/PNG image.',
    'empty': 'The selected file is empty. Choose the original document or record a reference.',
    'size': 'The selected file is over 32 MiB. Keep it locally and record a reference instead.',
    'save': 'Gainz could not save the local copy. Check the evidence folder and try again.',
}
DEFAULT_EVIDENCE_SCAN_EXCLUDE_FOLDERS = [
    "90_Gainz_Product_Review_Archive",
    "Gainz_v*_validation_*",
    "gainz_audit_packet_*",
    "downloads",
    "package",
    "exports",
    "audit_packets",
    "uploads",
    "screenshots",
    "renders",
]
DEFAULT_EVIDENCE_SCAN_EXCLUDE_FILES = [
    "*manifest*",
    "*inventory*",
    "*packet_status*",
    "*readme_first*",
    "*reconciliation_work_order*",
    "*suggested_filed_totals*",
    "gainz_*review*",
    "gainz_*validation*",
]
EVIDENCE_SCAN_PRESETS = {
    "crypto_tax_evidence": {
        "label": "Crypto tax evidence only",
        "extensions": {".pdf", ".csv", ".xlsx", ".xls"},
        "include_keywords": [
            "crypto",
            "bitcoin",
            "btc",
            "coinbase",
            "cash app",
            "8949",
            "schedule d",
            "capital gain",
            "gain loss",
            "tax workbook",
        ],
        "exclude_keywords": ["w2", "1098", "1099-int", "mortgage", "paystub"],
    },
    "filed_returns": {
        "label": "Filed returns only",
        "extensions": {".pdf"},
        "include_keywords": ["1040", "return", "filed", "form 8949", "schedule d"],
        "exclude_keywords": ["estimate", "worksheet", "workbook"],
    },
    "payment_receipts": {
        "label": "Payment receipts only",
        "extensions": {".pdf", ".txt", ".png", ".jpg", ".jpeg"},
        "include_keywords": ["payment", "receipt", "confirmation", "direct pay", "eftps", "paid"],
        "exclude_keywords": ["worksheet", "workbook"],
    },
    "transaction_csvs": {
        "label": "Transaction CSVs only",
        "extensions": {".csv"},
        "include_keywords": ["coinbase", "cash app", "gdax", "transaction", "trades", "fills", "tax"],
        "exclude_keywords": [],
    },
}


def _detected_tax_folder():
    candidate = Path.home() / "OneDrive" / "Taxes"
    return str(candidate) if candidate.exists() and candidate.is_dir() else ""


def _scan_location_choices():
    choices = {
        "uploaded_evidence": str(_tax_evidence_upload_dir()),
    }
    detected_tax_folder = _detected_tax_folder()
    if detected_tax_folder:
        choices["detected_taxes"] = detected_tax_folder
    return choices


def _guided_requested():
    return str(
        request.form.get("guided")
        or request.args.get("guided")
        or ""
    ).strip().lower() in {"1", "true", "yes", "on"}


def _tax_review_redirect_args(**kwargs):
    args = {}
    if _guided_requested():
        args["guided"] = 1
    args.update(kwargs)
    return args


def _scan_redirect_args(**kwargs):
    args = _tax_review_redirect_args()
    for field in (
        "scan_location",
        "scan_preset",
        "evidence_years",
        "include_keywords",
        "exclude_keywords",
        "year",
        "question",
        "scan",
    ):
        value = (request.form.get(field) or "").strip()
        if value:
            args[field] = value

    file_types = [value for value in request.form.getlist("evidence_file_types") if value]
    if file_types:
        args["evidence_file_types"] = ",".join(file_types)

    args["recursive"] = "1" if request.form.get("recursive") == "1" else "0"
    if request.form.get("copy_scanned_evidence") == "1":
        args["copy_scanned_evidence"] = "1"

    args.update(kwargs)
    return args


def _scan_folder_for_location():
    scan_location = (request.form.get("scan_location") or "").strip()
    folder = _scan_location_choices().get(scan_location) or _detected_tax_folder()
    if not folder:
        folder = str(_tax_evidence_upload_dir())
    return Path(folder).resolve()


def _available_years(alignment):
    years = {row["year"] for row in alignment["rows"]}
    return sorted(years, reverse=True)


GUIDED_TAX_SESSION_KEY = "gainz_guided_tax_evidence"
GUIDED_TAX_QUESTIONS = {"filing", "crypto", "documents", "totals", "payment", "receipt"}


def _guided_tax_state(year):
    all_state = session.get(GUIDED_TAX_SESSION_KEY) or {}
    return dict(all_state.get(str(int(year))) or {})


def _save_guided_tax_state(year, state):
    all_state = dict(session.get(GUIDED_TAX_SESSION_KEY) or {})
    all_state[str(int(year))] = dict(state)
    session[GUIDED_TAX_SESSION_KEY] = all_state
    session.modified = True


def _clear_guided_tax_state(year):
    all_state = dict(session.get(GUIDED_TAX_SESSION_KEY) or {})
    all_state.pop(str(int(year)), None)
    session[GUIDED_TAX_SESSION_KEY] = all_state
    session.modified = True


def _guided_completed_tax_years(transactions):
    return {
        int(record["year"])
        for record in getattr(transactions, "tax_evidence_records", []) or []
        if record.get("year") not in (None, "")
        and record.get("evidence_type") in {"guided_year_complete", "zero_confirmation"}
    }


def _guided_tax_error_redirect(year, question, error):
    return redirect(url_for(
        "tax_filing_review_blueprint.index",
        guided=1,
        year=year,
        question=question,
        evidence_error=error,
    ))


def _format_year_list(years):
    sorted_years = sorted(int(year) for year in years if year)
    if not sorted_years:
        return ""

    if len(sorted_years) > 3:
        return f"{sorted_years[0]}-{sorted_years[-1]}"

    return ", ".join(str(year) for year in sorted_years)


def _optional_year(value, *fallback_values):
    if value not in (None, ""):
        try:
            return int(value)
        except (TypeError, ValueError):
            pass

    return infer_tax_evidence_year(*fallback_values)


def _tax_evidence_upload_dir():
    upload_dir = Path(current_app.config.get("INSTANCE_PATH", current_app.instance_path)) / "tax_evidence"
    upload_dir.mkdir(parents=True, exist_ok=True)
    return upload_dir


def _split_filter_values(value):
    raw_values = value if isinstance(value, list) else [value]
    values = []
    for raw_value in raw_values:
        for part in str(raw_value or "").replace(";", ",").replace("\n", ",").split(","):
            part = part.strip().lower()
            if part:
                values.append(part)
    return values


def _scan_year_filters():
    years = set()
    for value in _split_filter_values(request.form.get("evidence_years") or ""):
        try:
            year = int(value)
        except ValueError:
            continue
        if 2009 <= year <= 2100:
            years.add(year)
    return years


def _scan_extension_filters():
    preset = EVIDENCE_SCAN_PRESETS.get(request.form.get("scan_preset") or "")
    if preset:
        return set(preset["extensions"])

    requested = _split_filter_values(request.form.getlist("evidence_file_types"))
    if not requested:
        return TAX_EVIDENCE_SCAN_EXTENSIONS

    extensions = set()
    for value in requested:
        extension = value if value.startswith(".") else f".{value}"
        if extension in TAX_EVIDENCE_SCAN_EXTENSIONS:
            extensions.add(extension)

    return extensions or TAX_EVIDENCE_SCAN_EXTENSIONS


def _scan_keyword_filters(form_name, preset_key):
    preset = EVIDENCE_SCAN_PRESETS.get(request.form.get("scan_preset") or "")
    values = []
    if preset:
        values.extend(preset.get(preset_key, []))
    values.extend(_split_filter_values(request.form.get(form_name) or ""))
    deduped = []
    for value in values:
        normalized = str(value or "").strip().lower()
        if normalized and normalized not in deduped:
            deduped.append(normalized)
    return deduped


def _path_matches_scan_filters(
    path,
    years,
    include_keywords,
    exclude_keywords,
    detected_years=None,
):
    detected_years = set(detected_years or [])
    if years and not (set(years) & detected_years):
        return False

    searchable_text = str(path).lower()
    if include_keywords and not any(keyword in searchable_text for keyword in include_keywords):
        return False

    if exclude_keywords and any(keyword in searchable_text for keyword in exclude_keywords):
        return False

    return True


def _default_excluded_scan_folder(path):
    for part in Path(path).parts:
        normalized_part = str(part).strip().lower()
        for pattern in DEFAULT_EVIDENCE_SCAN_EXCLUDE_FOLDERS:
            if fnmatch(normalized_part, pattern.lower()):
                return pattern
    return ""


def _default_excluded_scan_file(path):
    normalized_name = Path(path).name.strip().lower()
    return next(
        (pattern for pattern in DEFAULT_EVIDENCE_SCAN_EXCLUDE_FILES if fnmatch(normalized_name, pattern.lower())),
        "",
    )


class EvidenceUploadError(ValueError):
    pass


@blueprint.errorhandler(EvidenceUploadError)
def evidence_upload_failed(error):
    args = _tax_review_redirect_args(upload_error=str(error))
    question = request.form.get('question') or {
        'tax_filing_review_blueprint.save_guided_year_review': 'documents',
        'tax_filing_review_blueprint.save_guided_payment_review': 'payment',
    }.get(request.endpoint)
    if question in {'documents', 'payment'}:
        args.update(guided=1, question=question, year=request.form.get('year', type=int))
    return redirect(url_for('tax_filing_review_blueprint.index', **args))


def _save_uploaded_evidence(file_storage):
    if not file_storage or not file_storage.filename:
        return ""

    safe_name = secure_filename(file_storage.filename)
    if Path(safe_name).suffix.lower() not in TAX_EVIDENCE_SCAN_EXTENSIONS:
        raise EvidenceUploadError('type')
    try:
        size = file_storage.stream.seek(0, os.SEEK_END)
        file_storage.stream.seek(0)
    except OSError as exc:
        raise EvidenceUploadError('save') from exc
    if not size:
        raise EvidenceUploadError('empty')
    if size > MAX_EVIDENCE_UPLOAD_BYTES:
        raise EvidenceUploadError('size')

    try:
        folder = _tax_evidence_upload_dir()
        name = Path(safe_name)
        destination = folder / name
        index = 2
        while True:
            try:
                output = destination.open('xb')
                break
            except FileExistsError:
                destination = folder / f'{name.stem}_{index}{name.suffix}'
                index += 1
        try:
            with output:
                file_storage.save(output)
        except OSError:
            destination.unlink(missing_ok=True)
            raise
        return str(destination)
    except OSError as exc:
        raise EvidenceUploadError('save') from exc


def _add_tax_evidence_record(
    transactions,
    year,
    reference,
    evidence_type,
    notes,
    copy_to_packet=False,
    trusted_path=False,
):
    evidence_type = classify_tax_evidence(reference, notes, evidence_type)
    if year not in (None, ""):
        record_year = _optional_year(year)
    elif trusted_path:
        detected_years = infer_tax_evidence_years_from_file(reference)
        record_year = detected_years[0] if len(detected_years) == 1 else None
    else:
        record_year = _optional_year(year, reference, notes)
    label = os.path.basename(str(reference)) if reference else tax_evidence_type_label(evidence_type)
    evidence_path = reference if trusted_path else ""

    return transactions.set_tax_evidence_record(
        year=record_year,
        evidence_type=evidence_type,
        evidence_label=label,
        evidence_path=evidence_path,
        copy_to_packet=bool(copy_to_packet and evidence_path),
        notes=notes,
    )


def _money_from_form_or_existing(form_name, record_field, existing_record):
    raw_value = request.form.get(form_name)
    if raw_value in (None, "") and existing_record:
        return existing_record.get(record_field)

    return parse_float_value(raw_value)


def _existing_text_or_form(form_name, record_field, existing_record):
    raw_value = request.form.get(form_name)
    if raw_value in (None, "") and existing_record:
        return existing_record.get(record_field, "")

    return raw_value or ""


@blueprint.route('/', methods=['GET'])
@login_required
def index():
    transactions = current_app.config['transactions']
    alignment = get_tax_filing_alignment_summary(transactions)
    evidence_inventory = get_tax_evidence_inventory_summary(transactions, alignment)
    suggested_totals = get_suggested_filed_totals(transactions)
    guided_mode = _guided_requested()
    selected_scan_location = request.args.get("scan_location") or "detected_taxes"
    selected_evidence_file_types = {
        value
        for value in (request.args.get("evidence_file_types") or "").split(",")
        if value
    } or set(TAX_EVIDENCE_SCAN_EXTENSIONS)

    template_name = 'tax_filing_review_guided.html' if guided_mode else 'tax_filing_review.html'
    review_rows = evidence_inventory.get("review_rows") or []
    all_rows = evidence_inventory.get("rows") or []
    available_row_years = {int(row["year"]) for row in all_rows if row.get("year")}
    completed_guided_years = _guided_completed_tax_years(transactions)
    guided_pending_rows = [
        row for row in all_rows
        if row.get("year") and int(row["year"]) not in completed_guided_years
        and row.get("status") != "Open tax year - filing not due"
    ]
    try:
        selected_year = int(request.args.get("year"))
    except (TypeError, ValueError):
        selected_year = None
    if selected_year not in available_row_years:
        selected_year = (
            int(guided_pending_rows[0]["year"])
            if guided_mode and guided_pending_rows
            else int(review_rows[0]["year"])
            if review_rows
            else int(all_rows[0]["year"]) if all_rows else None
        )
    if guided_mode and not guided_pending_rows and request.args.get("year") in (None, ""):
        selected_year = None
    selected_year_row = next(
        (row for row in all_rows if int(row["year"]) == selected_year),
        None,
    )
    selected_year_evidence = [
        row
        for row in evidence_inventory.get("evidence_records", [])
        if selected_year is not None and row.get("year") not in (None, "")
        and int(row["year"]) == selected_year
    ]
    guided_question = str(request.args.get("question") or "filing").strip().lower()
    if guided_question not in GUIDED_TAX_QUESTIONS:
        guided_question = "filing"
    guided_year_state = _guided_tax_state(selected_year) if selected_year is not None else {}
    pending_years = [int(row["year"]) for row in guided_pending_rows if row.get("year")]
    guided_year_index = pending_years.index(selected_year) + 1 if selected_year in pending_years else 1
    selected_tax_year_record = transactions.get_tax_year_record(selected_year) if selected_year is not None else None

    return render_template(
        template_name,
        alignment=alignment,
        evidence_inventory=evidence_inventory,
        suggested_totals=suggested_totals,
        guided_mode=guided_mode,
        selected_scan_preset=request.args.get("scan_preset") or "",
        selected_scan_years=request.args.get("evidence_years") or "",
        selected_include_keywords=request.args.get("include_keywords") or "",
        selected_exclude_keywords=request.args.get("exclude_keywords") or "",
        selected_evidence_file_types=selected_evidence_file_types,
        selected_recursive=request.args.get("recursive", "1") != "0",
        selected_copy_scanned_evidence=request.args.get("copy_scanned_evidence") == "1",
        evidence_type_choices=TAX_EVIDENCE_TYPE_CHOICES,
        evidence_scan_presets=[
            {"value": value, "label": preset["label"]}
            for value, preset in EVIDENCE_SCAN_PRESETS.items()
        ],
        scan_locations=[
            {
                "value": value,
                "label": {
                    "detected_taxes": "Detected Taxes folder",
                    "uploaded_evidence": "Gainz uploaded evidence folder",
                }.get(value, value),
                "path": path,
                "selected": value == selected_scan_location,
            }
            for value, path in _scan_location_choices().items()
        ],
        available_years=_available_years(alignment),
        saved_year=request.args.get("saved_year"),
        saved_evidence=request.args.get("saved_evidence"),
        imported_document=next((row for row in transactions.tax_evidence_records
                                if row['evidence_id'] == request.args.get('review_document')), None),
        saved_suggestion=request.args.get("saved_suggestion"),
        research_year=request.args.get("research_year"),
        imported_tax_rows=request.args.get("imported_tax_rows"),
        skipped_tax_rows=request.args.get("skipped_tax_rows"),
        evidence_upload_accept=','.join(sorted(TAX_EVIDENCE_SCAN_EXTENSIONS)),
        evidence_upload_error=EVIDENCE_UPLOAD_ERRORS.get(request.args.get('upload_error')),
        tax_import_error=request.args.get("tax_import_error"),
        skipped_evidence_folders=request.args.get("skipped_evidence_folders"),
        scan_completed_years=request.args.get("scan_completed_years"),
        default_evidence_scan_exclude_folders=DEFAULT_EVIDENCE_SCAN_EXCLUDE_FOLDERS,
        selected_year=selected_year,
        selected_year_row=selected_year_row,
        selected_year_evidence=selected_year_evidence,
        guided_question=guided_question,
        guided_year_state=guided_year_state,
        guided_scan_mode=request.args.get("scan") == "1",
        completed_guided_years=completed_guided_years,
        guided_year_index=guided_year_index,
        selected_tax_year_record=selected_tax_year_record or {},
        guided_year_count=len([
            row for row in all_rows if row.get("status") != "Open tax year - filing not due"
        ]),
        guided_review_count=len(guided_pending_rows),
    )


def _preserved_tax_year_values(transactions, year, filing_status):
    existing = transactions.get_tax_year_record(year) or {}
    return {
        "year": year,
        "reported_proceeds": existing.get("reported_proceeds"),
        "reported_cost_basis": existing.get("reported_cost_basis"),
        "reported_gain_loss": existing.get("reported_gain_loss"),
        "tax_paid": existing.get("tax_paid"),
        "filing_status": filing_status,
        "evidence_reference": existing.get("evidence_reference", ""),
        "notes": existing.get("notes", ""),
    }


@blueprint.route('/guided/question', methods=['POST'])
@login_required
def save_guided_tax_question():
    transactions = current_app.config['transactions']
    try:
        year = int(request.form.get("year"))
    except (TypeError, ValueError):
        return _guided_tax_error_redirect("", "filing", "year")

    question = str(request.form.get("question") or "").strip().lower()
    answer = str(request.form.get("answer") or "").strip().lower()
    state = _guided_tax_state(year)
    imported_document = None
    note = str(request.form.get("notes") or "").strip()
    if note:
        state["notes"] = note

    if question == "filing":
        if answer not in {"filed", "not_filed", "unknown"}:
            return _guided_tax_error_redirect(year, question, "answer")
        state["filing"] = answer
        next_question = "crypto" if answer == "filed" else "payment"

    elif question == "crypto":
        if answer not in {"included", "not_included", "unknown"}:
            return _guided_tax_error_redirect(year, question, "answer")
        state["crypto"] = answer
        next_question = "documents" if answer in {"included", "unknown"} else "payment"

    elif question == "documents":
        if answer == "scan_folder":
            _save_guided_tax_state(year, state)
            return redirect(url_for(
                "tax_filing_review_blueprint.index",
                guided=1,
                year=year,
                question="documents",
                scan=1,
            ))
        if answer not in {"choose_file", "reference_path", "no_documents", "unknown"}:
            return _guided_tax_error_redirect(year, question, "answer")

        reference = ""
        trusted_path = False
        document_type = str(request.form.get("document_type") or "form_8949").strip().lower()
        allowed_document_types = {"auto", "filed_return", "form_8949", "schedule_d", "crypto_workbook", "broker_form", "other"}
        if document_type not in allowed_document_types:
            document_type = "other"

        if answer == "choose_file":
            reference = _save_uploaded_evidence(request.files.get("evidence_file"))
            trusted_path = bool(reference and os.path.exists(reference))
        elif answer == "reference_path":
            reference = str(request.form.get("evidence_reference") or "").strip()
            trusted_path = bool(reference and os.path.exists(reference))

        if answer in {"choose_file", "reference_path"} and not reference:
            return _guided_tax_error_redirect(year, question, "document_reference")

        if reference:
            imported_document = _add_tax_evidence_record(
                transactions,
                year=year,
                reference=reference,
                evidence_type=document_type,
                notes=note or "Tax document identified by the user during guided review.",
                copy_to_packet=request.form.get("copy_to_packet") == "1",
                trusted_path=trusted_path,
            )
            transactions.save(description=f"Recorded guided tax document for {year}")
        state.update({
            "documents": answer,
            "document_type": imported_document['evidence_type'] if imported_document else "",
            "document_reference": reference,
            "document_evidence_id": imported_document['evidence_id'] if imported_document else "",
        })
        next_question = (
            "totals"
            if state.get("filing") == "filed" and state.get("crypto") != "not_included"
            else "payment"
        )

    elif question == "totals":
        if answer not in {"enter_totals", "not_confirmed", "unknown"}:
            return _guided_tax_error_redirect(year, question, "answer")
        if answer == "enter_totals":
            raw_totals = {
                "reported_proceeds": request.form.get("reported_proceeds"),
                "reported_cost_basis": request.form.get("reported_cost_basis"),
                "reported_gain_loss": request.form.get("reported_gain_loss"),
            }
            if not any(value not in (None, "") for value in raw_totals.values()):
                return _guided_tax_error_redirect(year, question, "filed_totals")
            try:
                for field, value in raw_totals.items():
                    state[field] = parse_float_value(value) if value not in (None, "") else None
            except (TypeError, ValueError):
                return _guided_tax_error_redirect(year, question, "filed_totals")
        state["totals"] = answer
        next_question = "payment"

    elif question == "payment":
        if answer not in {"have_payment_evidence", "no_separate_payment", "unknown"}:
            return _guided_tax_error_redirect(year, question, "answer")
        reference = ""
        trusted_path = False
        if answer == "have_payment_evidence":
            reference = _save_uploaded_evidence(request.files.get("payment_file"))
            reference = reference or str(request.form.get("payment_reference") or "").strip()
            trusted_path = bool(reference and os.path.exists(reference))
            if not reference:
                return _guided_tax_error_redirect(year, question, "payment_reference")
            imported_document = _add_tax_evidence_record(
                transactions,
                year=year,
                reference=reference,
                evidence_type="payment_receipt",
                notes=note or "Payment or refund evidence identified by the user during guided review.",
                copy_to_packet=request.form.get("copy_to_packet") == "1",
                trusted_path=trusted_path,
            )
            transactions.save(description=f"Recorded guided payment evidence for {year}")
        state.update({"payment": answer, "payment_reference": reference})
        next_question = "receipt"

    elif question == "receipt":
        if answer != "complete":
            return _guided_tax_error_redirect(year, question, "answer")

        filing_status = {
            "filed": (
                "Filed - crypto totals confirmed"
                if state.get("totals") == "enter_totals"
                else "Filed - crypto totals not confirmed"
            ),
            "not_filed": "Not filed",
            "unknown": "Needs research",
        }.get(state.get("filing"), "Needs research")
        values = _preserved_tax_year_values(transactions, year, filing_status)
        for field in ("reported_proceeds", "reported_cost_basis", "reported_gain_loss"):
            if field in state:
                values[field] = state[field]
        evidence_id = state.get('document_evidence_id')
        if state.get("document_reference") and (not evidence_id or any(
            document['evidence_id'] == evidence_id and document['year'] == year
            for document in transactions.tax_evidence_records
        )):
            values["evidence_reference"] = state["document_reference"]

        summary_parts = [
            f"Federal return: {state.get('filing', 'unknown')}",
            f"Crypto inclusion: {state.get('crypto', 'not asked')}",
            f"Tax documents: {state.get('documents', 'not identified')}",
            f"Filed totals: {state.get('totals', 'not entered')}",
            f"Payment evidence: {state.get('payment', 'unknown')}",
        ]
        if state.get("notes"):
            summary_parts.append(f"User note: {state['notes']}")
        guided_summary = "; ".join(summary_parts)
        existing_notes = str(values.get("notes") or "").strip()
        note_parts = [existing_notes] if existing_notes else []
        if guided_summary and guided_summary not in existing_notes:
            note_parts.append(guided_summary)
        values["notes"] = "; ".join(note_parts)
        transactions.set_tax_year_record(**values)
        transactions.set_tax_evidence_record(
            year=year,
            evidence_type="guided_year_complete",
            evidence_label=f"{year} guided tax evidence review",
            evidence_path="",
            copy_to_packet=False,
            notes=guided_summary,
        )
        transactions.save(description=f"Completed guided tax evidence review for {year}")
        AutoLinkService().ensure_default_fifo_links(transactions, reason="guided filed tax evidence update")
        _clear_guided_tax_state(year)
        return redirect(url_for(
            "tax_filing_review_blueprint.index",
            guided=1,
            saved_year=year,
            year_completed=1,
        ))

    else:
        return _guided_tax_error_redirect(year, "filing", "question")

    _save_guided_tax_state(year, state)
    return redirect(url_for(
        "tax_filing_review_blueprint.index",
        guided=1,
        year=year,
        question=next_question,
        saved_question=question,
        review_document=imported_document['evidence_id'] if imported_document and imported_document['evidence_path'] else None,
    ))


@blueprint.route('/guided/year', methods=['POST'])
@login_required
def save_guided_year_review():
    transactions = current_app.config['transactions']
    try:
        year = int(request.form.get("year"))
    except (TypeError, ValueError):
        return redirect(url_for('tax_filing_review_blueprint.index', guided=1, evidence_error="year"))

    decision = str(request.form.get("decision") or "").strip().lower()
    note = str(request.form.get("notes") or "").strip()
    reference = _save_uploaded_evidence(request.files.get("evidence_file"))
    reference = reference or str(request.form.get("evidence_reference") or "").strip()

    if decision == "filed_return":
        values = _preserved_tax_year_values(transactions, year, "Filed - totals not yet confirmed")
        for field in ("reported_proceeds", "reported_cost_basis", "reported_gain_loss"):
            raw_value = request.form.get(field)
            if raw_value not in (None, ""):
                values[field] = parse_float_value(raw_value)
        values["evidence_reference"] = reference or values["evidence_reference"]
        values["notes"] = "; ".join(value for value in (values["notes"], note) if value)
        transactions.set_tax_year_record(**values)
        if reference:
            _add_tax_evidence_record(
                transactions,
                year=year,
                reference=reference,
                evidence_type="filed_return",
                notes=note or "Filed return identified by the user during guided review.",
                copy_to_packet=request.form.get("copy_to_packet") == "1",
                trusted_path=os.path.exists(reference),
            )
        transactions.save(description=f"Recorded guided filed-return evidence for {year}")
        AutoLinkService().ensure_default_fifo_links(transactions, reason="filed tax evidence update")
        return redirect(url_for(
            'tax_filing_review_blueprint.index',
            guided=1,
            year=year,
            question="payment",
            saved_year=year,
        ))

    if decision == "zero_confirmed":
        transactions.set_tax_evidence_record(
            year=year,
            evidence_type="zero_confirmation",
            evidence_label=f"{year} no crypto filing activity confirmed by user",
            evidence_path="",
            copy_to_packet=False,
            notes=note or "User confirmed no crypto filing activity or that the year was not applicable.",
        )
    elif decision in {"not_filed", "needs_research"}:
        status = "Not filed - needs research" if decision == "not_filed" else "Needs research"
        values = _preserved_tax_year_values(transactions, year, status)
        values["notes"] = "; ".join(value for value in (values["notes"], note or status) if value)
        transactions.set_tax_year_record(**values)
    else:
        return redirect(url_for(
            'tax_filing_review_blueprint.index',
            guided=1,
            year=year,
            evidence_error="decision",
        ))

    transactions.save(description=f"Recorded guided tax evidence decision for {year}")
    return redirect(url_for('tax_filing_review_blueprint.index', guided=1, saved_year=year))


@blueprint.route('/guided/payment', methods=['POST'])
@login_required
def save_guided_payment_review():
    transactions = current_app.config['transactions']
    try:
        year = int(request.form.get("year"))
    except (TypeError, ValueError):
        return redirect(url_for('tax_filing_review_blueprint.index', guided=1, evidence_error="year"))

    decision = str(request.form.get("payment_decision") or "").strip().lower()
    note = str(request.form.get("notes") or "").strip()
    reference = _save_uploaded_evidence(request.files.get("payment_file"))
    reference = reference or str(request.form.get("payment_reference") or "").strip()
    if decision == "have_payment_evidence" and not reference:
        return redirect(url_for(
            'tax_filing_review_blueprint.index',
            guided=1,
            year=year,
            question="payment",
            evidence_error="payment_reference",
        ))

    if decision == "have_payment_evidence":
        _add_tax_evidence_record(
            transactions,
            year=year,
            reference=reference,
            evidence_type="payment_receipt",
            notes=(
                ((note + " ") if note else "")
                + "Payment evidence is not attributed specifically to crypto tax."
            ),
            copy_to_packet=request.form.get("copy_to_packet") == "1",
            trusted_path=os.path.exists(reference),
        )
    elif decision in {"no_separate_payment", "needs_research"}:
        transactions.set_tax_evidence_record(
            year=year,
            evidence_type="other",
            evidence_label=f"{year} payment evidence review",
            evidence_path="",
            copy_to_packet=False,
            notes=(
                note
                or (
                    "User reported no separate payment evidence; this does not establish tax attributable to crypto."
                    if decision == "no_separate_payment"
                    else "Payment evidence needs research; no crypto-specific tax amount was inferred."
                )
            ),
        )
    else:
        return redirect(url_for(
            'tax_filing_review_blueprint.index',
            guided=1,
            year=year,
            question="payment",
            evidence_error="payment_decision",
        ))

    transactions.save(description=f"Recorded guided payment evidence review for {year}")
    return redirect(url_for('tax_filing_review_blueprint.index', guided=1, saved_year=year, payment_saved=1))


@blueprint.route('/save', methods=['POST'])
@login_required
def save_tax_year_record():
    transactions = current_app.config['transactions']
    year = int(request.form.get("year"))

    transactions.set_tax_year_record(
        year=year,
        reported_proceeds=parse_float_value(request.form.get("reported_proceeds")),
        reported_cost_basis=parse_float_value(request.form.get("reported_cost_basis")),
        reported_gain_loss=parse_float_value(request.form.get("reported_gain_loss")),
        tax_paid=parse_float_value(request.form.get("tax_paid")),
        filing_status=request.form.get("filing_status") or "Filed",
        evidence_reference=request.form.get("evidence_reference") or "",
        notes=request.form.get("notes") or "",
        totals_scope=request.form.get('totals_scope') or 'unconfirmed',
        reported_short_gain_loss=parse_float_value(request.form.get('reported_short_gain_loss')),
        reported_long_gain_loss=parse_float_value(request.form.get('reported_long_gain_loss')),
        tax_paid_scope=request.form.get('tax_paid_scope') or 'unconfirmed',
    )
    transactions.save(description=f"Recorded filed tax totals for {year}")
    AutoLinkService().ensure_default_fifo_links(
        transactions,
        reason="filed tax totals update",
    )

    return redirect(url_for('tax_filing_review_blueprint.index', **_tax_review_redirect_args(saved_year=year)))


@blueprint.route('/evidence/<evidence_id>/facts', methods=['GET', 'POST'])
@login_required
def evidence_facts(evidence_id):
    from app.services.evidence_provenance_service import (
        DOCUMENT_TYPE_CHOICES, FACT_TYPES, document_facts, document_hash, record_document_fact,
        retract_document_fact, review_document_detection,
    )
    transactions = current_app.config['transactions']
    document = next((row for row in transactions.tax_evidence_records if row['evidence_id'] == evidence_id), None)
    if document is None:
        abort(404)
    error = None
    saved = False
    detection_saved = False
    if request.method == 'POST':
        try:
            if request.form.get('action') == 'review_detection':
                document = review_document_detection(transactions, document, request.form.get('detected_year'),
                                                     request.form.get('detected_type'))
                detection_saved = True
            elif request.form.get('action') == 'retract':
                retract_document_fact(transactions, evidence_id, request.form.get('fact_id'),
                                      request.form.get('reason'), request.form.get('reviewed_by'))
            else:
                if request.form.get('confirmed') != 'on':
                    raise ValueError('Confirm that you checked the fact and year against the source.')
                record_document_fact(transactions, evidence_id, request.form.get('year'), request.form.get('field'),
                                     request.form.get('value'), request.form.get('scope'),
                                     request.form.get('source_locator'), request.form.get('reviewed_by'))
            saved = not detection_saved
        except ValueError as exc:
            error = str(exc)
        except OSError:
            error = 'The fact was not saved. Check local save permissions, then retry; your inputs remain below.'
    source = Path(document.get('evidence_path') or '')
    available = source.is_file()
    return render_template('evidence_facts.html', document=document, facts=document_facts(document),
                           pdf_review=get_pdf_totals_review(document),
                           detection_saved=detection_saved, detection_types=DOCUMENT_TYPE_CHOICES,
                           detection_available=available,
                           detection_current=bool(document.get('detection_source_sha256') and
                                                  document['detection_source_sha256'] == document_hash(document)),
                           detected_years=infer_tax_evidence_years_from_file(source, return_details=True)['candidate_years'] if available else [],
                           detected_type_label=tax_evidence_type_label(classify_tax_evidence(str(source))) if available else '',
                           fact_types=FACT_TYPES, error=error, saved=saved, revision=transactions.revision_num,
                           values={} if saved or detection_saved else request.form, guided=request.args.get('guided') == '1',
                           return_to=(request.args.get('return_to') if str(request.args.get('return_to') or '').startswith('/tax_filing_review/') else None))


@blueprint.route('/suggested_totals/confirm', methods=['POST'])
@login_required
def confirm_suggested_filed_totals():
    transactions = current_app.config['transactions']
    year = request.form.get("year", type=int)
    evidence_id = request.form.get("evidence_id")
    evidence = next((row for row in transactions.tax_evidence_records
                     if evidence_id and row.get('evidence_id') == evidence_id and row.get('year') == year), None)
    source = Path(evidence.get('evidence_path') or '') if evidence else None
    if not source or source.suffix.lower() not in {'.csv', '.xlsx'} or not source.is_file():
        abort(400, 'Only an available CSV or XLSX evidence record for this year can use this confirmation. Review PDF facts separately.')
    fields = ('reported_proceeds', 'reported_cost_basis', 'reported_gain_loss', 'tax_paid')
    try:
        submitted = {field: parse_float_value(request.form.get(field)) for field in fields
                     if request.form.get(field) not in (None, '')}
    except (TypeError, ValueError):
        abort(400, 'Enter a documented amount before confirming a suggestion.')
    if not submitted or any(value is None or not isfinite(value) for value in submitted.values()):
        abort(400, 'Enter at least one finite, documented amount before confirming a suggestion.')
    existing_record = transactions.get_tax_year_record(year)
    source_reference = str(source)
    source_note = request.form.get("source_note") or ""
    user_note = request.form.get("notes") or ""
    notes = "; ".join(
        note
        for note in (
            "Confirmed from Gainz suggested filed totals review.",
            source_note,
            user_note,
        )
        if note
    )

    transactions.set_tax_year_record(
        year=year,
        reported_proceeds=_money_from_form_or_existing("reported_proceeds", "reported_proceeds", existing_record),
        reported_cost_basis=_money_from_form_or_existing("reported_cost_basis", "reported_cost_basis", existing_record),
        reported_gain_loss=_money_from_form_or_existing("reported_gain_loss", "reported_gain_loss", existing_record),
        tax_paid=_money_from_form_or_existing("tax_paid", "tax_paid", existing_record),
        filing_status=request.form.get("filing_status") or _existing_text_or_form("filing_status", "filing_status", existing_record) or "Filed",
        evidence_reference=source_reference or _existing_text_or_form("evidence_reference", "evidence_reference", existing_record),
        notes=notes,
    )
    transactions.save(description=f"Confirmed suggested filed totals for {year}")
    AutoLinkService().ensure_default_fifo_links(
        transactions,
        reason="filed tax totals update",
    )

    return redirect(url_for('tax_filing_review_blueprint.index', **_tax_review_redirect_args(saved_year=year, saved_suggestion=1)))


@blueprint.route('/suggested_totals/research', methods=['POST'])
@login_required
def mark_suggested_filed_totals_needs_research():
    transactions = current_app.config['transactions']
    year = int(request.form.get("year"))
    existing_record = transactions.get_tax_year_record(year)
    source_reference = request.form.get("source_reference") or _existing_text_or_form("evidence_reference", "evidence_reference", existing_record)
    user_note = request.form.get("notes") or "Review source evidence before recording filed totals."
    source_label = os.path.basename(str(source_reference)) if source_reference else f"{year} suggested filed totals"
    evidence_label = f"{source_label} - filed totals need research"
    notes = "; ".join(
        note
        for note in (
            "Suggested filed totals marked Needs Research. No filed totals were recorded from this suggestion.",
            user_note,
        )
        if note
    )

    transactions.set_tax_evidence_record(
        year=year,
        evidence_type=classify_tax_evidence(source_reference, notes),
        evidence_label=evidence_label,
        evidence_path=source_reference if source_reference and os.path.exists(source_reference) else "",
        copy_to_packet=False,
        notes=notes,
    )
    transactions.save(description=f"Marked suggested filed totals for {year} as needs research")

    return redirect(url_for('tax_filing_review_blueprint.index', **_tax_review_redirect_args(research_year=year, saved_suggestion=1)))


@blueprint.route('/evidence', methods=['POST'])
@login_required
def save_tax_evidence_record():
    transactions = current_app.config['transactions']
    uploaded_path = _save_uploaded_evidence(request.files.get("evidence_file"))
    reference = uploaded_path or request.form.get("evidence_reference") or ""
    notes = request.form.get("evidence_notes") or ""
    copy_to_packet = request.form.get("copy_to_packet") == "1"

    if not reference and not notes:
        return redirect(url_for('tax_filing_review_blueprint.index', **_tax_review_redirect_args()))

    document = _add_tax_evidence_record(
        transactions,
        year=request.form.get("evidence_year"),
        reference=reference,
        evidence_type=request.form.get("evidence_type") or "auto",
        copy_to_packet=copy_to_packet,
        notes=notes,
        trusted_path=bool(uploaded_path),
    )
    transactions.save(description="Added tax evidence inventory item")

    return redirect(url_for('tax_filing_review_blueprint.index', **_tax_review_redirect_args(
        saved_evidence=1, review_document=document['evidence_id'] if document['evidence_path'] else None)))


@blueprint.route('/scan_evidence_folder', methods=['POST'])
@login_required
def scan_tax_evidence_folder():
    transactions = current_app.config['transactions']
    folder = _scan_folder_for_location()
    recursive = request.form.get("recursive") == "1"
    scan_preset = request.form.get("scan_preset") or ""
    scan_preset_label = EVIDENCE_SCAN_PRESETS.get(scan_preset, {}).get("label", "")
    year_filters = _scan_year_filters()
    extension_filters = _scan_extension_filters()
    include_keywords = _scan_keyword_filters("include_keywords", "include_keywords")
    exclude_keywords = _scan_keyword_filters("exclude_keywords", "exclude_keywords")
    copy_scanned_evidence = request.form.get("copy_scanned_evidence") == "1"
    scanned_years = set()

    if not folder.exists() or not folder.is_dir():
        return redirect(url_for('tax_filing_review_blueprint.index', **_scan_redirect_args(saved_evidence=0)))

    paths = folder.rglob("*") if recursive else folder.iterdir()
    added = 0
    reviewed_paths = {os.path.normcase(os.path.abspath(row['evidence_path']))
                      for row in transactions.tax_evidence_records
                      if row.get('evidence_path') and row.get('detection_reviewed_at')}
    skipped_default_folders = set()
    for path in sorted(paths):
        if added >= 500:
            break
        excluded_folder = _default_excluded_scan_folder(path)
        if excluded_folder:
            skipped_default_folders.add(excluded_folder)
            continue
        if _default_excluded_scan_file(path):
            continue
        if not path.is_file() or path.suffix.lower() not in extension_filters:
            continue
        if os.path.normcase(os.path.abspath(path)) in reviewed_paths:
            continue
        year_assignment = infer_tax_evidence_years_from_file(path, return_details=True)
        content_years = year_assignment['years']
        if not _path_matches_scan_filters(
            path,
            year_filters,
            include_keywords,
            exclude_keywords,
            detected_years=content_years,
        ):
            continue

        evidence_type = classify_tax_evidence(str(path))
        record_years = set(content_years)
        if year_filters:
            record_years &= year_filters
        for record_year in sorted(record_years) or [None]:
            if record_year:
                scanned_years.add(record_year)
            transactions.set_tax_evidence_record(
                year=record_year,
                evidence_type=evidence_type,
                evidence_label=path.name,
                evidence_path=str(path),
                copy_to_packet=copy_scanned_evidence,
                notes=(
                    (
                        f"Scanned from local evidence folder using preset: {scan_preset_label}. "
                        if scan_preset_label
                        else "Scanned from local evidence folder. "
                    )
                    + "Reference only unless marked for packet copy."
                    + (f" Tax year needs user confirmation: document context and year folder conflict ({', '.join(map(str, year_assignment['candidate_years']))}). No tax year was assigned." if year_assignment['needs_year_review'] else '')
                ),
            )
            added += 1

    if added:
        transactions.save(description=f"Scanned {added} tax evidence item(s)")

    return redirect(url_for(
        'tax_filing_review_blueprint.index',
        **_scan_redirect_args(
            saved_evidence=added,
            skipped_evidence_folders=len(skipped_default_folders),
            scan_completed_years=_format_year_list(year_filters or scanned_years),
        ),
    ))


@blueprint.route('/import_csv', methods=['POST'])
@login_required
def import_filed_totals_csv():
    transactions = current_app.config['transactions']
    file_storage = request.files.get("csv_file")
    if not file_storage or not file_storage.filename:
        return redirect(url_for('tax_filing_review_blueprint.index', **_tax_review_redirect_args()))

    try:
        summary = import_tax_total_records(file_storage, transactions, file_storage.filename)
        if summary["imported_count"]:
            transactions.save(description=f"Imported {summary['imported_count']} filed tax total record(s) from CSV")
            AutoLinkService().ensure_default_fifo_links(
                transactions,
                reason="filed tax totals import",
            )

        return redirect(url_for(
            'tax_filing_review_blueprint.index',
            **_tax_review_redirect_args(
                imported_tax_rows=summary["imported_count"],
                skipped_tax_rows=summary["skipped_count"],
            ),
        ))
    except Exception:
        current_app.logger.exception("Error importing filed totals CSV")
        return redirect(url_for('tax_filing_review_blueprint.index', **_tax_review_redirect_args(tax_import_error=1)))
