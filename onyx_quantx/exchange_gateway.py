"""Fail-closed BingX private API gateway using the CCXT unified interface."""
from __future__ import annotations

import os
import time
import uuid

import ccxt

ORDER_STATES = {
    "CREATED", "VALIDATED", "SUBMITTED", "ACKNOWLEDGED",
    "PARTIALLY_FILLED", "FILLED", "CANCEL_REQUESTED",
    "CANCELLED", "REJECTED", "EXPIRED", "UNKNOWN",
}


class LiveExchangeGateway:
    def __init__(self, enabled=None, client=None):
        enabled = (
            os.getenv("LIVE_TRADING_ENABLED", "false").lower() == "true"
            if enabled is None else enabled
        )
        if enabled is not True:
            raise RuntimeError(
                "Live trading is disabled. Set LIVE_TRADING_ENABLED=true only "
                "with an owner-approved demo/test environment."
            )
        if client is not None:
            self.client = client
            return

        api_key = os.getenv("BINGX_API_KEY")
        api_secret = os.getenv("BINGX_API_SECRET")
        if not api_key or not api_secret:
            raise RuntimeError(
                "BINGX_API_KEY and BINGX_API_SECRET are required for live mode"
            )
        if os.getenv("BINGX_API_PASSWORD"):
            raise RuntimeError(
                "BingX API password/passphrase is not supported by this gateway"
            )
        self.client = ccxt.bingx({
            "apiKey": api_key,
            "secret": api_secret,
            "enableRateLimit": True,
            "timeout": 12_000,
            "options": {"defaultType": "swap"},
        })

    def _call(self, method, *args, retry_safe=False, **kwargs):
        operation = getattr(self.client, method)
        max_attempts = 3 if retry_safe else 1
        for attempt in range(max_attempts):
            try:
                return operation(*args, **kwargs)
            except (ccxt.NetworkError, ccxt.ExchangeNotAvailable,
                    ccxt.RequestTimeout):
                if attempt == max_attempts - 1:
                    return {"__unknown_outcome": True, "method": method}
                time.sleep(0.25 * (2 ** attempt))
            except ccxt.RateLimitExceeded:
                if not retry_safe:
                    return {"__unknown_outcome": True, "method": method}
                time.sleep(1 * (attempt + 1))
                if attempt == max_attempts - 1:
                    return {"__unknown_outcome": True, "method": method}

    def new_client_order_id(self):
        return f"onyx-{uuid.uuid4().hex}"

    def fetch_balance(self):
        return self._call("fetch_balance", retry_safe=True)

    def fetch_positions(self, symbols=None):
        if symbols:
            return self._call("fetch_positions", symbols, retry_safe=True)
        return self._call("fetch_positions", retry_safe=True)

    def set_leverage(self, symbol, leverage):
        return self._call("set_leverage", leverage, symbol)

    def set_margin_mode(self, symbol, margin_mode):
        return self._call("set_margin_mode", margin_mode, symbol)

    def submit_market_order(self, symbol, side, quantity, client_order_id=None):
        return self.submit_order(
            symbol, "market", side, quantity, None, client_order_id
        )

    def submit_limit_order(self, symbol, side, quantity, price,
                           client_order_id=None):
        return self.submit_order(
            symbol, "limit", side, quantity, price, client_order_id
        )

    def submit_order(self, symbol, order_type, side, quantity, price=None,
                     client_order_id=None):
        client_order_id = client_order_id or self.new_client_order_id()
        params = {"clientOrderId": client_order_id}
        try:
            response = self._call(
                "create_order",
                symbol,
                order_type,
                side,
                quantity,
                price,
                params,
            )
        except ccxt.BaseError:
            return {
                "state": "REJECTED",
                "clientOrderId": client_order_id,
            }
        if isinstance(response, dict) and response.get("__unknown_outcome"):
            return {
                "state": "UNKNOWN",
                "clientOrderId": client_order_id,
                "ambiguous": True,
            }
        if not isinstance(response, dict):
            return {
                "state": "UNKNOWN",
                "clientOrderId": client_order_id,
                "ambiguous": True,
            }
        status = str(response.get("status", "")).lower()
        state = {
            "open": "ACKNOWLEDGED",
            "closed": "FILLED",
            "canceled": "CANCELLED",
            "cancelled": "CANCELLED",
            "rejected": "REJECTED",
            "expired": "EXPIRED",
        }.get(status, "UNKNOWN")
        return {
            "state": state,
            "clientOrderId": client_order_id,
            "response": response,
        }

    def cancel_order(self, order_id, symbol):
        response = self._call("cancel_order", order_id, symbol)
        if isinstance(response, dict) and response.get("__unknown_outcome"):
            return {"state": "UNKNOWN", "ambiguous": True}
        return {"state": "CANCELLED", "response": response}

    def fetch_order(self, order_id, symbol):
        response = self._call(
            "fetch_order", order_id, symbol, retry_safe=True
        )
        if isinstance(response, dict) and response.get("__unknown_outcome"):
            return {"state": "UNKNOWN", "ambiguous": True}
        if not isinstance(response, dict):
            return {"state": "UNKNOWN", "ambiguous": True}
        status = str(response.get("status", "")).lower()
        filled = response.get("filled")
        state = {
            "open": "ACKNOWLEDGED",
            "closed": "FILLED",
            "canceled": "CANCELLED",
            "cancelled": "CANCELLED",
            "rejected": "REJECTED",
            "expired": "EXPIRED",
        }.get(status, "UNKNOWN")
        if state == "ACKNOWLEDGED" and filled not in (None, 0, "0"):
            state = "PARTIALLY_FILLED"
        return {"state": state, "response": response}
