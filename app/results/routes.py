import datetime

from flask import current_app, redirect, render_template, request, session, url_for
from flask_login import login_required

from app.services.guided_interview_service import mark_guided_results_reviewed
from app.services.holdings_performance_service import (
    fetch_coinbase_usd_prices,
    get_holdings_performance_summary,
)
from utils import get_audit_readiness_summary, get_tax_filing_alignment_summary

from . import blueprint


SKIP_CURRENT_VALUES_SESSION_KEY = "gainz_skip_current_values"


def _truthy(value):
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _redirect(status, **values):
    question = values.pop("question", "review" if status in {"saved", "refreshed", "skipped"} else "price")
    return redirect(url_for(
        "results_blueprint.index",
        guided=1,
        question=question,
        price_status=status,
        **values,
    ))


def _positive_price(value):
    text = str(value or "").strip().replace("$", "").replace(",", "")
    try:
        price = float(text)
    except (TypeError, ValueError):
        return None
    return price if price > 0 else None


@blueprint.route("/", methods=["GET"])
@login_required
def index():
    transactions = current_app.config["transactions"]
    current_values_skipped = bool(session.get(SKIP_CURRENT_VALUES_SESSION_KEY))
    holdings_performance = get_holdings_performance_summary(
        transactions,
        suppress_current_values=current_values_skipped,
    )
    audit_readiness = get_audit_readiness_summary(transactions)
    tax_alignment = get_tax_filing_alignment_summary(transactions)
    taxable_activity_rows = [
        row for row in tax_alignment.get("rows", [])
        if int(row.get("sell_count") or 0) > 0 or int(row.get("calculated_rows") or 0) > 0
    ]
    gap_summary = {
        "missing_basis": audit_readiness["metrics"].get("missing_basis_rows", 0),
        "holdings": audit_readiness["metrics"].get("assets_with_mismatches", 0),
        "warnings": audit_readiness["metrics"].get("unresolved_import_warnings", 0),
        "tax_years": audit_readiness["metrics"].get("tax_evidence_years_needing_review", 0),
    }
    default_question = "review" if current_values_skipped else (
        "price"
        if holdings_performance["assets_needing_price"]
        or holdings_performance["imported_price_assets"]
        or holdings_performance["stale_saved_price_assets"]
        else "review"
    )
    public_price_rows = [
        row for row in holdings_performance["rows"]
        if row["price_kind"] == "public" and row["has_current_price"]
    ]
    return render_template(
        "results.html",
        holdings_performance=holdings_performance,
        audit_readiness=audit_readiness,
        tax_alignment=tax_alignment,
        taxable_activity_rows=taxable_activity_rows,
        gap_summary=gap_summary,
        question=request.args.get("question") or default_question,
        price_status=request.args.get("price_status"),
        updated=request.args.get("updated"),
        failed=request.args.get("failed"),
        public_price_rows=public_price_rows,
    )


@blueprint.route("/prices", methods=["POST"])
@login_required
def save_prices():
    transactions = current_app.config["transactions"]
    summary = get_holdings_performance_summary(transactions)
    updates = {}
    for row in summary["rows"]:
        raw_value = request.form.get(f"price_{row['asset']}")
        if str(raw_value or "").strip() == "":
            continue
        price = _positive_price(raw_value)
        if price is None:
            return _redirect("invalid", asset=row["asset"])
        updates[row["asset"]] = price

    if not updates:
        return _redirect("empty")

    recorded_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
    session.pop(SKIP_CURRENT_VALUES_SESSION_KEY, None)
    for asset, price in updates.items():
        transactions.set_market_price(asset, price, recorded_at, "User-entered current price")
    transactions.save(description=f"Updated current-price estimates for {len(updates)} asset(s)")
    return _redirect("saved", updated=len(updates))


@blueprint.route("/prices/refresh", methods=["POST"])
@login_required
def refresh_prices():
    if not _truthy(request.form.get("network_acknowledged")):
        return _redirect("network_acknowledgement_required")

    transactions = current_app.config["transactions"]
    session.pop(SKIP_CURRENT_VALUES_SESSION_KEY, None)
    summary = get_holdings_performance_summary(transactions)
    symbols = [row["asset"] for row in summary["rows"]]
    if not symbols:
        return _redirect("no_declared_holdings")

    prices, errors = fetch_coinbase_usd_prices(symbols)
    for asset, snapshot in prices.items():
        transactions.set_market_price(
            asset,
            snapshot["price_usd"],
            snapshot["as_of"],
            snapshot["source"],
        )
    if prices:
        transactions.save(description=f"Refreshed public current-price estimates for {len(prices)} asset(s)")
    return _redirect(
        "refreshed" if prices else "refresh_failed",
        updated=len(prices),
        failed=len(errors),
    )


@blueprint.route("/prices/skip", methods=["POST"])
@login_required
def skip_prices():
    session[SKIP_CURRENT_VALUES_SESSION_KEY] = True
    session.modified = True
    return _redirect("skipped")


@blueprint.route("/continue", methods=["POST"])
@login_required
def continue_to_export():
    transactions = current_app.config["transactions"]
    mark_guided_results_reviewed(transactions)
    return redirect(url_for("export_blueprint.index", guided=1))
