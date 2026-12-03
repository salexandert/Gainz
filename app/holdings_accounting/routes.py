
from . import blueprint
from flask import Flask, render_template, session, redirect, url_for, session, request, current_app
from flask_wtf import FlaskForm
from flask_login import login_required, current_user
from wtforms import (SelectField,StringField,
                     SubmitField, DecimalField, DateField)

from wtforms.fields import DateField
from transaction import Buy, Sell
import json
from werkzeug.utils import secure_filename
from flask import jsonify
from conversion import Conversion
import math

from wtforms.fields import DateTimeLocalField
from utils import *
from app.services.packet_plan_service import (
    CONSERVATIVE_MAX_GAIN_DISCLOSURE,
    CPA_PROCEEDS_METHODS,
    reconciliation_work_order_rows,
    work_order_item_id,
)


CPA_DISPOSITION_TYPES = {
    "cash_sale": "sale for cash",
    "crypto_exchange": "exchange for another digital asset",
    "goods_or_services": "payment for goods or services",
    "fee": "digital asset used to pay a fee",
    "other_disposition": "other documented disposition",
    "conservative_unknown_disposition": "unresolved event treated as a taxable disposition for conservative review",
}


def _holdings_stats_rows(stats_table_data):
    return [
        [
            row['symbol'],
            row['total_purchased_quantity'],
            row['total_sold_quantity'],
            row['total_sold_unlinked_quantity'],
            row['total_purchased_unlinked_quantity'],
            row['total_purchased_usd'],
            row['total_sold_usd'],
            row.get('total_profit_loss', row.get('profit_loss_total')),
            row['holdings'],
        ]
        for row in stats_table_data
    ]


def _holdings_summary(transactions):
    rows = get_multi_asset_holdings_reconciliation_table_data(transactions)
    return {
        "asset_count": len(rows),
        "assets_needing_holdings": sum(1 for row in rows if row[1] == "N/A"),
        "assets_matched": sum(1 for row in rows if row[6] == "Verified"),
        "assets_with_mismatch": sum(1 for row in rows if row[6] == "Needs Review"),
    }


def _all_crypto_assets(transactions):
    assets = set(getattr(transactions, "assets", set()) or set())
    assets.update(
        str(getattr(transaction, "symbol", "") or "").upper()
        for transaction in getattr(transactions, "transactions", []) or []
        if getattr(transaction, "symbol", None)
    )
    assets.update(
        asset.symbol
        for asset in getattr(transactions, "asset_objects", []) or []
        if getattr(asset, "symbol", None)
    )
    return sorted(asset for asset in assets if asset not in FIAT_ASSET_SYMBOLS)


def _request_asset(payload):
    asset_data = payload.get("asset")
    if isinstance(asset_data, list) and asset_data:
        return str(asset_data[0]).upper()

    if isinstance(asset_data, str):
        return asset_data.upper()

    return ""


def _auto_link_failures_for_json(failures):
    rows = []
    for failure in failures or []:
        timestamp = failure.get("timestamp")
        if hasattr(timestamp, "strftime"):
            timestamp = timestamp.strftime("%Y-%m-%d %H:%M:%S")

        rows.append({
            "asset": failure.get("asset", ""),
            "unlinked_quantity": format_quantity(failure.get("unlinkable", 0)),
            "sell_quantity": format_quantity(failure.get("quantity", 0)),
            "timestamp": str(timestamp or ""),
            "method": failure.get("algo", ""),
        })

    return rows


def _holdings_update_payload(transactions, asset, message, links_created=0, failures=None):
    stats_table_data = get_stats_table_data(transactions)
    return {
        "message": message,
        "links_created": links_created,
        "auto_link_failures": _auto_link_failures_for_json(failures),
        "stats_table_rows": _holdings_stats_rows(stats_table_data),
        "holdings_summary": _holdings_summary(transactions),
        "difference_breakdown": get_holdings_difference_breakdown(transactions, asset),
    }


