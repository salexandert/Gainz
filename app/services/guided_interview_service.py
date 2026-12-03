import hashlib

from flask import request, session, url_for

from app.services.import_warning_service import import_warning_review_rows
from app.services.packet_plan_service import reconciliation_work_order_rows
from app.services.tax_evidence_service import get_tax_evidence_inventory_summary
from utils import (
    get_audit_readiness_summary,
    get_multi_asset_holdings_reconciliation_table_data,
    get_tax_filing_alignment_summary,
)


GUIDED_STAGE_DEFINITIONS = (
    {
        "number": 1,
        "title": "Source Files",
        "short_title": "Sources",
        "endpoint": "import_transactions_blueprint.import_wizard",
        "values": {"guided": 1},
    },
    {
        "number": 2,
        "title": "Current Holdings",
        "short_title": "Holdings",
        "endpoint": "holdings_accounting_blueprint.holdings_accounting",
        "values": {"guided": 1, "mode": "declare"},
    },
    {
        "number": 3,
        "title": "Resolve Gaps",
        "short_title": "Gaps",
        "endpoint": "export_blueprint.review_queue",
        "values": {"guided": 1},
    },
    {
        "number": 4,
        "title": "Tax Evidence",
        "short_title": "Evidence",
        "endpoint": "tax_filing_review_blueprint.index",
        "values": {"guided": 1},
    },
    {
        "number": 5,
        "title": "Results",
        "short_title": "Results",
        "endpoint": "results_blueprint.index",
        "values": {"guided": 1},
    },
    {
        "number": 6,
        "title": "Export",
        "short_title": "Export",
        "endpoint": "export_blueprint.index",
        "values": {"guided": 1},
    },
)


def guided_shell_requested():
    if request.args.get("expert") in {"1", "true", "yes"}:
        return False
    if str(request.args.get("guided") or "").strip().lower() in {"1", "true", "yes", "on"}:
        return True
    if str(request.form.get("guided") or "").strip().lower() in {"1", "true", "yes", "on"}:
        return True
    return request.path == "/home/" or (
        request.method == "GET" and request.path.rstrip("/") == "/export/review_queue"
    )


def guided_stage_for_request():
    endpoint = request.endpoint or ""
    if endpoint.startswith("import_transactions_blueprint."):
        return 1
    if endpoint == "holdings_accounting_blueprint.holdings_accounting":
        return 3 if str(request.args.get("mode") or "").lower() == "reconcile" else 2
    if endpoint.startswith("holdings_accounting_blueprint."):
        return 2
    if endpoint.startswith("export_blueprint.review_queue"):
        return 3
    if endpoint.startswith("tax_filing_review_blueprint."):
        return 4
    if endpoint.startswith("results_blueprint."):
        return 5
    if endpoint.startswith("export_blueprint."):
        return 6
    return None


def _unlinked_sale_assets(transactions):
    return {
        str(getattr(transaction, "symbol", "") or "").upper()
        for transaction in getattr(transactions, "transactions", []) or []
        if getattr(transaction, "trans_type", "") == "sell"
        and float(getattr(transaction, "unlinked_quantity", 0) or 0) > 0.000000009
        and getattr(transaction, "symbol", None)
    }


def _reviewed_tax_years(transactions):
    reviewed = {
        int(row.get("year"))
        for row in getattr(transactions, "tax_evidence_records", []) or []
        if row.get("year") not in (None, "")
        and row.get("evidence_type") in {"zero_confirmation", "guided_year_complete"}
    }
    return reviewed


def guided_sources_signature(transactions):
    """Fingerprint the source list without counting internal reconciliation rows."""
    source_counts = {}
    for transaction in getattr(transactions, "transactions", []) or []:
        source = str(getattr(transaction, "source", None) or "").strip()
        if source.startswith("Gainz professional basis adjustment "):
            continue
        documented_prefix = "Gainz professional documented disposition from "
        if source.startswith(documented_prefix):
            source = source[len(documented_prefix):].strip()
        source = source or "Gainz manual entry"
        source_counts[source] = source_counts.get(source, 0) + 1

    source_rows = [
        f"{source}|{count}"
        for source, count in sorted(source_counts.items())
    ]

    warning_rows = import_warning_review_rows(
        getattr(transactions, "import_warnings", []) or [],
        transactions=transactions,
    )
    warning_state = [
        "|".join(str(row.get(key) or "") for key in ("warning", "decision", "note"))
        for row in warning_rows
    ]
    payload = "\n".join(sorted(source_rows) + sorted(warning_state))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def mark_guided_sources_complete(transactions):
    session["gainz_guided_sources_signature"] = guided_sources_signature(transactions)
    session.modified = True


