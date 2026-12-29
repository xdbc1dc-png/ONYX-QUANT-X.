"""Authenticated BingX USDT-M perpetual REST client."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

PRODUCTION_BASE_URL = "https://open-api.bingx.com"
VST_BASE_URL = "https://open-api-vst.bingx.com"
SOURCE_KEY = "BX-AI-SKILL"
SERVER_TIME_PATH = "/openApi/swap/v2/server/time"
RECV_WINDOW_MS = 5_000
MAX_RESPONSE_BYTES = 8 * 1024 * 1024

_LOG = logging.getLogger(__name__)


def redact_credentials(value, *credentials):
    """Remove credential fields and values from untrusted exchange data."""
    secrets = tuple(secret for secret in credentials if isinstance(secret, str) and secret)
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[REDACTED]")
        return value
    if isinstance(value, list):
        return [redact_credentials(item, *secrets) for item in value]
    if isinstance(value, dict):
        clean = {}
        for key, item in value.items():
            normalized = str(key).replace("_", "").replace("-", "").lower()
            clean_key = redact_credentials(str(key), *secrets)
            if normalized in {"apikey", "apisecret", "bingxapikey", "bingxapisecret"}:
                clean[clean_key] = "[REDACTED]"
            else:
                clean[clean_key] = redact_credentials(item, *secrets)
        return clean
    return value


class BingXError(RuntimeError):
    """Base exception for BingX HTTP and business errors."""


class BingXCredentialsMissing(BingXError):
    """Required server-side credentials were not configured."""


class BingXAPIError(BingXError):
    def __init__(
        self, message, *, status=None, code=None, retry_after=None,
        exchange_message=None, path=None, method=None,
    ):
        super().__init__(message)
        self.status = status
        self.code = code
        self.retry_after = retry_after
        self.exchange_message = exchange_message
        self.path = path
        self.method = method


def _safe_exchange_message(message, *credentials):
    if not isinstance(message, str):
        return None
    message = redact_credentials(message, *credentials)
    message = re.sub(r"https?://\S+", "[REDACTED URL]", message, flags=re.IGNORECASE)
    message = re.sub(
        r"(?i)\b(?:signature|api[_-]?key|secret)\s*[:=]\s*\S+",
        "[REDACTED FIELD]", message,
    )
    message = re.sub(r"\b[A-Za-z0-9_-]{32,}\b", "[REDACTED TOKEN]", message)
    message = re.sub(r"\b\d{6,}\b", "[REDACTED NUMBER]", message)
    return "".join(ch if ch.isprintable() else " " for ch in message)[:256]


def _business_code(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,12}", value):
        return int(value)
    return None


class BingXOutcomeUnknown(BingXError):
    """A write may have reached BingX; reconcile before any further write."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        return None


