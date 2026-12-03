from . import blueprint
from flask import render_template, request, jsonify, current_app
from flask_login import login_required, current_user
from utils import *
from flask_wtf import FlaskForm
from wtforms.fields import DateTimeLocalField
from utils import *
from wtforms import SubmitField
from time import strftime
from app.services.auto_link_service import AutoLinkService
from app.services.import_warning_service import import_warning_review_rows, unresolved_import_warning_rows


def _stats_table_rows(stats_table_data):
    return [
        [
            row['symbol'],
            row['total_purchased_quantity'],
            row['total_sold_quantity'],
            row['total_sold_unlinked_quantity'],
            row['total_purchased_unlinked_quantity'],
            row['total_purchased_usd'],
            row['total_sold_usd'],
            row.get('profit_loss_total', row.get('total_profit_loss')),
            row['holdings']
        ]
        for row in stats_table_data
    ]


def _stats_reconciliation_status(stats_table_data):
    assets_needing_links = [
        row['symbol']
        for row in stats_table_data
        if row.get('has_sells_without_links') or row.get('has_unlinked_sells')
    ]

    return {
        "is_reconciled": len(assets_needing_links) == 0,
        "assets_needing_links": assets_needing_links,
        "message": (
            "Some sales still do not have enough earlier acquisition basis. "
            "Gainz recalculates FIFO automatically after imports and edits; review the affected assets "
            "or add missing source records before relying on generated reports."
            if assets_needing_links else ""
        )
    }


def _stats_import_warnings(transactions):
    return getattr(transactions, "import_warnings", [])


def _date_range_for_year(transactions, year):
    if year == 'All Time':
        date_range = {
            'start_date': '',
            'end_date': ''
        }
    else:
        date_range = {
            'start_date': f"01/01/{year} 12:00 AM",
            'end_date': f"12/31/{year} 11:59 PM"
        }

    return get_transactions_date_range(transactions, date_range)


def _has_unlinked_sales(stats_row):
    return bool(
        stats_row
        and (stats_row.get('has_sells_without_links') or stats_row.get('has_unlinked_sells'))
    )


def _holdings_reconciliation_rows(raw_holdings_rows, stats_table_data, transactions=None):
    stats_by_asset = {row['symbol']: row for row in stats_table_data}
    table_rows = []

    for row in raw_holdings_rows:
        row = list(row)
        asset = row[0]

        if _has_unlinked_sales(stats_by_asset.get(asset)):
            basis_note = (
                transactions.get_basis_review_note(asset)
                if transactions and hasattr(transactions, "get_basis_review_note")
                else None
            )
            if basis_note and basis_note.get("status") == "needs_research":
                row[6] = "Needs user research"
                row[7] = (
                    "Missing acquisition basis is intentionally left unresolved for user research. "
                    "Generated exports remain draft/not filing-ready until this is resolved."
                )
                if basis_note.get("note"):
                    row[7] += " Note: " + basis_note["note"]
            else:
                row[6] = "Unlinked sales"
                row[7] = (
                    "Gainz already applied FIFO where supported. Earlier acquisition records are still "
                    "missing, so review this asset before relying on generated reports."
                )

        table_rows.append(row)

    return table_rows