def guided_sources_complete(transactions):
    if not getattr(transactions, "transactions", None):
        return False
    return session.get("gainz_guided_sources_signature") == guided_sources_signature(transactions)


def guided_results_signature(transactions):
    return ":".join(
        str(value)
        for value in (
            getattr(transactions, "revision_num", 0) or 0,
            len(getattr(transactions, "transactions", []) or []),
            len(getattr(transactions, "tax_year_records", []) or []),
            len(getattr(transactions, "tax_evidence_records", []) or []),
            len(getattr(transactions, "work_order_reviews", []) or []),
        )
    )


def mark_guided_results_reviewed(transactions):
    session["gainz_guided_results_signature"] = guided_results_signature(transactions)
    session.modified = True


def guided_results_reviewed(transactions):
    return session.get("gainz_guided_results_signature") == guided_results_signature(transactions)


def _stage_facts(transactions):
    transaction_count = len(getattr(transactions, "transactions", []) or [])
    warning_rows = import_warning_review_rows(
        getattr(transactions, "import_warnings", []) or [],
        transactions=transactions,
    )
    unreviewed_warning_rows = [row for row in warning_rows if not row.get("decision")]
    unresolved_warning_rows = [row for row in warning_rows if not row.get("is_resolved")]

    holdings_rows = (
        get_multi_asset_holdings_reconciliation_table_data(transactions)
        if transaction_count
        else []
    )
    assets_needing_holdings = {
        str(row[0]).upper()
        for row in holdings_rows
        if len(row) > 6 and row[6] == "Needs declared holdings"
    }
    mismatch_assets = {
        str(row[0]).upper()
        for row in holdings_rows
        if len(row) > 6 and row[6] == "Needs Review"
    }
    issue_assets = mismatch_assets | _unlinked_sale_assets(transactions)

    audit_readiness = get_audit_readiness_summary(transactions)
    work_order_rows = reconciliation_work_order_rows(audit_readiness, transactions)
    guided_gap_types = {
        "Missing acquisition basis",
        "Holdings explanation needed",
        "Reviewed import warning blocker",
        "Possible overlapping source files",
    }
    gap_rows = [row for row in work_order_rows if row.get("blocker_type") in guided_gap_types]
    open_gap_rows = [row for row in gap_rows if not row.get("review_decision")]

    alignment = get_tax_filing_alignment_summary(transactions)
    evidence_inventory = get_tax_evidence_inventory_summary(transactions, alignment)
    tax_years = {
        int(row["year"])
        for row in evidence_inventory.get("rows", [])
        if row.get("year") and row.get("status") != "Open tax year - filing not due"
    }
    open_tax_years = tax_years - _reviewed_tax_years(transactions)

    return {
        "transaction_count": transaction_count,
        "warning_rows": warning_rows,
        "unreviewed_warning_rows": unreviewed_warning_rows,
        "unresolved_warning_rows": unresolved_warning_rows,
        "assets_needing_holdings": sorted(assets_needing_holdings),
        "issue_assets": sorted(issue_assets),
        "open_issue_assets": sorted({str(row.get("asset") or "").upper() for row in open_gap_rows if row.get("asset")}),
        "gap_rows": gap_rows,
        "open_gap_rows": open_gap_rows,
        "tax_years": sorted(tax_years),
        "open_tax_years": sorted(open_tax_years),
        "alignment": alignment,
        "audit_readiness": audit_readiness,
    }


def _stage_statuses(transactions, facts):
    source_complete = (
        bool(facts["transaction_count"])
        and not facts["unreviewed_warning_rows"]
        and guided_sources_complete(transactions)
    )
    holdings_complete = source_complete and not facts["assets_needing_holdings"]
    gaps_complete = holdings_complete and not facts["open_gap_rows"]
    evidence_complete = gaps_complete and not facts["open_tax_years"]
    results_complete = evidence_complete and guided_results_reviewed(transactions)

    completion = (
        source_complete,
        holdings_complete,
        gaps_complete,
        evidence_complete,
        results_complete,
        False,
    )
    first_incomplete = next((index + 1 for index, done in enumerate(completion) if not done), 6)
    max_accessible = 6 if session.get('gainz_research_mode') and facts['transaction_count'] else min(first_incomplete, 6)

    audit_readiness = facts["audit_readiness"]
    statuses = []
    for index, done in enumerate(completion, start=1):
        if done:
            status = "Complete"
            state = "complete"
        elif index == first_incomplete:
            status = "Current"
            state = "current"
        else:
            status = "Locked"
            state = "locked"
        statuses.append({"complete": done, "status": status, "state": state})

    if source_complete and facts["unresolved_warning_rows"]:
        statuses[0]["status"] = "Reviewed with draft limits"
    if session.get('gainz_research_mode'):
        for number, status in enumerate(statuses, start=1):
            if not status['complete'] and number <= max_accessible:
                status.update(status='Research path' if number < 6 else 'Research packet', state='review')
    if gaps_complete and facts["gap_rows"]:
        statuses[2]["status"] = "Reviewed with draft limits"
    if evidence_complete and facts["tax_years"] and facts["alignment"].get("overall_status") != "Aligned":
        statuses[3]["status"] = "Reviewed with draft limits"
    if first_incomplete == 6:
        statuses[5].update({
            "status": "Ready" if audit_readiness.get("is_ready") else "Draft available",
            "state": "current",
        })

    return statuses, first_incomplete, max_accessible, audit_readiness