def _holdings_bulk_payload(transactions, declared_holdings, zeroed_assets):
    stats_table_data = get_stats_table_data(transactions)
    holdings_text = ", ".join(
        f"{row['asset']} {format_quantity(row['quantity'])}" for row in declared_holdings
    )
    primary = declared_holdings[0]
    return {
        "message": (
            f"Saved current holdings: {holdings_text}; "
            f"all other tracked assets 0."
        ),
        "primary_asset": primary["asset"],
        "primary_quantity": format_quantity(primary["quantity"]),
        "declared_holdings": [
            {
                "asset": row["asset"],
                "quantity": format_quantity(row["quantity"]),
            }
            for row in declared_holdings
        ],
        "zeroed_assets": zeroed_assets,
        "stats_table_rows": _holdings_stats_rows(stats_table_data),
        "holdings_summary": _holdings_summary(transactions),
    }


def _bulk_holdings_from_payload(payload):
    rows = payload.get("holdings")
    if not isinstance(rows, list):
        rows = [
            {
                "asset": payload.get("primary_asset") or "BTC",
                "quantity": payload.get("primary_quantity") or 0,
            }
        ]

    holdings = []
    seen_assets = set()
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            return None, f"Holdings row {index} is not valid."

        asset = str(row.get("asset") or "").strip().upper()
        quantity_value = row.get("quantity")

        if not asset and (quantity_value is None or str(quantity_value).strip() == ""):
            continue

        if not asset:
            return None, f"Enter an asset symbol for holdings row {index}."

        try:
            quantity = float(quantity_value)
        except (TypeError, ValueError):
            return None, f"Enter a valid current holdings quantity for {asset}."

        if quantity < 0:
            return None, f"Current holdings for {asset} cannot be negative."

        if asset in seen_assets:
            return None, f"{asset} appears more than once. Combine duplicate rows before saving."

        seen_assets.add(asset)
        holdings.append({"asset": asset, "quantity": quantity})

    if not holdings:
        return None, "Enter at least one current holding before saving."

    return holdings, None


@blueprint.route('/', methods=['GET'])
@login_required
def holdings_accounting():
    transactions = current_app.config['transactions']
    guided_mode = str(request.args.get("guided") or "").lower() in ("1", "true", "yes")
    holdings_mode = str(request.args.get("mode") or "").lower()
    if holdings_mode not in ("declare", "reconcile"):
        holdings_mode = "declare" if guided_mode else "full"

    if guided_mode and holdings_mode == "reconcile":
        return redirect(url_for("export_blueprint.review_queue", guided=1))

    stats_table_data = get_stats_table_data(transactions)
    tracked_assets = _all_crypto_assets(transactions)
    existing_holdings = [
        {
            "asset": asset,
            "quantity": transactions.get_holdings(asset),
        }
        for asset in tracked_assets
        if transactions.get_holdings(asset) is not None
    ]
    saved_declared_holdings = [
        row for row in existing_holdings if float(row["quantity"] or 0) > 0
    ]
    declared_holdings = [
        {
            "asset": row["asset"],
            "quantity": format_quantity(row["quantity"]),
        }
        for row in saved_declared_holdings
    ]
    if not declared_holdings:
        declared_holdings = [
            {
                "asset": existing_holdings[0]["asset"],
                "quantity": format_quantity(existing_holdings[0]["quantity"]),
            }
            if existing_holdings
            else {
                "asset": tracked_assets[0] if len(tracked_assets) == 1 else "",
                "quantity": "",
            }
        ]

    return render_template(
        'holdings_accounting.html',
        stats_table_data=stats_table_data,
        holdings_summary=_holdings_summary(transactions),
        guided_mode=guided_mode,
        holdings_mode=holdings_mode,
        default_holdings_asset=tracked_assets[0] if len(tracked_assets) == 1 else "",
        declared_holdings=declared_holdings,
        saved_declared_holdings=saved_declared_holdings,
        existing_holdings=existing_holdings,
        review_scope=next((row for row in reversed(getattr(transactions, 'tax_evidence_records', []) or [])
                           if row.get('evidence_type') == 'review_scope'), None),
        balance_context=get_review_balance_context(transactions),
    )