def _stats_next_action(
    stats_table_data,
    assets_needing_holdings,
    assets_with_mismatches,
    import_warning_count,
    unlinked_sales,
):
    if not stats_table_data:
        return {
            "title": "Import source transactions",
            "detail": "Gainz needs transaction records before it can review holdings, basis, or results.",
            "label": "Open Import",
            "url": "/import_transactions/?guided=1",
        }

    if import_warning_count:
        return {
            "title": f"Review {import_warning_count} import warning{'s' if import_warning_count != 1 else ''}",
            "detail": "Resolve or intentionally defer source-row questions before relying on calculated results.",
            "label": "Review Import Warnings",
            "url": "/import_transactions/?guided=1#import_warning_workflow",
        }

    if assets_needing_holdings:
        return {
            "title": f"Declare holdings for {assets_needing_holdings} asset{'s' if assets_needing_holdings != 1 else ''}",
            "detail": "Current quantities let Gainz compare imported activity with what you actually own now.",
            "label": "Declare Holdings",
            "url": "/holdings_accounting/?guided=1&mode=declare",
        }

    if unlinked_sales:
        return {
            "title": f"Resolve missing basis for {unlinked_sales} asset{'s' if unlinked_sales != 1 else ''}",
            "detail": "These assets have sales that FIFO cannot fully support with earlier acquisition records.",
            "label": "Review Reconciliation Gaps",
            "url": "/holdings_accounting/?guided=1&mode=reconcile",
        }

    if assets_with_mismatches:
        return {
            "title": f"Explain {assets_with_mismatches} holdings difference{'s' if assets_with_mismatches != 1 else ''}",
            "detail": "Review transfers, disposals, losses, or missing files that could explain each difference.",
            "label": "Review Reconciliation Gaps",
            "url": "/holdings_accounting/?guided=1&mode=reconcile",
        }

    return {
        "title": "Review calculated results",
        "detail": "The portfolio review checks are complete. Inspect results before preparing an export packet.",
        "label": "Open Results",
        "url": "/results/?guided=1",
    }


def _stats_summary(stats_table_data, raw_holdings_rows, import_warnings, unresolved_warning_count=None):
    assets_needing_holdings = sum(1 for row in raw_holdings_rows if row[1] == "N/A")
    assets_with_mismatches = sum(1 for row in raw_holdings_rows if row[6] == "Needs Review")
    unlinked_sales = sum(1 for row in stats_table_data if _has_unlinked_sales(row))
    import_warning_count = (
        unresolved_warning_count
        if unresolved_warning_count is not None
        else len(import_warnings or [])
    )
    is_ready = (
        assets_needing_holdings == 0
        and assets_with_mismatches == 0
        and unlinked_sales == 0
        and import_warning_count == 0
    )
    verified_assets = sum(
        1 for row in raw_holdings_rows
        if len(row) > 6 and row[6] in ("Verified", "Matched")
    )
    next_action = _stats_next_action(
        stats_table_data,
        assets_needing_holdings,
        assets_with_mismatches,
        import_warning_count,
        unlinked_sales,
    )

    return {
        "reconciliation": "Ready" if is_ready else "Not ready",
        "reconciliation_class": "status-verified" if is_ready else "status-needs-review",
        "asset_count": len(stats_table_data),
        "verified_assets": verified_assets,
        "assets_needing_holdings": assets_needing_holdings,
        "assets_with_mismatches": assets_with_mismatches,
        "import_warnings": import_warning_count,
        "unlinked_sales": unlinked_sales,
        "next_action": next_action,
    }


def _selected_year(year_value):
    return AutoLinkService().selected_year(year_value)


def _stats_response_payload(transactions, year_value='All Time'):
    selected_year = _selected_year(year_value)
    if selected_year:
        date_range = _date_range_for_year(transactions, selected_year)
    else:
        date_range = get_transactions_date_range(transactions, {'start_date': '', 'end_date': ''})

    stats_table_data = get_stats_table_data_range(transactions, date_range)
    raw_holdings_reconciliation = get_multi_asset_holdings_reconciliation_table_data(transactions)
    import_warnings = _stats_import_warnings(transactions)
    import_warning_rows = import_warning_review_rows(import_warnings, transactions=transactions)
    unresolved_warning_count = len(unresolved_import_warning_rows(transactions))

    return {
        'stats_table_rows': _stats_table_rows(stats_table_data),
        'reconciliation_status': _stats_reconciliation_status(stats_table_data),
        'import_warnings': import_warnings,
        'import_warning_rows': import_warning_rows,
        'stats_summary': _stats_summary(
            stats_table_data,
            raw_holdings_reconciliation,
            import_warnings,
            unresolved_warning_count=unresolved_warning_count,
        ),
        'holdings_reconciliation_table_data': _holdings_reconciliation_rows(
            raw_holdings_reconciliation,
            stats_table_data,
            transactions=transactions,
        ),
    }


