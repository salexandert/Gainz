import datetime
import re
from urllib.parse import quote

import requests

from utils import comparable_datetime, format_quantity, get_current_holdings_lots, get_review_balance_context


COINBASE_TICKER_URL = "https://api.exchange.coinbase.com/products/{product_id}/ticker"
SUPPORTED_ASSET_PATTERN = re.compile(r"^[A-Z0-9]{1,15}$")


def _money(value):
    return "${:,.2f}".format(float(value or 0))


def _signed_money(value):
    value = float(value or 0)
    if value < 0:
        return "-${:,.2f}".format(abs(value))
    return "${:,.2f}".format(value)


def _price(value):
    value = float(value or 0)
    if value >= 1:
        return "${:,.2f}".format(value)
    text = "{:.8f}".format(value).rstrip("0").rstrip(".")
    return f"${text or '0'}"


def _display_datetime(value):
    if not value:
        return "Unknown"
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d %H:%M:%S")

    text = str(value)
    try:
        parsed = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text

    if parsed.tzinfo is not None:
        return parsed.astimezone(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return parsed.strftime("%Y-%m-%d %H:%M:%S")


def _snapshot_is_stale(value):
    if not value:
        return True
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(value)):
        return datetime.date.fromisoformat(str(value)) != datetime.date.today()
    try:
        parsed = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed_date = datetime.date.fromisoformat(str(value)[:10])
        except ValueError:
            return True
        return parsed_date != datetime.datetime.now(datetime.timezone.utc).date()

    return parsed.date() != datetime.datetime.now(datetime.timezone.utc).date()


def _latest_imported_price(transactions, asset):
    latest = None
    for transaction in transactions:
        if transaction.symbol != asset or float(transaction.usd_spot or 0) <= 0:
            continue
        if latest is None or comparable_datetime(transaction.time_stamp) > comparable_datetime(latest.time_stamp):
            latest = transaction

    if latest is None:
        return None

    return {
        "price_usd": float(latest.usd_spot),
        "as_of": _display_datetime(latest.time_stamp),
        "source": f"Latest imported price from {latest.source}",
        "price_kind": "imported",
        "price_label": "Latest imported price (not live)",
        "needs_update": True,
    }


def _price_snapshot(transactions, asset):
    saved = (
        transactions.get_market_price(asset)
        if hasattr(transactions, "get_market_price")
        else {}
    )
    price_usd = saved.get("price_usd")
    if price_usd is not None and float(price_usd) > 0:
        source = str(saved.get("source") or "Saved price")
        as_of = str(saved.get("as_of") or "Unknown")
        stale = _snapshot_is_stale(as_of)
        return {
            "price_usd": float(price_usd),
            "as_of": _display_datetime(as_of),
            "source": source,
            "price_kind": "public" if "Coinbase Exchange" in source else "manual",
            "price_label": f"{source}{' (not from today)' if stale else ''}",
            "needs_update": stale,
        }

    return _latest_imported_price(transactions, asset) or {
        "price_usd": 0.0,
        "as_of": "Not available",
        "source": "No saved or imported USD price",
        "price_kind": "missing",
        "price_label": "Price needed",
        "needs_update": True,
    }


