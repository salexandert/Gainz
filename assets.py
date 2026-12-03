
import math


def _optional_float(value):
    if value is None or value == "":
        return None

    try:
        number = float(value)
    except (TypeError, ValueError):
        return None

    return None if math.isnan(number) else number


def _optional_text(value):
    if value is None:
        return ""

    try:
        if math.isnan(value):
            return ""
    except (TypeError, ValueError):
        pass

    return str(value)


class Asset:

    def __init__(
        self,
        symbol,
        holdings=None,
        market_price_usd=None,
        market_price_as_of="",
        market_price_source="",
    ) -> None:

        self.symbol = symbol
        self.holdings = _optional_float(holdings)
        self.market_price_usd = _optional_float(market_price_usd)
        self.market_price_as_of = _optional_text(market_price_as_of)
        self.market_price_source = _optional_text(market_price_source)

