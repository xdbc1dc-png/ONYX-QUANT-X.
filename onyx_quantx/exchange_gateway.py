"""Fail-closed private BingX execution gateway."""
from __future__ import annotations

import os
import time
import uuid

import ccxt

from .bingx_client import (
    PRODUCTION_BASE_URL,
    VST_BASE_URL,
    BingXAPIError,
    BingXClient,
    BingXOutcomeUnknown,
)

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
            self._raw_bingx = isinstance(client, BingXClient)
            return

        demo_mode = os.getenv("BINGX_DEMO_MODE", "false").strip().lower()
        base_url = os.getenv("BINGX_BASE_URL", PRODUCTION_BASE_URL)
        if demo_mode == "true":
            if base_url != VST_BASE_URL:
                raise RuntimeError("BingX demo execution requires the VST REST URL")
        elif base_url != PRODUCTION_BASE_URL:
            raise RuntimeError("BingX production execution requires the production URL")
        if os.getenv("BINGX_API_PASSWORD"):
            raise RuntimeError(
                "BingX API password/passphrase is not supported by this gateway"
            )
        self.client = BingXClient()
        self._raw_bingx = True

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

    @staticmethod
    def _bingx_symbol(symbol):
        if not isinstance(symbol, str):
            raise ValueError("symbol must be a string")
        base = symbol.split(":", 1)[0]
        if "/" in base:
            parts = base.split("/")
            if len(parts) != 2 or parts[1] != "USDT":
                raise ValueError("only USDT-margined BingX contracts are supported")
            base = f"{parts[0]}-USDT"
        if not base.endswith("-USDT"):
            raise ValueError("only USDT-margined BingX contracts are supported")
        return base.upper()

    @staticmethod
    def _map_rest_status(response):
        status = str(response.get("status", "")).upper()
        return {
            "NEW": "ACKNOWLEDGED",
            "PENDING": "ACKNOWLEDGED",
            "PARTIALLYFILLED": "PARTIALLY_FILLED",
            "PARTIALLY_FILLED": "PARTIALLY_FILLED",
            "FILLED": "FILLED",
            "CANCELLED": "CANCELLED",
            "CANCELED": "CANCELLED",
            "FAILED": "REJECTED",
            "REJECTED": "REJECTED",
            "EXPIRED": "EXPIRED",
        }.get(status, "UNKNOWN")

    def _rest_order_query(self, symbol, *, order_id=None, client_order_id=None):
        try:
            payload = self.client.order(
                self._bingx_symbol(symbol),
                order_id=order_id,
                client_order_id=client_order_id,
            )
        except BingXAPIError:
            return {"state": "UNKNOWN", "ambiguous": True}
        data = payload.get("data")
        if not isinstance(data, dict):
            return {"state": "UNKNOWN", "ambiguous": True}
        return {
            "state": self._map_rest_status(data),
            "response": data,
            "orderId": str(data.get("orderID", data.get("orderId", ""))),
            "clientOrderId": data.get("clientOrderId", client_order_id),
        }

    def fetch_balance(self):
        if self._raw_bingx:
            return self.client.account_balance(currency="USDT")
        return self._call("fetch_balance", retry_safe=True)

    def fetch_positions(self, symbols=None):
        if self._raw_bingx:
            symbol = self._bingx_symbol(symbols[0]) if symbols else None
            return self.client.positions(symbol=symbol, currency="USDT")
        if symbols:
            return self._call("fetch_positions", symbols, retry_safe=True)
        return self._call("fetch_positions", retry_safe=True)

    def set_leverage(self, symbol, leverage, side="BOTH"):
        if self._raw_bingx:
            return self.client.set_leverage_verified(
                self._bingx_symbol(symbol), side, leverage
            )
        return self._call("set_leverage", leverage, symbol)

    def set_margin_mode(self, symbol, margin_mode):
        if self._raw_bingx:
            mapped = {
                "cross": "CROSSED",
                "crossed": "CROSSED",
                "isolated": "ISOLATED",
                "separate_isolated": "SEPARATE_ISOLATED",
            }.get(str(margin_mode).lower())
            if mapped is None:
                raise ValueError("unsupported BingX margin mode")
            return self.client.set_margin_type_verified(
                self._bingx_symbol(symbol), mapped
            )
        return self._call("set_margin_mode", margin_mode, symbol)

    def submit_market_order(
        self, symbol, side, quantity, client_order_id=None, *, position_side="BOTH"
    ):
        return self.submit_order(
            symbol, "market", side, quantity, None, client_order_id,
            position_side=position_side,
        )

    def submit_limit_order(self, symbol, side, quantity, price,
                           client_order_id=None):
        return self.submit_order(
            symbol, "limit", side, quantity, price, client_order_id
        )

    def submit_order(self, symbol, order_type, side, quantity, price=None,
                     client_order_id=None, *, position_side="BOTH",
                     time_in_force="GTC", stop_loss=None, take_profit=None,
                     reduce_only=None, stop_price=None, close_position=None):
        client_order_id = client_order_id or self.new_client_order_id()
        if self._raw_bingx:
            params = {
                "symbol": self._bingx_symbol(symbol),
                "side": str(side).upper(),
                "positionSide": position_side,
                "type": str(order_type).upper(),
                "quantity": quantity,
            }
            params["clientOrderId"] = client_order_id
            if price is not None:
                params["price"] = price
            if str(order_type).lower() == "limit":
                params["timeInForce"] = time_in_force
            if stop_loss is not None:
                params["stopLoss"] = stop_loss
            if take_profit is not None:
                params["takeProfit"] = take_profit
            if stop_price is not None:
                params["stopPrice"] = stop_price
            if reduce_only is not None:
                params["reduceOnly"] = reduce_only
            if close_position is not None:
                params["closePosition"] = close_position
            try:
                result = self.client.place_order(**params)
            except BingXOutcomeUnknown:
                recovered = self._rest_order_query(
                    symbol,
                    client_order_id=(
                        client_order_id
                        if params["type"] in {"MARKET", "LIMIT"}
                        else None
                    ),
                )
                if recovered["state"] == "UNKNOWN":
                    recovered.update({
                        "clientOrderId": client_order_id,
                        "ambiguous": True,
                    })
                return recovered
            except BingXAPIError as exc:
                return {
                    "state": "REJECTED",
                    "clientOrderId": client_order_id,
                    "businessCode": exc.code,
                    "reason": str(exc),
                }
            data = result.get("data")
            if not isinstance(data, dict):
                return {
                    "state": "UNKNOWN",
                    "clientOrderId": client_order_id,
                    "ambiguous": True,
                }
            state = self._map_rest_status(data)
            response = {
                "state": state,
                "clientOrderId": client_order_id,
                "orderId": str(data.get("orderID", data.get("orderId", ""))),
                "response": data,
            }
            if state == "UNKNOWN":
                query = self._rest_order_query(
                    symbol, client_order_id=client_order_id
                )
                return {**response, **query}
            return response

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
        if self._raw_bingx:
            try:
                self.client.cancel_order(
                    self._bingx_symbol(symbol), order_id=str(order_id)
                )
            except BingXOutcomeUnknown:
                recovered = self._rest_order_query(symbol, order_id=order_id)
                if recovered["state"] == "UNKNOWN":
                    recovered["ambiguous"] = True
                return recovered
            except BingXAPIError as exc:
                return {
                    "state": "UNKNOWN",
                    "businessCode": exc.code,
                    "reason": str(exc),
                }
            return self._rest_order_query(symbol, order_id=order_id)
        response = self._call("cancel_order", order_id, symbol)
        if isinstance(response, dict) and response.get("__unknown_outcome"):
            return {"state": "UNKNOWN", "ambiguous": True}
        return {"state": "CANCELLED", "response": response}

    def fetch_order(self, order_id, symbol):
        if self._raw_bingx:
            return self._rest_order_query(symbol, order_id=order_id)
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