def _auto_fix_safe_issues(transactions, year_value='All Time'):
    selected_year = _selected_year(year_value)
    auto_link_result = AutoLinkService().auto_link_unlinked_sales(
        transactions,
        algo='fifo',
        year=selected_year,
        save_description="Added FIFO basis links from Stats review",
    )

    payload = _stats_response_payload(transactions, year_value)
    review_required = [
        row[0]
        for row in payload['holdings_reconciliation_table_data']
        if row[6] in ("Needs Review", "Needs declared holdings")
    ]

    message = auto_link_result['message']

    if review_required:
        message = f"{message} {len(review_required)} asset(s) still need declared holdings or reclassification review."

    payload.update({
        'message': message,
        'links_created': auto_link_result['links_created'],
        'fixed_assets': auto_link_result['fixed_assets'],
        'review_required_assets': review_required,
        'failures': [
            {
                'asset': failure.get('asset'),
                'unlinkable': failure.get('unlinkable'),
                'quantity': failure.get('quantity'),
                'timestamp': str(failure.get('timestamp')),
                'algo': failure.get('algo'),
            }
            for failure in auto_link_result['failures']
        ],
    })

    return payload


@blueprint.route('/',  methods=['GET', 'POST'])
@login_required
def index():

    transactions = current_app.config['transactions']

    # Get Years
    years = set()
    for trans in transactions:
        years.add(trans.time_stamp.year)

    years = sorted(years)
    years.insert(0, 'All Time')

    all_time_range = get_transactions_date_range(transactions, {'start_date': '', 'end_date': ''})
    ranged_stats_table_data = get_stats_table_data_range(transactions, all_time_range)
    raw_holdings_reconciliation = get_multi_asset_holdings_reconciliation_table_data(transactions)
    import_warnings = _stats_import_warnings(transactions)
    import_warning_rows = import_warning_review_rows(import_warnings, transactions=transactions)
    unresolved_warning_count = len(unresolved_import_warning_rows(transactions))

    return render_template(
        'stats_page.html',
        stats_table_data=ranged_stats_table_data,
        date_range=all_time_range,
        years=years,
        reconciliation_status=_stats_reconciliation_status(ranged_stats_table_data),
        import_warnings=import_warnings,
        import_warning_rows=import_warning_rows,
        stats_summary=_stats_summary(
            ranged_stats_table_data,
            raw_holdings_reconciliation,
            import_warnings,
            unresolved_warning_count=unresolved_warning_count,
        ),
        holdings_reconciliation_table_data=_holdings_reconciliation_rows(
            raw_holdings_reconciliation,
            ranged_stats_table_data,
            transactions=transactions,
        ),
    )