def _stage_prompt(number, facts, audit_readiness):
    if number == 1:
        if not facts["transaction_count"]:
            return {
                "question": "Where are your crypto transaction records?",
                "why": "Gainz needs at least one source file before it can compare holdings or calculate basis.",
                "action": "Add a source file",
            }
        if not audit_readiness.get('input_reliability', {}).get('passed', True):
            return {'question': 'Do the imported records preserve the original events?',
                    'why': 'Source interpretation or completeness needs correction before holdings or tax totals can be trusted.',
                    'action': 'Review source repairs'}
        if facts["unreviewed_warning_rows"]:
            count = len(facts["unreviewed_warning_rows"])
            return {
                "question": "What happened in the next import warning?",
                "why": f"{count} warning{'s' if count != 1 else ''} still need a decision before the source review is complete.",
                "action": "Review the next warning",
            }
        return {
            "question": "Have you added every source file for this review?",
            "why": "A complete source list makes later holdings and missing-basis questions more reliable.",
            "action": "Confirm the source list",
        }
    if number == 2:
        return {
            "question": "What crypto assets do you hold today?",
            "why": "Gainz compares your declared quantities with imported activity to find missing transfers or disposals.",
            "action": "Enter current holdings",
        }
    if number == 3:
        row = facts["open_gap_rows"][0] if facts["open_gap_rows"] else {}
        asset = str(row.get("asset") or "").upper()
        subject = asset or row.get("blocker_type") or "the next reconciliation item"
        return {
            "question": f"What explains {subject}?",
            "why": "Each gap needs source support, a documented uncertainty decision, or professional direction.",
            "action": "Review the next gap",
        }
    if number == 4:
        year = facts["open_tax_years"][0] if facts["open_tax_years"] else "the next year"
        return {
            "question": f"What tax evidence do you have for {year}?",
            "why": "Gainz keeps calculated totals, filed-return evidence, and payment evidence separate.",
            "action": "Review tax evidence",
        }
    if number == 5:
        return {
            "question": "What do your declared holdings look like today?",
            "why": "Review estimated value, supported recorded cost, unresolved basis, and readiness before exporting.",
            "action": "Review results",
        }
    return {
        "question": "What should Gainz generate for this review?",
        "why": audit_readiness.get("summary") or "Review readiness and packet contents before generating files.",
        "action": "Review export options",
    }


def build_guided_interview(transactions, viewed_stage=None):
    facts = _stage_facts(transactions)
    statuses, active_stage, max_accessible, audit_readiness = _stage_statuses(transactions, facts)
    requested_stage = viewed_stage or guided_stage_for_request() or active_stage
    try:
        requested_stage = int(requested_stage)
    except (TypeError, ValueError):
        requested_stage = active_stage
    viewed_stage_number = requested_stage if requested_stage <= max_accessible else active_stage

    stages = []
    for definition, status in zip(GUIDED_STAGE_DEFINITIONS, statuses):
        values = dict(definition["values"])
        url = url_for(definition["endpoint"], **values)
        number = definition["number"]
        stage = {
            **definition,
            **status,
            "url": url,
            "accessible": number <= max_accessible,
            "selected": number == viewed_stage_number,
            "active": number == active_stage,
            **_stage_prompt(number, facts, audit_readiness),
        }
        stages.append(stage)

    current_stage = stages[viewed_stage_number - 1]
    active = stages[active_stage - 1]
    return {
        "stages": stages,
        "current_stage": current_stage,
        "active_stage": active,
        "active_stage_number": active_stage,
        "max_accessible_stage": max_accessible,
        "facts": facts,
        "audit_readiness": audit_readiness,
        "saved_label": "Saved locally",
        "exit_url": url_for("export_blueprint.index"),
        "help_url": url_for("privacy_blueprint.index", guided=1, stage=viewed_stage_number),
    }