@blueprint.route('/auto_suggestions',  methods=['POST'])
@login_required
def auto_suggestions():

    transactions = current_app.config['transactions']

    table_data = request.json["table_data"]
    asset = request.json['asset'][0]

    sends = [trans for trans in transactions if trans.symbol == asset and trans.trans_type == "send"]
    receives = [trans for trans in transactions if trans.symbol == asset and trans.trans_type == "receive"]
    sends.sort(key=lambda x: x.time_stamp)
    receives.sort(key=lambda x: x.time_stamp)

    # print(f"len of sends, in auto actions {len(sends)}")
    # print(f"len of receives, in auto actions {len(receives)}")

    data = []

    for row_data in table_data.values():
        if type(row_data) != list:
            continue

        if type(row_data[0]) != str:
            continue

        # Get selected Trans Object
        id = row_data[0]
        description = row_data[1]
        difference = row_data[2]

        send_index = int(id.split(':')[0])
        receive_index = int(id.split(':')[1])

        send = sends[send_index]
        receive = receives[receive_index]

        print(send.usd_spot)
        print(receive.usd_spot)

        send_usd_spot = send.usd_spot
        receive_usd_spot = receive.usd_spot


        data.append({
            'send_usd_spot': send_usd_spot,
            'receive_usd_spot': receive_usd_spot,
            'quantity': difference
        })


    return jsonify(data)


@blueprint.route('/holdings_info', methods=['POST'])
@login_required
def holdings_info():
    asset_symbol = request.json['asset'][0]
    holdings = float(request.json['quantity'])

    transactions = current_app.config['transactions']
    transactions.set_holdings(asset_symbol, holdings)

    transactions.save(description=f"Added holdings for {asset_symbol}")

    stats_table_data = get_stats_table_data(transactions)

    return jsonify({
        "message": f"Declared holdings for {asset_symbol} saved.",
        "stats_table_rows": _holdings_stats_rows(stats_table_data),
        "holdings_summary": _holdings_summary(transactions),
    })


@blueprint.route('/bulk_holdings', methods=['POST'])
@login_required
def bulk_holdings():
    payload = request.get_json(silent=True) or {}
    declared_holdings, error = _bulk_holdings_from_payload(payload)
    if error:
        return jsonify({"message": error}), 400

    transactions = current_app.config['transactions']
    assets = _all_crypto_assets(transactions)
    declared_by_asset = {row["asset"]: row["quantity"] for row in declared_holdings}
    for asset in declared_by_asset:
        if asset not in assets:
            assets.append(asset)
        assets.sort()

    zeroed_assets = []
    for asset in assets:
        if asset in declared_by_asset:
            transactions.set_holdings(asset, declared_by_asset[asset])
        else:
            transactions.set_holdings(asset, 0)
            zeroed_assets.append(asset)

    declared_names = ", ".join(row["asset"] for row in declared_holdings)
    transactions.save(description=f"Bulk holdings update: {declared_names} plus zero balances")

    return jsonify(
        _holdings_bulk_payload(
            transactions,
            declared_holdings,
            zeroed_assets,
        )
    )


@blueprint.route('/review_scope', methods=['POST'])
@login_required
def review_scope():
    from datetime import date
    transactions = current_app.config['transactions']
    try:
        year = int(request.form.get('target_year'))
        if not 2009 <= year <= date.today().year:
            raise ValueError
        cutoff_text = request.form.get('balance_cutoff', '').strip()
        unknown = request.form.get('unknown_balance') == '1'
        cutoff = date.fromisoformat(cutoff_text).isoformat() if cutoff_text else None
        if not cutoff and not unknown:
            raise ValueError
    except (ValueError, TypeError):
        return redirect(url_for('holdings_accounting_blueprint.holdings_accounting', guided=1, scope_error=1))
    transactions.set_tax_evidence_record(
        year=year, evidence_type='review_scope', evidence_label='Review year and balance cutoff',
        notes=json.dumps({'target_year': year, 'balance_cutoff': cutoff, 'balance_unverified': unknown}),
    )
    if unknown:
        for asset in _all_crypto_assets(transactions):
            previous = transactions.get_basis_review_note(asset) or {}
            retrieval_note = 'Dated balance evidence needed; no new holdings or zero balance has been declared.'
            note = str(previous.get('note') or '')
            if retrieval_note not in note:
                note = (note + ' ' + retrieval_note).strip()
            transactions.set_basis_review_note(asset, status=previous.get('status') or 'needs_research', note=note)
        session['gainz_research_mode'] = True
    transactions.save(description='Recorded review year, balance cutoff, and unresolved balance retrieval task')
    return redirect(url_for('tax_filing_review_blueprint.index', guided=1) if unknown else url_for(
        'holdings_accounting_blueprint.holdings_accounting', guided=1, mode='declare'))