class BingXClient:
    """Small REST client with canonical signing and no automatic write replay."""

    def __init__(
        self,
        api_key: str | None = None,
        api_secret: str | None = None,
        *,
        base_url: str | None = None,
        timeout: float = 12.0,
        recv_window: int = RECV_WINDOW_MS,
        opener=None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[float, float], float] = random.uniform,
    ):
        self.api_key = api_key if api_key is not None else os.getenv("BINGX_API_KEY", "")
        self.api_secret = (
            api_secret if api_secret is not None else os.getenv("BINGX_API_SECRET", "")
        )
        if not self.api_key.strip() or not self.api_secret.strip():
            raise BingXCredentialsMissing(
                "BINGX CONFIGURED — AUTHENTICATION BLOCKED: "
                "BINGX_API_KEY and BINGX_API_SECRET are required"
            )
        configured_url = base_url or os.getenv(
            "BINGX_BASE_URL", PRODUCTION_BASE_URL
        )
        if configured_url not in {PRODUCTION_BASE_URL, VST_BASE_URL}:
            raise ValueError("BINGX_BASE_URL must be an official BingX REST URL")
        demo_mode = os.getenv("BINGX_DEMO_MODE", "false").strip().lower()
        if demo_mode not in {"true", "false"}:
            raise ValueError("BINGX_DEMO_MODE must be true or false")
        if configured_url == VST_BASE_URL and demo_mode != "true":
            raise ValueError("VST endpoint requires explicit BINGX_DEMO_MODE=true")
        if configured_url == PRODUCTION_BASE_URL and demo_mode == "true":
            raise ValueError(
                "BINGX_DEMO_MODE=true conflicts with the production REST URL"
            )
        if not 0 < timeout <= 60:
            raise ValueError("timeout must be greater than 0 and at most 60 seconds")
        if not 0 < recv_window <= RECV_WINDOW_MS:
            raise ValueError("recvWindow must be between 1 and 5000 milliseconds")
        self.base_url = configured_url
        self.timeout = timeout
        self.recv_window = recv_window
        self._clock = clock
        self._sleep = sleep
        self._jitter = jitter
        self._opener = opener or urllib.request.build_opener(_NoRedirectHandler())
        self._time_offset_ms = 0
        self._last_time_sync = 0.0

    @staticmethod
    def _value(value: Any) -> str:
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (dict, list, tuple)):
            return json.dumps(
                value, ensure_ascii=False, separators=(",", ":"), sort_keys=True
            )
        if value is None:
            return ""
        return str(value)

    @classmethod
    def canonical_parameters(cls, parameters: Mapping[str, Any]) -> str:
        pairs = []
        for key in sorted(parameters):
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", key):
                raise ValueError("parameter names must be ASCII alphanumeric")
            if key == "signature":
                continue
            pairs.append(f"{key}={cls._value(parameters[key])}")
        return "&".join(pairs)

    @staticmethod
    def _encode_query(parameters: Mapping[str, Any]) -> str:
        pairs = [
            (key, BingXClient._value(value))
            for key, value in parameters.items()
            if value is not None
        ]
        return urllib.parse.urlencode(
            pairs,
            doseq=False,
            quote_via=urllib.parse.quote,
            safe="-_.~",
        )

    def _signed_parameters(self, parameters):
        # Drop None values before signing: they are omitted from the URL by
        # _encode_query, so signing them (e.g. "symbol=") makes BingX reject
        # the signature. The signed set must equal the sent set.
        result = {
            key: value for key, value in dict(parameters).items()
            if value is not None
        }
        result["timestamp"] = int(self._clock() * 1000) + self._time_offset_ms
        result.setdefault("recvWindow", self.recv_window)
        canonical = self.canonical_parameters(result)
        result["signature"] = hmac.new(
            self.api_secret.encode("utf-8"),
            canonical.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return result

    def _headers(self, auth):
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "User-Agent": "ONYX-QUANT-X/0.6",
            "X-SOURCE-KEY": SOURCE_KEY,
        }
        if auth in {"signed", "api_key"}:
            headers["X-BX-APIKEY"] = self.api_key
        return headers

    @staticmethod
    def _retry_after(headers):
        value = headers.get("Retry-After") if headers else None
        try:
            delay = float(value) if value is not None else None
            return max(0.0, delay) if delay is not None and math.isfinite(delay) else None
        except (TypeError, ValueError):
            return None

    def _decode_response(
        self, raw, status, headers, *, allow_unenveloped=False, allow_empty=False
    ):
        if len(raw) > MAX_RESPONSE_BYTES:
            raise BingXAPIError("BingX response exceeded the size limit", status=status)
        if not raw:
            if allow_empty and 200 <= status < 300:
                return {"code": 0, "data": {}}
            raise BingXAPIError("BingX returned an empty response", status=status)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise BingXAPIError(
                "BingX returned invalid JSON",
                status=status,
                retry_after=BingXClient._retry_after(headers),
            ) from None
        if not isinstance(payload, dict):
            raise BingXAPIError("BingX response must be a JSON object", status=status)
        safe_message = _safe_exchange_message(
            payload.get("msg"), self.api_key, self.api_secret
        )
        if not 200 <= status < 300:
            code = payload.get("code")
            raise BingXAPIError(
                safe_message
                or "BingX request failed",
                status=status,
                code=_business_code(code),
                retry_after=BingXClient._retry_after(headers),
                exchange_message=safe_message,
            )
        if "code" not in payload:
            if allow_unenveloped:
                return payload
            raise BingXAPIError(
                "BingX response is missing its business code", status=status
            )
        code = payload["code"]
        if isinstance(code, bool) or str(code) != "0":
            raise BingXAPIError(
                safe_message
                or "BingX business request failed",
                status=status,
                code=_business_code(code),
                retry_after=BingXClient._retry_after(headers),
                exchange_message=safe_message,
            )
        return payload

    def _read_once(self, request, *, allow_unenveloped=False, allow_empty=False):
        try:
            response = self._opener.open(request, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            raw = exc.read(MAX_RESPONSE_BYTES + 1)
            headers = exc.headers
            try:
                return self._decode_response(
                    raw,
                    exc.code,
                    headers,
                    allow_unenveloped=allow_unenveloped,
                    allow_empty=allow_empty,
                )
            except BingXAPIError as api_error:
                raise BingXAPIError(
                    str(api_error) or "BingX request failed",
                    status=api_error.status,
                    code=api_error.code,
                    retry_after=api_error.retry_after,
                    exchange_message=api_error.exchange_message,
                ) from None
        with response:
            status = response.status
            headers = response.headers
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        return self._decode_response(
            raw,
            status,
            headers,
            allow_unenveloped=allow_unenveloped,
            allow_empty=allow_empty,
        )

    def request(
        self,
        method: str,
        path: str,
        parameters: Mapping[str, Any] | None = None,
        *,
        auth: str = "signed",
        retry_safe: bool | None = None,
        allow_unenveloped: bool = False,
        allow_empty: bool = False,
    ) -> dict[str, Any]:
        method = method.upper()
        if method not in {"GET", "POST", "PUT", "DELETE"}:
            raise ValueError("method must be GET, POST, PUT, or DELETE")
        if not path.startswith("/openApi/") or "?" in path or "#" in path:
            raise ValueError("path must be a fixed BingX OpenAPI path")
        if auth not in {"signed", "api_key", "none"}:
            raise ValueError("unsupported authentication mode")
        retry_safe = method == "GET" if retry_safe is None else retry_safe
        if retry_safe and method != "GET":
            raise ValueError("only GET requests may be retried")
        params = {key: value for key, value in (parameters or {}).items() if value is not None}
        if auth == "signed":
            if self._last_time_sync == 0 or self._clock() - self._last_time_sync > 300:
                self.sync_time()
        elif "timestamp" in params and "signature" in params:
            raise ValueError("unsigned requests cannot include a signature")

        attempts = 3 if retry_safe else 1
        for attempt in range(attempts):
            query_params = self._signed_parameters(params) if auth == "signed" else params
            if auth == "signed":
                # BingX (VST included) verifies the signature over the query
                # string exactly as sent. Send parameters in the same
                # canonical (sorted, raw-value) order that was signed, with
                # signature last; otherwise verification fails with
                # business code 100001.
                ordered = {
                    key: query_params[key]
                    for key in sorted(query_params)
                    if key != "signature"
                }
                if "signature" in query_params:
                    ordered["signature"] = query_params["signature"]
                query_params = ordered
            url = f"{self.base_url}{path}"
            query = self._encode_query(query_params)
            if query:
                url = f"{url}?{query}"
            request = urllib.request.Request(
                url,
                method=method,
                headers=self._headers(auth),
            )
            started = self._clock()
            try:
                payload = self._read_once(
                    request,
                    allow_unenveloped=allow_unenveloped,
                    allow_empty=allow_empty,
                )
                _LOG.info(
                    "bingx_request method=%s path=%s status=success duration_ms=%d",
                    method,
                    path,
                    max(0, int((self._clock() - started) * 1000)),
                )
                return redact_credentials(payload, self.api_key, self.api_secret)
            except BingXAPIError as exc:
                exc.exchange_message = _safe_exchange_message(
                    exc.exchange_message, self.api_key, self.api_secret,
                )
                exc.path = (
                    path if re.fullmatch(r"/openApi/[A-Za-z0-9/_-]+", path) else None
                )
                exc.method = method
                if method != "GET" and (
                    exc.status is None
                    or exc.status >= 500
                    or 300 <= exc.status < 400
                ):
                    raise BingXOutcomeUnknown(
                        "BingX write outcome is unknown; reconcile before retrying"
                    ) from None
                if not retry_safe or attempt == attempts - 1:
                    _LOG.warning(
                        "bingx_request method=%s path=%s status=error "
                        "http_status=%s business_code=%s",
                        method,
                        path,
                        exc.status,
                        exc.code,
                    )
                    raise
                if str(exc.code) != "100410" and exc.status not in {429, 418}:
                    raise
                delay = exc.retry_after
                if delay is None:
                    delay = (
                        300 if exc.code == 100410
                        else self._jitter(0.2, min(2.0, 0.2 * (2**attempt)))
                    )
                if delay > 30:
                    raise
                self._sleep(delay)
            except (urllib.error.URLError, TimeoutError, OSError):
                if retry_safe and attempt < attempts - 1:
                    self._sleep(self._jitter(0.2, min(2.0, 0.2 * (2**attempt))))
                    continue
                _LOG.warning(
                    "bingx_request method=%s path=%s status=transport_error",
                    method,
                    path,
                )
                if method != "GET":
                    raise BingXOutcomeUnknown(
                        "BingX write outcome is unknown; reconcile before retrying"
                    ) from None
                raise BingXError("BingX read request failed") from None
        raise BingXError("BingX request retry limit exhausted")

    def sync_time(self):
        before = self._clock()
        response = self.request(
            "GET",
            SERVER_TIME_PATH,
            auth="none",
            retry_safe=True,
        )
        after = self._clock()
        data = response.get("data")
        server_time = data.get("serverTime") if isinstance(data, dict) else None
        if isinstance(server_time, bool):
            raise BingXAPIError("BingX server-time response is invalid")
        try:
            server_time = int(server_time)
        except (TypeError, ValueError, OverflowError) as exc:
            raise BingXAPIError("BingX server-time response is invalid") from exc
        if server_time <= 0:
            raise BingXAPIError("BingX server-time response is invalid")
        self._time_offset_ms = server_time - int(((before + after) / 2) * 1000)
        self._last_time_sync = after
        return server_time

    def _get(self, path, parameters=None, *, auth="none"):
        return self.request("GET", path, parameters, auth=auth)

    def _write(
        self, method, path, parameters=None, *, auth="signed", allow_empty=False
    ):
        return self.request(
            method,
            path,
            parameters,
            auth=auth,
            retry_safe=False,
            allow_empty=allow_empty,
        )

    def server_time(self):
        return self._get(SERVER_TIME_PATH)

    def contracts(self, symbol=None):
        return self._get("/openApi/swap/v2/quote/contracts", {"symbol": symbol})

    def ticker(self, symbol=None):
        return self._get("/openApi/swap/v2/quote/ticker", {"symbol": symbol})

    def depth(self, symbol, limit=None):
        return self._get(
            "/openApi/swap/v2/quote/depth", {"symbol": symbol, "limit": limit}
        )

    def trades(self, symbol, limit=None):
        return self._get(
            "/openApi/swap/v2/quote/trades", {"symbol": symbol, "limit": limit}
        )

    def klines(self, symbol, interval, **parameters):
        return self._get(
            "/openApi/swap/v3/quote/klines",
            {"symbol": symbol, "interval": interval, **parameters},
        )

    def premium_index(self, symbol=None):
        return self._get(
            "/openApi/swap/v2/quote/premiumIndex", {"symbol": symbol}
        )

    def funding_rate(self, symbol, **parameters):
        return self._get(
            "/openApi/swap/v2/quote/fundingRate",
            {"symbol": symbol, **parameters},
        )

    def open_interest(self, symbol):
        return self._get(
            "/openApi/swap/v2/quote/openInterest", {"symbol": symbol}
        )

    def book_ticker(self, symbol=None):
        return self._get(
            "/openApi/swap/v2/quote/bookTicker", {"symbol": symbol}
        )

    def mark_price_klines(self, symbol, interval, **parameters):
        return self._get(
            "/openApi/swap/v1/market/markPriceKlines",
            {"symbol": symbol, "interval": interval, **parameters},
        )

    def symbol_price(self, symbol=None):
        return self._get(
            "/openApi/swap/v1/ticker/price", {"symbol": symbol}
        )

    def historical_trades(self, symbol, **parameters):
        return self._get(
            "/openApi/swap/v1/market/historicalTrades",
            {"symbol": symbol, "timestamp": self._server_timestamp(), **parameters},
        )

    def open_interest_history(self, symbol, **parameters):
        return self._get(
            "/openApi/swap/v1/openInterest/history",
            {"symbol": symbol, **parameters},
        )

    def trading_rules(self, symbol):
        return self._get(
            "/openApi/swap/v1/tradingRules",
            {"symbol": symbol, "timestamp": self._server_timestamp()},
        )

    def _server_timestamp(self):
        if self._last_time_sync == 0 or self._clock() - self._last_time_sync > 300:
            self.sync_time()
        return int(self._clock() * 1000) + self._time_offset_ms

    def account_balance(self, currency="USDT"):
        return self._get(
            "/openApi/swap/v3/user/balance",
            {"currency": currency},
            auth="signed",
        )

    def positions(self, symbol=None, currency="USDT"):
        return self._get(
            "/openApi/swap/v2/user/positions",
            {"symbol": symbol, "currency": currency},
            auth="signed",
        )

    def commission_rate(self, symbol=None):
        return self._get(
            "/openApi/swap/v2/user/commissionRate",
            {"symbol": symbol},
            auth="signed",
        )

    def income(self, **parameters):
        return self._get(
            "/openApi/swap/v2/user/income", parameters, auth="signed"
        )

    def leverage(self, symbol):
        return self._get(
            "/openApi/swap/v2/trade/leverage",
            {"symbol": symbol},
            auth="signed",
        )

    def set_leverage(self, symbol, side, leverage):
        return self._write(
            "POST",
            "/openApi/swap/v2/trade/leverage",
            {"symbol": symbol, "side": side, "leverage": leverage},
        )

    def set_leverage_verified(self, symbol, side, leverage):
        self.set_leverage(symbol, side, leverage)
        current = self.leverage(symbol).get("data")
        if not isinstance(current, dict):
            raise BingXAPIError("BingX leverage response is invalid")
        field = {
            "LONG": "longLeverage",
            "SHORT": "shortLeverage",
            "BOTH": "longLeverage",
        }.get(side)
        if field is None or int(current.get(field, -1)) != int(leverage):
            raise BingXError("BingX did not confirm the requested leverage")
        if side == "BOTH" and int(current.get("shortLeverage", -1)) != int(leverage):
            raise BingXError("BingX one-way leverage readback did not match")
        return current

    def margin_type(self, symbol):
        return self._get(
            "/openApi/swap/v2/trade/marginType",
            {"symbol": symbol},
            auth="signed",
        )

    def set_margin_type(self, symbol, margin_type):
        return self._write(
            "POST",
            "/openApi/swap/v2/trade/marginType",
            {"symbol": symbol, "marginType": margin_type},
        )

    def set_margin_type_verified(self, symbol, margin_type):
        self.set_margin_type(symbol, margin_type)
        current = self.margin_type(symbol).get("data")
        if not isinstance(current, dict) or current.get("marginType") != margin_type:
            raise BingXError("BingX did not confirm the requested margin type")
        return current

    def position_mode(self):
        return self._get(
            "/openApi/swap/v1/positionSide/dual", auth="signed"
        )

    def set_position_mode(self, dual_side_position):
        positions = self.positions()
        open_positions = positions.get("data")
        if not isinstance(open_positions, list):
            raise BingXAPIError("BingX positions response is invalid")
        orders = self.open_orders()
        open_orders = orders.get("data")
        if not isinstance(open_orders, list):
            raise BingXAPIError("BingX open-orders response is invalid")
        if open_positions or open_orders:
            raise BingXError(
                "Cannot change position mode while positions or open orders exist"
            )
        return self._write(
            "POST",
            "/openApi/swap/v1/positionSide/dual",
            {"dualSidePosition": dual_side_position},
        )

    def maintenance_margin_ratio(self, symbol=None):
        return self._get(
            "/openApi/swap/v1/maintMarginRatio",
            {"symbol": symbol},
            auth="signed",
        )

    def order_test(self, **parameters):
        self._validate_order(parameters)
        return self._write(
            "POST", "/openApi/swap/v2/trade/order/test", parameters
        )

    def place_order(self, **parameters):
        self._validate_order(parameters)
        payload = dict(parameters)
        for field in ("stopLoss", "takeProfit"):
            value = payload.get(field)
            if isinstance(value, Mapping):
                payload[field] = json.dumps(
                    value, ensure_ascii=False, separators=(",", ":"), sort_keys=True
                )
        return self._write(
            "POST", "/openApi/swap/v2/trade/order", payload
        )

    @staticmethod
    def _validate_order(parameters):
        symbol = parameters.get("symbol")
        if not isinstance(symbol, str) or not re.fullmatch(
            r"[A-Z0-9]+(?:[A-Z0-9]+)*-USDT", symbol
        ):
            raise ValueError("symbol must be a USDT perpetual contract")
        if parameters.get("side") not in {"BUY", "SELL"}:
            raise ValueError("side must be BUY or SELL")
        if parameters.get("positionSide") not in {"BOTH", "LONG", "SHORT"}:
            raise ValueError("positionSide must be BOTH, LONG, or SHORT")
        order_type = parameters.get("type")
        allowed_types = {
            "MARKET", "LIMIT", "STOP_MARKET", "STOP", "TAKE_PROFIT_MARKET",
            "TAKE_PROFIT", "TRAILING_STOP_MARKET", "TRAILING_TP_SL",
            "TRIGGER_LIMIT", "TRIGGER_MARKET",
        }
        if order_type not in allowed_types:
            raise ValueError("unsupported BingX order type")
        if order_type == "LIMIT" and (
            parameters.get("price") is None
            or parameters.get("timeInForce") not in {"GTC", "IOC", "FOK", "PostOnly"}
        ):
            raise ValueError("LIMIT orders require price and timeInForce")
        quantity = parameters.get("quantity")
        quote_quantity = parameters.get("quoteOrderQty")
        requires_quantity = order_type not in {"MARKET", "LIMIT"}
        if (quantity is None and (requires_quantity or quote_quantity is None)):
            raise ValueError("order requires a positive quantity")
        for name, value in (
            ("quantity", quantity),
            ("quoteOrderQty", quote_quantity),
            ("price", parameters.get("price")),
            ("stopPrice", parameters.get("stopPrice")),
        ):
            if value is None:
                continue
            try:
                decimal_value = Decimal(str(value))
            except (InvalidOperation, ValueError, TypeError) as exc:
                raise ValueError(f"{name} must be numeric") from exc
            if not decimal_value.is_finite() or decimal_value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if order_type in {
            "STOP_MARKET", "STOP", "TAKE_PROFIT_MARKET", "TAKE_PROFIT"
        } and parameters.get("stopPrice") is None:
            raise ValueError("conditional orders require stopPrice")
        if "clientOrderId" in parameters and order_type not in {"MARKET", "LIMIT"}:
            raise ValueError(
                "BingX clientOrderId is documented only for MARKET and LIMIT orders"
            )
        client_order_id = parameters.get("clientOrderId")
        if client_order_id is not None and (
            not isinstance(client_order_id, str)
            or not 1 <= len(client_order_id) <= 40
            or not re.fullmatch(r"[A-Za-z0-9_-]+", client_order_id)
        ):
            raise ValueError("clientOrderId must be 1-40 letters, digits, _ or -")
        reduce_only = parameters.get("reduceOnly")
        if reduce_only is not None and parameters.get("positionSide") != "BOTH":
            raise ValueError("reduceOnly is not supported in hedge mode")
        if parameters.get("closePosition") is not None and reduce_only is not None:
            raise ValueError("closePosition cannot be combined with reduceOnly")

    def order(self, symbol, *, order_id=None, client_order_id=None):
        return self._get(
            "/openApi/swap/v2/trade/order",
            {
                "symbol": symbol,
                "orderId": order_id,
                "clientOrderId": client_order_id,
            },
            auth="signed",
        )

    def open_order(self, symbol, *, order_id=None, client_order_id=None):
        return self._get(
            "/openApi/swap/v2/trade/openOrder",
            {
                "symbol": symbol,
                "orderId": order_id,
                "clientOrderId": client_order_id,
            },
            auth="signed",
        )

    def open_orders(self, symbol=None, currency="USDT", order_type=None):
        return self._get(
            "/openApi/swap/v2/trade/openOrders",
            {"symbol": symbol, "currency": currency, "type": order_type},
            auth="signed",
        )

    def all_orders(self, **parameters):
        return self._get(
            "/openApi/swap/v2/trade/allOrders",
            parameters,
            auth="signed",
        )

    def force_orders(self, **parameters):
        return self._get(
            "/openApi/swap/v2/trade/forceOrders",
            parameters,
            auth="signed",
        )

    def fill_history(self, **parameters):
        return self._get(
            "/openApi/swap/v2/trade/fillHistory",
            parameters,
            auth="signed",
        )

    def all_fill_orders(self, **parameters):
        return self._get(
            "/openApi/swap/v2/trade/allFillOrders",
            parameters,
            auth="signed",
        )

    def position_history(self, **parameters):
        return self._get(
            "/openApi/swap/v1/trade/positionHistory",
            parameters,
            auth="signed",
        )

    def position_history_v2(self, **parameters):
        return self._get(
            "/openApi/swap/v2/trade/positionHistory",
            parameters,
            auth="signed",
        )

    def cancel_order(self, symbol, *, order_id=None, client_order_id=None):
        if order_id is None and client_order_id is None:
            raise ValueError("order_id or client_order_id is required")
        return self._write(
            "DELETE",
            "/openApi/swap/v2/trade/order",
            {
                "symbol": symbol,
                "orderId": order_id,
                "clientOrderId": client_order_id,
            },
        )

    def cancel_orders(self, symbol, *, order_ids=None, client_order_ids=None):
        if not order_ids and not client_order_ids:
            raise ValueError("at least one order ID is required")
        if order_ids and len(order_ids) > 10:
            raise ValueError("BingX supports at most 10 IDs per batch cancel")
        if client_order_ids and len(client_order_ids) > 10:
            raise ValueError("BingX supports at most 10 IDs per batch cancel")
        return self._write(
            "DELETE",
            "/openApi/swap/v2/trade/batchOrders",
            {
                "symbol": symbol,
                "orderIdList": order_ids,
                "clientOrderIdList": client_order_ids,
            },
        )

    def cancel_all_orders(self, symbol=None, order_type=None):
        return self._write(
            "DELETE",
            "/openApi/swap/v2/trade/allOpenOrders",
            {"symbol": symbol, "type": order_type},
        )

    def cancel_all_after(self, action, timeout_seconds=None):
        if action not in {"ACTIVATE", "CLOSE"}:
            raise ValueError("cancelAllAfter action must be ACTIVATE or CLOSE")
        if action == "ACTIVATE" and (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, int)
            or not 10 <= timeout_seconds <= 120
        ):
            raise ValueError("ACTIVATE timeout must be between 10 and 120 seconds")
        parameters = {"type": action}
        if timeout_seconds is not None:
            parameters["timeOut"] = timeout_seconds
        return self._write(
            "POST", "/openApi/swap/v2/trade/cancelAllAfter", parameters
        )

    def close_all_positions(self, symbol=None):
        return self._write(
            "POST",
            "/openApi/swap/v2/trade/closeAllPositions",
            {"symbol": symbol},
        )

    def adjust_isolated_margin(self, symbol, amount, adjustment_type, **kwargs):
        if adjustment_type not in {1, 2}:
            raise ValueError("margin adjustment type must be 1 or 2")
        return self._write(
            "POST",
            "/openApi/swap/v2/trade/positionMargin",
            {
                "symbol": symbol,
                "amount": amount,
                "type": adjustment_type,
                **kwargs,
            },
        )

    def amend_order(self, symbol, quantity, *, order_id=None, client_order_id=None):
        if order_id is None and client_order_id is None:
            raise ValueError("order_id or client_order_id is required")
        return self._write(
            "POST",
            "/openApi/swap/v1/trade/amend",
            {
                "symbol": symbol,
                "quantity": quantity,
                "orderId": order_id,
                "clientOrderId": client_order_id,
            },
        )

    def cancel_replace(self, **parameters):
        required = {
            "symbol", "side", "positionSide", "type", "cancelReplaceMode"
        }
        if not required.issubset(parameters):
            raise ValueError("cancel_replace is missing required parameters")
        if not {"cancelOrderId", "cancelClientOrderId"}.intersection(parameters):
            raise ValueError("cancel_replace requires an order to cancel")
        return self._write(
            "POST",
            "/openApi/swap/v1/trade/cancelReplace",
            parameters,
        )

    def close_position(self, position_id):
        return self._write(
            "POST",
            "/openApi/swap/v1/trade/closePosition",
            {"positionId": position_id},
        )

    def income_history(self, **parameters):
        return self.income(**parameters)

    def create_listen_key(self):
        result = self.request(
            "POST",
            "/openApi/user/auth/userDataStream",
            auth="api_key",
            allow_unenveloped=True,
        )
        data = result.get("data", result)
        if not isinstance(data, dict) or not isinstance(data.get("listenKey"), str):
            raise BingXAPIError("BingX did not return a listenKey")
        return data["listenKey"]

    def keep_listen_key_alive(self, listen_key):
        if not listen_key:
            raise ValueError("listen_key is required")
        return self._write(
            "PUT",
            "/openApi/user/auth/userDataStream",
            {"listenKey": listen_key},
            auth="api_key",
            allow_empty=True,
        )

    def delete_listen_key(self, listen_key):
        if not listen_key:
            raise ValueError("listen_key is required")
        return self._write(
            "DELETE",
            "/openApi/user/auth/userDataStream",
            {"listenKey": listen_key},
            auth="api_key",
            allow_empty=True,
        )