def get_holdings_performance_summary(transactions, suppress_current_values=False):
    balance_context = get_review_balance_context(transactions)
    suppress_current_values = suppress_current_values or bool(balance_context.get('balance_unverified'))
    rows = []
    totals = {
        "estimated_market_value": 0.0,
        "supported_basis": 0.0,
        "supported_current_value": 0.0,
        "supported_gain_loss": 0.0,
        "conservative_gain_estimate": 0.0,
    }
    assets_with_unknown_basis = 0
    assets_needing_price = 0
    imported_price_assets = 0
    stale_saved_price_assets = 0

    known_assets = set(transactions.assets)
    known_assets.update(
        str(getattr(asset_object, "symbol", "") or "").upper()
        for asset_object in getattr(transactions, "asset_objects", [])
        if getattr(asset_object, "symbol", "")
    )
    declared_assets = []
    declared_asset_records = []
    for asset in sorted(known_assets):
        holdings = transactions.get_holdings(asset) if hasattr(transactions, "get_holdings") else None
        if holdings is None:
            continue
        declared_asset_records.append((asset, float(holdings)))
        if float(holdings) <= 0:
            continue
        declared_assets.append((asset, float(holdings)))

    for asset, declared_quantity in declared_assets:
        from app.services.input_integrity_service import input_integrity_issues
        source_unreliable = bool(input_integrity_issues(transactions, asset=asset))
        price = _price_snapshot(transactions, asset)
        current_price = float(price["price_usd"] or 0)
        has_current_price = bool(
            not suppress_current_values
            and current_price > 0
            and price["price_kind"] in {"manual", "public"}
            and not price["needs_update"]
        )
        lots = get_current_holdings_lots(transactions, asset)
        supported_quantity = 0.0
        supported_basis = 0.0

        for lot in lots:
            lot_quantity = max(float(lot["estimated_held_quantity"] or 0), 0.0)
            lot_price = float(lot["usd_spot"] or 0)
            reliability = str(lot.get("input_reliability_status") or "").upper()
            if lot["type"] != "buy" or lot_price <= 0 or reliability == "BLOCKING":
                continue
            supported_quantity += lot_quantity
            supported_basis += float(lot["estimated_basis"] or 0)

        supported_quantity = min(supported_quantity, declared_quantity)
        unsupported_quantity = max(declared_quantity - supported_quantity, 0.0)
        estimated_market_value = declared_quantity * current_price if has_current_price else None
        reference_market_value = declared_quantity * current_price if current_price > 0 else None
        supported_current_value = supported_quantity * current_price if has_current_price else None
        supported_gain_loss = (
            supported_current_value - supported_basis
            if supported_current_value is not None
            else None
        )
        conservative_gain_estimate = (
            estimated_market_value - supported_basis
            if estimated_market_value is not None
            else None
        )
        if source_unreliable:
            supported_gain_loss = None
            conservative_gain_estimate = None
        coverage_percent = (
            min((supported_quantity / declared_quantity) * 100, 100.0)
            if declared_quantity > 0
            else 100.0
        )

        if unsupported_quantity > 0.000000001:
            assets_with_unknown_basis += 1
        if not has_current_price:
            assets_needing_price += 1
        if price["price_kind"] == "imported":
            imported_price_assets += 1
        elif price["needs_update"] and price["price_kind"] in {"manual", "public"}:
            stale_saved_price_assets += 1

        if estimated_market_value is not None:
            totals["estimated_market_value"] += estimated_market_value
            totals["supported_current_value"] += supported_current_value or 0
            totals["supported_gain_loss"] += supported_gain_loss or 0
            totals["conservative_gain_estimate"] += conservative_gain_estimate or 0
        totals["supported_basis"] += supported_basis

        if suppress_current_values:
            summary = (
                f"Gainz has {format_quantity(declared_quantity)} {asset} declared. "
                "Current-value estimation is skipped."
            )
        elif estimated_market_value is None and reference_market_value is not None:
            summary = (
                f"Estimate using {price['price_label'].lower()} from {price['as_of']}: "
                f"{format_quantity(declared_quantity)} {asset} would be about {_money(reference_market_value)}. "
                "Gainz is not treating this as today's value."
            )
        elif estimated_market_value is None:
            summary = (
                f"Gainz has {format_quantity(declared_quantity)} {asset} declared, but needs a USD price "
                "before it can estimate current value."
            )
        else:
            summary = (
                f"Your declared {format_quantity(declared_quantity)} {asset} is worth about "
                f"{_money(estimated_market_value)} at {_price(current_price)} per {asset}. "
                f"Gainz can support {_money(supported_basis)} of recorded cost for "
                f"{format_quantity(supported_quantity)} {asset}."
            )
            if unsupported_quantity > 0.000000001:
                summary += (
                    f" Basis for {format_quantity(unsupported_quantity)} {asset} is not supported by "
                    "the imported remaining lots."
                )

        if source_unreliable:
            summary = (f'Gainz has {format_quantity(declared_quantity)} {asset} declared. '
                       'Market value uses the selected price; acquisition cost and performance are withheld until source issues are corrected.')
        rows.append({
            "asset": asset,
            "declared_quantity": declared_quantity,
            "declared_quantity_display": format_quantity(declared_quantity),
            "current_price": current_price,
            "current_price_display": _price(current_price) if current_price > 0 else "Price needed",
            "price_as_of": price["as_of"],
            "price_source": price["source"],
            "price_kind": price["price_kind"],
            "price_label": price["price_label"],
            "price_needs_update": price["needs_update"],
            "has_current_price": has_current_price,
            "estimated_market_value": estimated_market_value,
            "estimated_market_value_display": _money(estimated_market_value) if estimated_market_value is not None else "Not available",
            "reference_market_value": reference_market_value,
            "reference_market_value_display": _money(reference_market_value) if reference_market_value is not None else "Not available",
            "supported_quantity": supported_quantity,
            "supported_quantity_display": format_quantity(supported_quantity),
            "supported_basis": None if source_unreliable else supported_basis,
            "supported_basis_display": 'Withheld: source repair needed' if source_unreliable else _money(supported_basis),
            'source_unreliable': source_unreliable,
            "unsupported_quantity": unsupported_quantity,
            "unsupported_quantity_display": format_quantity(unsupported_quantity),
            "basis_coverage_percent": coverage_percent,
            "basis_coverage_display": "{:.1f}%".format(coverage_percent),
            "supported_gain_loss": supported_gain_loss,
            "supported_gain_loss_display": _signed_money(supported_gain_loss) if supported_gain_loss is not None else "Not available",
            "conservative_gain_estimate": conservative_gain_estimate,
            "conservative_gain_estimate_display": _signed_money(conservative_gain_estimate) if conservative_gain_estimate is not None else "Not available",
            "summary": summary,
            "balance_cutoff": balance_context.get('balance_cutoff'),
        })

    priced_asset_count = len(rows) - assets_needing_price
    unreliable_basis = any(row.get('source_unreliable') for row in rows)
    return {
        "has_holdings_declaration": bool(declared_asset_records),
        "has_declared_holdings": bool(rows),
        "current_values_skipped": bool(suppress_current_values),
        "balance_cutoff": balance_context.get('balance_cutoff'),
        "balance_scope_note": ('Declared quantities refer to ' + balance_context['balance_cutoff'] + '; this is a value scenario for that dated balance, not confirmation it is still owned today.') if balance_context.get('balance_cutoff') and balance_context['balance_cutoff'] != datetime.date.today().isoformat() else '',
        "rows": rows,
        "declared_asset_count": len(rows),
        "priced_asset_count": priced_asset_count,
        "assets_needing_price": assets_needing_price,
        "assets_with_unknown_basis": assets_with_unknown_basis,
        "imported_price_assets": imported_price_assets,
        "stale_saved_price_assets": stale_saved_price_assets,
        "estimated_market_value": totals["estimated_market_value"],
        "estimated_market_value_display": _money(totals["estimated_market_value"]) if priced_asset_count else "Price needed",
        "supported_basis": None if unreliable_basis else totals["supported_basis"],
        "supported_basis_display": 'Withheld: source repair needed' if unreliable_basis else _money(totals["supported_basis"]),
        "supported_current_value": totals["supported_current_value"],
        "supported_gain_loss": None if unreliable_basis else totals["supported_gain_loss"],
        "supported_gain_loss_display": 'Withheld: source repair needed' if unreliable_basis else _signed_money(totals["supported_gain_loss"]) if priced_asset_count else "Price needed",
        "conservative_gain_estimate": None if unreliable_basis else totals["conservative_gain_estimate"],
        "conservative_gain_estimate_display": 'Withheld: source repair needed' if unreliable_basis else _signed_money(totals["conservative_gain_estimate"]) if priced_asset_count else "Price needed",
    }


def fetch_coinbase_usd_prices(symbols, timeout=8, request_get=None):
    request_get = request_get or requests.get
    prices = {}
    errors = {}

    for raw_symbol in sorted(set(symbols)):
        symbol = str(raw_symbol or "").strip().upper()
        if not SUPPORTED_ASSET_PATTERN.fullmatch(symbol):
            errors[symbol or "Unknown"] = "Unsupported asset symbol."
            continue

        product_id = f"{symbol}-USD"
        url = COINBASE_TICKER_URL.format(product_id=quote(product_id, safe="-"))
        try:
            response = request_get(
                url,
                headers={"Accept": "application/json", "User-Agent": "Gainz current-price estimate"},
                timeout=timeout,
            )
            response.raise_for_status()
            payload = response.json()
            price = float(payload.get("price") or 0)
            if price <= 0:
                raise ValueError("Ticker response did not include a positive price.")
            prices[symbol] = {
                "price_usd": price,
                "as_of": str(payload.get("time") or datetime.datetime.now(datetime.timezone.utc).isoformat()),
                "source": "Coinbase Exchange public ticker",
            }
        except (requests.RequestException, TypeError, ValueError) as exc:
            errors[symbol] = str(exc) or "Price lookup failed."

    return prices, errors