@blueprint.route('/difference_breakdown', methods=['POST'])
@login_required
def difference_breakdown():
    asset_data = request.json.get('asset') if request.json else None
    asset_symbol = asset_data[0] if isinstance(asset_data, list) else asset_data

    transactions = current_app.config['transactions']

    return jsonify(get_holdings_difference_breakdown(transactions, asset_symbol))



@blueprint.route('/sends_to_sells', methods=['POST'])
@login_required
def sends_to_sells():
    transactions = current_app.config['transactions']
    payload = request.get_json(silent=True) or {}
    asset = _request_asset(payload)
    send_uid = str(payload.get("send_uid") or "").strip()
    event_classification = str(payload.get("event_classification") or "").strip()
    evidence_reference = str(payload.get("evidence_reference") or "").strip()
    conservative_max_gain = str(payload.get("conservative_max_gain") or "").strip().lower() in {
        "1", "true", "yes", "on",
    }
    proceeds_method = str(payload.get("proceeds_method") or "").strip()
    reviewer_name = str(payload.get("reviewer_name") or "").strip()
    professional_attestation = str(payload.get("professional_attestation") or "").strip().lower() in {
        "1", "true", "yes", "on",
    }

    if not asset:
        return jsonify({"message": "Select an asset before recording a disposition."}), 400

    if not send_uid:
        return jsonify({"message": "Select the exact send row supported by the source records."}), 400

    if event_classification not in CPA_DISPOSITION_TYPES:
        return jsonify({"message": "Choose the documented sale, exchange, payment, fee, or other disposition type."}), 400

    if event_classification == "conservative_unknown_disposition" and not conservative_max_gain:
        return jsonify({
            "message": "The unresolved-event classification requires the CPA conservative fallback acknowledgement."
        }), 400

    proceeds_text = str(payload.get("proceeds_value") or "").strip()
    if not proceeds_text:
        return jsonify({"message": "Enter the supported proceeds or amount realized in U.S. dollars."}), 400

    try:
        proceeds_value = float(proceeds_text)
    except (TypeError, ValueError):
        proceeds_value = float("nan")

    if not math.isfinite(proceeds_value) or proceeds_value < 0:
        return jsonify({
            "message": (
                "Enter supported proceeds or amount realized of $0 or more. "
                "Disposition-date market value belongs here, not in acquisition basis."
            )
        }), 400

    if not evidence_reference:
        return jsonify({"message": "Cite the source row, valuation source, or CPA workpaper."}), 400


    if conservative_max_gain:
        if proceeds_method not in CPA_PROCEEDS_METHODS or proceeds_method in {"", "unknown", "not_applicable"}:
            return jsonify({"message": "Choose how the reviewing professional determined proceeds or amount realized."}), 400
        if not reviewer_name:
            return jsonify({"message": "Enter the CPA, EA, or reviewing tax professional's name."}), 400
        if not professional_attestation:
            return jsonify({
                "message": "Confirm the professional conservative-treatment statement before applying the fallback."
            }), 400

    selected_send = next(
        (
            trans
            for trans in transactions
            if trans.uid == send_uid and trans.trans_type == "send"
        ),
        None,
    )
    if selected_send is None:
        return jsonify({"message": "The selected send could not be found. Refresh and select it again."}), 400
    if selected_send.symbol != asset:
        return jsonify({"message": "The selected send does not match the selected asset."}), 400

    links_before = len(transactions.links)
    try:
        sell = transactions.convert_send_to_sell(
            send_uid=send_uid,
            proceeds_value=proceeds_value,
            event_classification=CPA_DISPOSITION_TYPES[event_classification],
            evidence_reference=evidence_reference,
        )
    except ValueError as exc:
        return jsonify({"message": str(exc)}), 400

    failures = []

    if payload.get("auto_link", True):
        failures = transactions.auto_link(asset=asset, algo="fifo")
    fifo_links_created = max(len(transactions.links) - links_before, 0)

    conservative_quantity = float(sell.unlinked_quantity)
    conservative_applied = False
    if conservative_max_gain and conservative_quantity > 0.000000009:
        readiness = get_audit_readiness_summary(transactions)
        work_order_item = next(
            (
                row
                for row in reconciliation_work_order_rows(readiness, transactions)
                if row.get("blocker_type") == "Missing acquisition basis"
                and row.get("target_transaction_uid") == sell.uid
            ),
            None,
        )
        if work_order_item is None:
            sale_date = sell.time_stamp.strftime("%Y-%m-%d %H:%M:%S")
            suspected_issue = (
                f"{asset} disposition on {sale_date} needs {format_quantity(conservative_quantity)} {asset} "
                "of acquisition basis."
            )
            work_order_item = {
                "item_id": work_order_item_id(
                    "Missing acquisition basis",
                    asset=asset,
                    year=sell.time_stamp.year,
                    date=sale_date,
                    source_file=str(sell.source or ""),
                    suspected_issue=suspected_issue,
                ),
                "blocker_type": "Missing acquisition basis",
                "asset": asset,
                "year": str(sell.time_stamp.year),
                "date": sale_date,
                "quantity": format_quantity(conservative_quantity),
                "transaction_quantity": format_quantity(sell.quantity),
                "source_file": str(sell.source or ""),
                "suspected_issue": suspected_issue,
            }

        try:
            adjustment_buy, _link = transactions.apply_cpa_basis_resolution(
                target_sell_uid=sell.uid,
                quantity=conservative_quantity,
                acquisition_date="",
                basis_value=0,
                proceeds_value=sell.usd_spot * conservative_quantity,
                basis_method="Conservative $0 basis under professional direction recorded by user",
                evidence_reference=evidence_reference,
                work_order_item_id=work_order_item["item_id"],
                acquisition_date_method="cpa_conservative_short_term",
            )
        except (TypeError, ValueError) as exc:
            current_app.logger.exception("Conservative send resolution could not be applied")
            return jsonify({"message": str(exc)}), 400

        transactions.set_work_order_review(
            work_order_item["item_id"],
            decision="conservative_max_gain",
            note=(
                "Exact send was treated as a taxable disposition under professional direction recorded by the user. "
                "Documented basis lots were linked first; only the remaining unresolved quantity received $0 basis."
            ),
            reviewer_name=reviewer_name,
            reviewer_role="cpa_ea_tax_professional",
            event_classification=event_classification,
            proceeds_method=proceeds_method,
            proceeds_value=f"{sell.usd_spot * conservative_quantity:.2f}",
            basis_method="unknown_zero_for_review",
            basis_value="0.00",
            evidence_reference=evidence_reference,
            resolution_status="cpa_reviewed_position",
            professional_attestation="Yes",
            blocker_type=work_order_item.get("blocker_type"),
            asset=work_order_item.get("asset"),
            year=work_order_item.get("year"),
            date=work_order_item.get("date"),
            quantity=work_order_item.get("quantity"),
            transaction_quantity=work_order_item.get("transaction_quantity"),
            source_file=work_order_item.get("source_file"),
            suspected_issue=work_order_item.get("suspected_issue"),
            target_transaction_uid=sell.uid,
            acquisition_date_method="cpa_conservative_short_term",
            acquisition_date="",
            assumption_disclosure=CONSERVATIVE_MAX_GAIN_DISCLOSURE,
            calculation_applied="Yes",
            adjustment_transaction_uid=adjustment_buy.uid,
        )
        failures = transactions.auto_link(asset=asset, algo="fifo")
        conservative_applied = True

    links_created = max(len(transactions.links) - links_before, 0)
    save_description = f"Recorded documented {asset} send as disposition and ran FIFO"
    if conservative_applied:
        save_description = f"Applied CPA conservative disposition and missing-basis resolution for {asset}"
    transactions.save(description=save_description)

    result_str = (
        f"Recorded the selected {format_quantity(sell.quantity)} {asset} send as a documented "
        f"{CPA_DISPOSITION_TYPES[event_classification]} with ${proceeds_value:,.2f} of proceeds."
    )

    if fifo_links_created:
        result_str = f"{result_str} FIFO linked {fifo_links_created} documented basis lot(s)."

    if conservative_applied:
        result_str = (
            f"{result_str} For the remaining {format_quantity(conservative_quantity)} {asset}, Gainz applied the "
            "recorded $0-basis short-term assumption. The acquisition date remains unknown, the report row "
            "leaves it blank, and the packet records that this may overstate tax."
        )
    elif conservative_max_gain:
        result_str = (
            f"{result_str} Existing acquisition records fully supported the basis, so Gainz did not replace "
            "documented basis with the conservative $0-basis fallback."
        )

    if failures:
        result_str = (
            f"{result_str} {len(failures)} sale record(s) still need acquisition-basis review."
        )

    return jsonify(
        _holdings_update_payload(
            transactions,
            asset,
            result_str,
            links_created=links_created,
            failures=failures,
        )
    )