@blueprint.route('/selected_asset', methods=['POST'])
@login_required
def selected_asset():
    # Populate Links, Sells, Buys Tables based on selected asset from stats table

    # Debug logging
    current_app.logger.debug('Request JSON: %s', request.json)

    transactions = current_app.config['transactions']
    year = request.json.get('year')

    if year:
        date_range = _date_range_for_year(transactions, year)
    else:
        date_range = get_transactions_date_range(
            transactions,
            {
                'start_date': request.json.get('start_date', ''),
                'end_date': request.json.get('end_date', ''),
            },
        )

    # Debug logging
    current_app.logger.debug('Date Range: %s', date_range)

    # get stats table data
    stats_table_data = get_stats_table_data_range(transactions, date_range)

    # Debug logging
    current_app.logger.debug('Stats Table Data: %s', stats_table_data)

    # get stats for selected asset
    asset_stats = None
    for asset in stats_table_data:
        if asset['symbol'] == request.json['row_data'][0]:
            asset_stats = asset
            break
    asset = asset_stats['symbol']

    # Debug logging
    current_app.logger.debug('Asset Stats: %s', asset_stats)

    # Create detailed stats table data
    detailed_stats = [
        ["Total Gain", asset_stats['profit_loss_total']],
        ["Total Quantity Purchased", asset_stats['total_purchased_quantity']],
        ["Total Number of Buys", asset_stats["num_buys"]],
        ["Total Number of Sells", asset_stats["num_sells"]],
        ["Total Number of Links", asset_stats["num_links"]],
        ["Average Buy Price", asset_stats["average_buy_price"]],
        ["Average Sell Price", asset_stats["average_sell_price"]],
        ["Total Quantity Sold", asset_stats['total_sold_quantity']],
        ["Total Quantity Sold Unlinked", asset_stats['total_sold_unlinked_quantity']],
        ["Total Quantity Purchased Unlinked", asset_stats['total_purchased_unlinked_quantity']],
        ["Total Quantity Purchased in USD", asset_stats['total_purchased_usd']],
        ["Total Proceeds", asset_stats['total_sold_usd']],
        ["Short Proceeds", asset_stats['proceeds_short']],
        ["Short Cost Basis", asset_stats['cost_basis_short']],
        ["Short Gain", asset_stats['gain_short']],
        ["Long Proceeds", asset_stats['proceeds_long']],
        ["Long Cost Basis", asset_stats['cost_basis_long']],
        ["Long Gain", asset_stats['gain_long']],
        ["Total Quantity Sent", asset_stats['total_sent_quantity']],
        ["Total Quantity Received", asset_stats['total_received_quantity']],
    ]

    # Get Linked Table Data
    linked_table_data = get_linked_table_data(transactions, asset, date_range)

    # Get Sells Table Data
    sells_table_data = get_sales_report_table_data(transactions, asset, date_range)

    sells_unlinked_remaining = []
    if 'unlinked_remaining' in request.json and request.json['unlinked_remaining']:
        for sell in sells_table_data:
            if type(sell[4]) is str:
                continue

            if sell[4] > 0.000000009:
                sells_unlinked_remaining.append(sell)

        sells_table_data = sells_unlinked_remaining
    else:
        # handle the case where 'unlinked_remaining' is not present or False
        pass

    # Get Buys Table Data
    buys_table_data = get_buys_trans_table_data_range(transactions, asset, date_range)
    holdings_lot_table_data = get_current_holdings_lot_table_data(transactions, asset)
    holdings_reconciliation_data = get_holdings_reconciliation_summary(transactions, asset)
    chart_data = get_unrealized_chart_data(
        transactions,
        asset,
        request.json.get('current_usd_spot'),
    )

    # Get All Links Table Data
    all_links_table_data = get_all_links_table_data(transactions, asset)
    long_8949_table_data = get_form_8949_table_data(transactions, asset, date_range, term="long")
    short_8949_table_data = get_form_8949_table_data(transactions, asset, date_range, term="short")

    data_dict = {}

    data_dict['all_links'] = all_links_table_data
    data_dict['detailed_stats'] = detailed_stats
    data_dict['linked'] = linked_table_data
    data_dict['sells'] = sells_table_data
    data_dict['sells_table_data'] = sells_table_data
    data_dict['buys'] = buys_table_data
    data_dict['holdings_lot_table_data'] = holdings_lot_table_data
    data_dict['holdings_reconciliation_data'] = holdings_reconciliation_data
    raw_holdings_reconciliation = get_multi_asset_holdings_reconciliation_table_data(transactions)
    import_warnings = _stats_import_warnings(transactions)
    import_warning_rows = import_warning_review_rows(import_warnings, transactions=transactions)
    unresolved_warning_count = len(unresolved_import_warning_rows(transactions))
    data_dict['holdings_reconciliation_table_data'] = _holdings_reconciliation_rows(
        raw_holdings_reconciliation,
        stats_table_data,
        transactions=transactions,
    )
    data_dict['unrealized_chart_data'] = chart_data["points"]
    data_dict['chart_current_usd_spot'] = chart_data["current_usd_spot"]
    data_dict['l8949_table_data'] = long_8949_table_data
    data_dict['s8949_table_data'] = short_8949_table_data
    data_dict['reconciliation_status'] = {
        "is_reconciled": not (asset_stats.get('has_sells_without_links') or asset_stats.get('has_unlinked_sells')),
        "message": (
            f"{asset} sales still need earlier acquisition basis. Gainz already applied FIFO where supported; "
            "add missing records or document a supported review decision before relying on generated reports."
            if asset_stats.get('has_sells_without_links') or asset_stats.get('has_unlinked_sells')
            else ""
        )
    }
    data_dict['import_warnings'] = import_warnings
    data_dict['import_warning_rows'] = import_warning_rows
    data_dict['stats_summary'] = _stats_summary(
        stats_table_data,
        raw_holdings_reconciliation,
        import_warnings,
        unresolved_warning_count=unresolved_warning_count,
    )

    return jsonify(data_dict)


