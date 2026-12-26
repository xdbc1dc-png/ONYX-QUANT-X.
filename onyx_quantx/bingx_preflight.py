"""Read-only BingX demo authentication and connectivity check."""
import json
import sys
from decimal import Decimal, InvalidOperation

from .bingx_client import VST_BASE_URL, BingXClient


def check_demo(client):
    if client.base_url != VST_BASE_URL:
        raise ValueError("Demo preflight requires the BingX VST endpoint")
    client.sync_time()
    contracts = client.contracts(symbol="BTC-USDT").get("data")
    if not isinstance(contracts, list) or not any(
        isinstance(item, dict) and item.get("symbol") == "BTC-USDT"
        for item in contracts
    ):
        raise ValueError("Demo contract data unavailable")
    book = client.depth("BTC-USDT", limit=5).get("data")
    try:
        bid = Decimal(str(book["bids"][0][0]))
        ask = Decimal(str(book["asks"][0][0]))
        if not bid.is_finite() or not ask.is_finite() or bid <= 0 or ask < bid:
            raise ValueError("invalid book")
    except (TypeError, KeyError, IndexError, InvalidOperation):
        raise ValueError("Demo market data unavailable") from None
    balances = client.account_balance(currency="VST").get("data")
    if not isinstance(balances, list) or not any(
        isinstance(item, dict) and item.get("asset") == "VST"
        and all(item.get(field) is not None for field in (
            "balance", "equity", "availableMargin", "usedMargin"
        ))
        for item in balances
    ):
        raise ValueError("Demo account data unavailable")
    positions = client.positions(currency="VST").get("data")
    if not isinstance(positions, list):
        raise ValueError("Demo futures position read unavailable")
    return {
        "environment": "DEMO_VST",
        "connectivity": "OK",
        "market_data": "OK",
        "authentication": "OK",
        "futures_account_read": "OK",
        "futures_trading_permission": "NOT_VERIFIED",
    }


def main():
    try:
        result = check_demo(BingXClient())
    except Exception:
        print("BingX demo preflight failed; check configuration, credentials and network.",
              file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