@blueprint.route('/leave_basis_unresolved', methods=['POST'])
@login_required
def leave_basis_unresolved():
    transactions = current_app.config['transactions']
    payload = request.get_json(silent=True) or {}
    asset = _request_asset(payload)
    note = str(payload.get("note") or "").strip()
    gap_type = str(payload.get("gap_type") or "").strip().lower()
    decision = str(payload.get("decision") or "needs_research").strip().lower()
    allowed_decisions = {
        "import_missing_records": "import missing acquisition records",
        "fork_airdrop_basis": "fork/airdrop acquisition",
        "already_in_filed_totals": "already included in filed tax totals",
        "zero_basis_cpa_review": "unknown basis treated as $0 for CPA review",
        "sent_to_cpa": "sent to CPA",
        "needs_research": "needs user research",
    }
    if decision not in allowed_decisions:
        decision = "needs_research"
    if not note:
        note_defaults = {
            "import_missing_records": "User will import or add missing acquisition records.",
            "fork_airdrop_basis": "User indicates this asset may have come from a fork or airdrop; basis treatment needs source support or CPA review.",
            "already_in_filed_totals": "User indicates this gap may already be reflected in filed tax totals; compare against filed Form 8949/Schedule D or CPA workpapers.",
            "zero_basis_cpa_review": "Unknown basis is documented for conservative CPA review; draft reports should not claim unproven basis.",
            "sent_to_cpa": "User will ask a CPA to review this missing basis gap.",
            "needs_research": "User will investigate source records later.",
        }
        note = note_defaults.get(decision, note_defaults["needs_research"])

    if not asset:
        return jsonify({"message": "Select an asset before marking review status."}), 400

    transactions.set_basis_review_note(asset, status=decision, note=note)
    review_label = "holdings gap" if gap_type == "mismatch" else "basis review"
    transactions.save(description=f"Marked {asset} {review_label} as {allowed_decisions[decision]}")

    return jsonify(
        _holdings_update_payload(
            transactions,
            asset,
            f"{asset} {review_label} recorded as {allowed_decisions[decision]}. This remains a draft/CPA review item until resolved.",
        )
    )



@blueprint.route('/buys_to_lost', methods=['POST'])
@login_required
def buys_to_lost():

    transactions = current_app.config['transactions']

    # print(request.json)

    asset = request.json['asset'][0]
    amount = float(request.json['quantity'])

    transactions.convert_buys_to_lost(asset=asset, amount=amount)

    transactions.save(description="Marked documented buy lots for loss review")

    return jsonify("Marked documented buy lots for loss review. Review tax treatment before relying on generated reports.")


@blueprint.route('/receive_to_buy', methods=['POST'])
@login_required
def receive_to_buy():

    transactions = current_app.config['transactions']

    asset = request.json['asset'][0]
    amount_to_convert = float(request.json['quantity'])

    for a in transactions.asset_objects:
        if a.symbol != asset:
            continue

        transactions.convert_receives_to_buys(asset=asset, amount_to_convert=amount_to_convert)

        transactions.save(description="Reclassified documented receives as buys")

        # current_app.config['transactions'] = transactions.load()

    return jsonify("Reclassified documented receives as buys for review.")