@blueprint.route('/date_range',  methods=['POST'])
@login_required
def date_range():

    # print(f" Date Range from stats page {request.json} ")

    transactions = current_app.config['transactions']

    year = request.json.get('year')

    if year:
        date_range = _date_range_for_year(transactions, year)
    else:
        date_range = get_transactions_date_range(
            transactions,
            {
                'start_date': request.json.get('start_date', ''),
                'end_date': request.json.get('end_date', ''),
            },
        )

    stats_table_data = get_stats_table_data_range(transactions, date_range)
    raw_holdings_reconciliation = get_multi_asset_holdings_reconciliation_table_data(transactions)
    import_warnings = _stats_import_warnings(transactions)
    import_warning_rows = import_warning_review_rows(import_warnings, transactions=transactions)
    unresolved_warning_count = len(unresolved_import_warning_rows(transactions))

    data = {}
    data['stats_table_rows'] = _stats_table_rows(stats_table_data)
    data['reconciliation_status'] = _stats_reconciliation_status(stats_table_data)
    data['import_warnings'] = import_warnings
    data['import_warning_rows'] = import_warning_rows
    data['stats_summary'] = _stats_summary(
        stats_table_data,
        raw_holdings_reconciliation,
        import_warnings,
        unresolved_warning_count=unresolved_warning_count,
    )
    data['holdings_reconciliation_table_data'] = _holdings_reconciliation_rows(
        raw_holdings_reconciliation,
        stats_table_data,
        transactions=transactions,
    )

    # convert dates back to string format
    date_range['start_date'] = datetime.datetime.strftime(date_range['start_date'], "%Y-%m-%d %H:%M")
    date_range['end_date'] = datetime.datetime.strftime(date_range['end_date'], "%Y-%m-%d %H:%M")

    data['date_range'] = date_range

    return jsonify(data)


@blueprint.route('/auto_fix_safe', methods=['POST'])
@login_required
def auto_fix_safe():
    transactions = current_app.config['transactions']
    year_value = request.json.get('year', 'All Time') if request.json else 'All Time'
    return jsonify(_auto_fix_safe_issues(transactions, year_value))



@blueprint.route('/linkable_data', methods=['POST'])
@login_required
def linkable_data():

    # print(request.json)
    transactions = current_app.config['transactions']

    # Get selected Trans Object
    row_data = request.json['row_data']
    trans1_name = row_data[0]
    for trans in transactions:
        # print(trans.name)
        if trans.name == trans1_name:
            # print(f"Trans1 Found {trans.name}")
            trans1_obj = trans
            break

    linked_table_data = get_linked_table_data(transactions, trans1_obj)
    linkable_table_data = get_linkable_table_data(transactions, trans1_obj)

    data_dict = {}
    data_dict['linked'] = linked_table_data
    data_dict['linkable'] = linkable_table_data


    return jsonify(data_dict)
