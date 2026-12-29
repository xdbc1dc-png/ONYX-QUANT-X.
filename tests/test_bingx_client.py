import hashlib
import hmac
import io
import json
import os
import sqlite3
import tempfile
import traceback
import unittest
import urllib.error
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from onyx_quantx.bingx_client import (
    PRODUCTION_BASE_URL,
    BingXAPIError,
    BingXClient,
    BingXError,
    BingXOutcomeUnknown,
)
from onyx_quantx.exchange_state import ExchangeStateStore


class FakeResponse:
    def __init__(self, payload, status=200, headers=None):
        self.payload = payload
        self.status = status
        self.headers = headers or {}

    def read(self, limit=-1):
        return self.payload[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class QueueOpener:
    def __init__(self, *items):
        self.items = list(items)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        result = self.items.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


def response(payload, status=200, headers=None):
    return FakeResponse(json.dumps(payload).encode(), status, headers)


class BingXClientTests(unittest.TestCase):
    def _client(self, opener, *, clock=lambda: 1000.0, sleep=None, jitter=None):
        client = BingXClient(
            "key",
            "secret",
            base_url=PRODUCTION_BASE_URL,
            opener=opener,
            clock=clock,
            sleep=sleep or (lambda _delay: None),
            jitter=jitter or (lambda _low, _high: 0),
        )
        return client

    def test_missing_credentials_report_authentication_blocked(self):
        with patch.dict(os.environ, {"BINGX_API_KEY": "", "BINGX_API_SECRET": ""}):
            with self.assertRaisesRegex(RuntimeError, "AUTHENTICATION BLOCKED"):
                BingXClient()

    def test_api_error_preserves_safe_business_message_but_hides_transport_details(self):
        # BingX business messages (e.g. 100001 signature mismatch) are safe
        # diagnostics and must be preserved — hiding them caused silent
        # startup failures. Transport errors must still never leak details.
        private = "example-sensitive-value"
        client = self._client(QueueOpener(response({
            "code": 100001, "msg": private,
        })))
        client._last_time_sync = 1000.0
        with self.assertRaises(BingXAPIError) as error:
            client.account_balance()
        self.assertEqual(error.exception.code, 100001)
        self.assertIn(private, str(error.exception))
        # Credentials/signatures must never appear regardless of message.
        rendered = "".join(traceback.format_exception(error.exception))
        self.assertNotIn("secret", rendered)

        client = self._client(QueueOpener(
            urllib.error.URLError(private),
            urllib.error.URLError(private),
            urllib.error.URLError(private),
        ))
        client._last_time_sync = 1000.0
        with self.assertRaises(BingXError) as error:
            client.account_balance()
        self.assertNotIn(private, "".join(traceback.format_exception(error.exception)))

    def test_exchange_data_redacts_credentials_and_sensitive_fields(self):
        client = self._client(QueueOpener(response({
            "code": 0,
            "data": {"apiSecret": "other", "nested": ["key secret"]},
        })))
        payload = client.contracts()
        self.assertNotIn("key secret", json.dumps(payload))
        self.assertNotIn("other", json.dumps(payload))

    def test_redacted_exchange_data_stays_out_of_database(self):
        private_key = "example-test-private-key"
        private_secret = "example-test-private-secret"
        client = BingXClient(
            private_key, private_secret,
            opener=QueueOpener(response({
                "code": 0,
                "data": [{
                    "symbol": "BTC-USDT", "side": "BUY", "positionSide": "BOTH",
                    "type": "LIMIT", "origQty": "1", "executedQty": "0",
                    "price": "10", "status": "NEW", "orderId": "123",
                    "message": f"{private_key} {private_secret}",
                }],
            })),
        )
        client._last_time_sync = client._clock()
        orders = client.open_orders()["data"]
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/state.db"
            store = ExchangeStateStore(path)
            store.reconcile_open_orders(orders)
            with sqlite3.connect(path) as db:
                raw = db.execute(
                    "SELECT raw_response FROM live_open_orders"
                ).fetchone()[0]
            self.assertNotIn(private_key, raw)
            self.assertNotIn(private_secret, raw)

    def test_only_official_base_urls_are_accepted(self):
        with self.assertRaisesRegex(ValueError, "official BingX"):
            BingXClient("key", "secret", base_url="https://attacker.invalid")

    def test_production_and_demo_configuration_cannot_be_mixed(self):
        with patch.dict(os.environ, {"BINGX_DEMO_MODE": "true"}):
            with self.assertRaisesRegex(ValueError, "conflicts"):
                BingXClient("key", "secret", base_url=PRODUCTION_BASE_URL)

    def test_signature_is_over_sorted_raw_values_sent_url_encoded(self):
        opener = QueueOpener(
            response({"code": 0, "data": {"serverTime": 1_000_000}}),
            response({"code": 0, "data": [{"asset": "USDT"}]}),
        )
        client = self._client(opener)
        result = client.account_balance()
        self.assertEqual(result["data"][0]["asset"], "USDT")
        request, timeout = opener.requests[1]
        self.assertEqual(timeout, 12.0)
        self.assertEqual(request.get_method(), "GET")
        self.assertTrue(request.full_url.startswith(PRODUCTION_BASE_URL))
        self.assertEqual(request.get_header("X-bx-apikey"), "key")
        self.assertEqual(request.get_header("X-source-key"), "BX-AI-SKILL")
        parsed = parse_qs(urlsplit(request.full_url).query)
        self.assertEqual(parsed["currency"], ["USDT"])
        signature = parsed.pop("signature")[0]
        canonical = "&".join(
            f"{key}={values[0]}" for key, values in sorted(parsed.items())
        )
        expected = hmac.new(
            b"secret", canonical.encode(), hashlib.sha256
        ).hexdigest()
        self.assertEqual(signature, expected)
        self.assertIn("timestamp", parsed)
        self.assertIn("recvWindow", parsed)

    def test_vst_positions_omit_none_before_signing(self):
        opener = QueueOpener(response({"code": 0, "data": []}))
        with patch.dict(os.environ, {"BINGX_DEMO_MODE": "true"}):
            client = BingXClient(
                "key", "secret", base_url="https://open-api-vst.bingx.com",
                opener=opener, clock=lambda: 1000.0,
            )
        client._last_time_sync = 1000.0
        client.positions(currency="VST")
        request = opener.requests[0][0]
        parsed = parse_qs(urlsplit(request.full_url).query, keep_blank_values=True)
        self.assertNotIn("symbol", parsed)
        self.assertEqual(parsed["currency"], ["VST"])
        signature = parsed.pop("signature")[0]
        canonical = "&".join(f"{key}={value[0]}" for key, value in sorted(parsed.items()))
        self.assertEqual(
            signature, hmac.new(b"secret", canonical.encode(), hashlib.sha256).hexdigest(),
        )

    def test_http_business_error_preserves_sanitized_diagnostics(self):
        body = json.dumps({
            "code": "100001",
            "msg": "Signature invalid https://host/path?signature=deadbeef key secret",
        }).encode()
        opener = QueueOpener(urllib.error.HTTPError(
            "https://example.invalid/signed?signature=hidden",
            401, "unauthorized", {}, io.BytesIO(body),
        ))
        client = self._client(opener)
        client._last_time_sync = 1000.0
        with self.assertRaises(BingXAPIError) as raised:
            client.account_balance()
        error = raised.exception
        self.assertEqual(error.status, 401)
        self.assertEqual(error.code, 100001)
        self.assertEqual(error.path, "/openApi/swap/v3/user/balance")
        self.assertIn("Signature invalid", error.exchange_message)
        for secret in ("https://", "deadbeef", "key", "secret", "hidden"):
            self.assertNotIn(secret, error.exchange_message)
            self.assertNotIn(secret, "".join(traceback.format_exception(error)))

    def test_time_sync_uses_server_time_midpoint_and_does_not_log_secret(self):
        opener = QueueOpener(
            response({"code": 0, "data": {"serverTime": 1_000_250}})
        )
        client = self._client(opener)
        self.assertEqual(client.sync_time(), 1_000_250)
        self.assertEqual(client._time_offset_ms, 250)
        self.assertNotIn("secret", repr(opener.requests[0][0].header_items()))

    def test_signature_matches_query_string_exactly_as_sent(self):
        # BingX verifies HMAC over the query string as sent. The signed
        # (sorted, raw-value) string must therefore appear verbatim in the
        # URL before "&signature=", or VST returns code 100001.
        opener = QueueOpener(
            response({"code": 0, "data": {"serverTime": 1_000_000}}),
            response({"code": 0, "data": [{"asset": "VST"}]}),
        )
        client = self._client(opener)
        client.account_balance(currency="VST")
        request, _timeout = opener.requests[1]
        query = urlsplit(request.full_url).query
        signed_part, signature = query.rsplit("&signature=", 1)
        expected = hmac.new(
            b"secret", signed_part.encode(), hashlib.sha256
        ).hexdigest()
        self.assertEqual(signature, expected)

    def test_none_parameters_are_neither_sent_nor_signed(self):
        # Optional params passed as None (e.g. symbol=None) are omitted from
        # the URL; they must also be excluded from the signature.
        opener = QueueOpener(
            response({"code": 0, "data": {"serverTime": 1_000_000}}),
            response({"code": 0, "data": []}),
        )
        client = self._client(opener)
        client.positions(symbol=None, currency="VST")
        request, _timeout = opener.requests[1]
        query = urlsplit(request.full_url).query
        self.assertNotIn("symbol=", query)
        signed_part, signature = query.rsplit("&signature=", 1)
        expected = hmac.new(
            b"secret", signed_part.encode(), hashlib.sha256
        ).hexdigest()
        self.assertEqual(signature, expected)

    def test_nested_protection_is_json_encoded_and_validated(self):
        opener = QueueOpener(
            response({"code": 0, "data": {"serverTime": 1_000_000}}),
            response({"code": 0, "data": {"orderID": "9007199254740999"}}),
        )
        client = self._client(opener)
        client.place_order(
            symbol="BTC-USDT",
            side="BUY",
            positionSide="BOTH",
            type="MARKET",
            quantity="0.001",
            clientOrderId="onyx-123",
            stopLoss={
                "type": "STOP_MARKET",
                "stopPrice": 90_000,
                "workingType": "MARK_PRICE",
            },
        )
        request = opener.requests[1][0]
        parsed = parse_qs(urlsplit(request.full_url).query)
        stop_loss = json.loads(parsed["stopLoss"][0])
        self.assertEqual(stop_loss["stopPrice"], 90_000)
        self.assertEqual(parsed["clientOrderId"], ["onyx-123"])

    def test_ambiguous_order_timeout_is_not_retried(self):
        opener = QueueOpener(urllib.error.URLError("timeout"))
        client = self._client(opener)
        client._last_time_sync = 1000.0
        with self.assertRaises(BingXOutcomeUnknown):
            client.place_order(
                symbol="BTC-USDT",
                side="BUY",
                positionSide="BOTH",
                type="MARKET",
                quantity="0.001",
                clientOrderId="onyx-123",
            )
        self.assertEqual(len(opener.requests), 1)

    def test_safe_read_retries_transport_error_but_business_errors_are_explicit(self):
        sleeps = []
        opener = QueueOpener(
            urllib.error.URLError("transient"),
            response({"code": 0, "data": [{"symbol": "BTC-USDT"}]}),
        )
        client = self._client(opener, sleep=sleeps.append)
        client._last_time_sync = 1000.0
        result = client.contracts()
        self.assertEqual(result["data"][0]["symbol"], "BTC-USDT")
        self.assertEqual(len(opener.requests), 2)
        self.assertEqual(sleeps, [0])

        failed = self._client(
            QueueOpener(response({"code": 101400, "msg": "invalid quantity"}))
        )
        failed._last_time_sync = 1000.0
        with self.assertRaises(BingXAPIError) as error:
            failed.contracts()
        self.assertEqual(error.exception.code, 101400)

    def test_rate_limit_retry_is_bounded_and_respects_retry_after(self):
        sleeps = []
        opener = QueueOpener(
            response(
                {"code": 100410, "msg": "Too many requests"},
                headers={"Retry-After": "0.25"},
            ),
            response({"code": 0, "data": []}),
        )
        client = self._client(opener, sleep=sleeps.append)
        client._last_time_sync = 1000.0
        client.contracts()
        self.assertEqual(sleeps, [0.25])

    def test_signed_read_retry_uses_fresh_timestamp_and_signature(self):
        now = [1000.0]
        opener = QueueOpener(
            response({"code": 100410, "msg": "rate limited"}, headers={"Retry-After": "5"}),
            response({"code": 0, "data": []}),
        )
        client = self._client(
            opener, clock=lambda: now[0],
            sleep=lambda delay: now.__setitem__(0, now[0] + delay),
        )
        client._last_time_sync = now[0]
        client.positions(currency="VST")
        queries = [
            parse_qs(urlsplit(request.full_url).query)
            for request, _ in opener.requests
        ]
        self.assertEqual(int(queries[1]["timestamp"][0]) - int(queries[0]["timestamp"][0]), 5000)
        self.assertNotEqual(queries[0]["signature"], queries[1]["signature"])

    def test_write_http_5xx_is_unknown_not_a_business_rejection(self):
        opener = QueueOpener(response({"msg": "gateway timeout"}, status=502))
        client = self._client(opener)
        client._last_time_sync = 1000.0
        with self.assertRaises(BingXOutcomeUnknown):
            client.set_leverage("BTC-USDT", "BOTH", 2)
        self.assertEqual(len(opener.requests), 1)

    def test_read_response_must_have_success_business_code(self):
        opener = QueueOpener(response({"data": []}))
        client = self._client(opener)
        client._last_time_sync = 1000.0
        with self.assertRaisesRegex(BingXAPIError, "business code"):
            client.contracts()

    def test_order_validation_fails_closed(self):
        client = self._client(QueueOpener())
        valid = {
            "symbol": "BTC-USDT",
            "side": "BUY",
            "positionSide": "BOTH",
            "type": "MARKET",
            "quantity": "0.01",
        }
        for invalid in (
            {**valid, "symbol": "BTC/USDT"},
            {**valid, "quantity": "NaN"},
            {**valid, "clientOrderId": "invalid id"},
            {**valid, "type": "STOP_MARKET"},
            {**valid, "reduceOnly": True, "positionSide": "LONG"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                client._validate_order(invalid)

    def test_position_mode_changes_require_no_open_positions_or_orders(self):
        client = self._client(QueueOpener())
        with (
            patch.object(client, "positions", return_value={"data": []}),
            patch.object(client, "open_orders", return_value={"data": []}),
            patch.object(
                client, "_write", return_value={"code": 0, "data": {}}
            ) as write,
        ):
            client.set_position_mode(True)
        write.assert_called_once_with(
            "POST", "/openApi/swap/v1/positionSide/dual",
            {"dualSidePosition": True},
        )
        with patch.object(
                client, "positions", return_value={"data": [{"symbol": "BTC-USDT"}]}
        ), patch.object(client, "open_orders", return_value={"data": []}):
            with self.assertRaisesRegex(BingXError, "positions or open orders"):
                client.set_position_mode(False)

    def test_listen_key_endpoints_use_api_key_header_without_hmac(self):
        opener = QueueOpener(
            response({"listenKey": "safe-test-listener"}),
            FakeResponse(b"", status=200),
            FakeResponse(b"", status=200),
        )
        client = self._client(opener)
        key = client.create_listen_key()
        client.keep_listen_key_alive(key)
        client.delete_listen_key(key)
        self.assertEqual(key, "safe-test-listener")
        self.assertEqual(
            [request.get_method() for request, _ in opener.requests],
            ["POST", "PUT", "DELETE"],
        )
        self.assertTrue(
            all(
                request.get_header("X-bx-apikey") == "key"
                for request, _ in opener.requests
            )
        )
        self.assertNotIn("signature", opener.requests[0][0].full_url)

    def test_documented_operation_wrappers_use_exact_paths_and_methods(self):
        client = self._client(QueueOpener())
        cases = (
            ("GET", "/openApi/swap/v2/quote/contracts", lambda: client.contracts()),
            ("GET", "/openApi/swap/v2/quote/ticker", lambda: client.ticker()),
            ("GET", "/openApi/swap/v2/quote/depth", lambda: client.depth("BTC-USDT")),
            ("GET", "/openApi/swap/v2/quote/trades", lambda: client.trades("BTC-USDT")),
            ("GET", "/openApi/swap/v3/quote/klines", lambda: client.klines("BTC-USDT", "1m")),
            ("GET", "/openApi/swap/v2/quote/premiumIndex", lambda: client.premium_index()),
            ("GET", "/openApi/swap/v2/quote/fundingRate", lambda: client.funding_rate("BTC-USDT")),
            ("GET", "/openApi/swap/v2/quote/openInterest", lambda: client.open_interest("BTC-USDT")),
            ("GET", "/openApi/swap/v1/tradingRules", lambda: client.trading_rules("BTC-USDT")),
            ("GET", "/openApi/swap/v3/user/balance", lambda: client.account_balance()),
            ("GET", "/openApi/swap/v2/user/positions", lambda: client.positions()),
            ("GET", "/openApi/swap/v2/user/commissionRate", lambda: client.commission_rate()),
            ("GET", "/openApi/swap/v2/user/income", lambda: client.income()),
            ("GET", "/openApi/swap/v2/trade/leverage", lambda: client.leverage("BTC-USDT")),
            ("POST", "/openApi/swap/v2/trade/leverage", lambda: client.set_leverage("BTC-USDT", "BOTH", 2)),
            ("GET", "/openApi/swap/v2/trade/marginType", lambda: client.margin_type("BTC-USDT")),
            ("POST", "/openApi/swap/v2/trade/marginType", lambda: client.set_margin_type("BTC-USDT", "ISOLATED")),
            ("GET", "/openApi/swap/v1/positionSide/dual", lambda: client.position_mode()),
            ("GET", "/openApi/swap/v1/maintMarginRatio", lambda: client.maintenance_margin_ratio()),
            ("POST", "/openApi/swap/v2/trade/order/test", lambda: client.order_test(
                symbol="BTC-USDT", side="BUY", positionSide="BOTH",
                type="MARKET", quantity="0.01",
            )),
            ("POST", "/openApi/swap/v2/trade/order", lambda: client.place_order(
                symbol="BTC-USDT", side="BUY", positionSide="BOTH",
                type="MARKET", quantity="0.01",
            )),
            ("GET", "/openApi/swap/v2/trade/order", lambda: client.order("BTC-USDT", order_id="1")),
            ("GET", "/openApi/swap/v2/trade/openOrder", lambda: client.open_order("BTC-USDT", order_id="1")),
            ("GET", "/openApi/swap/v2/trade/openOrders", lambda: client.open_orders()),
            ("GET", "/openApi/swap/v2/trade/allOrders", lambda: client.all_orders()),
            ("GET", "/openApi/swap/v2/trade/fillHistory", lambda: client.fill_history()),
            ("GET", "/openApi/swap/v2/trade/allFillOrders", lambda: client.all_fill_orders()),
            ("GET", "/openApi/swap/v1/trade/positionHistory", lambda: client.position_history()),
            ("DELETE", "/openApi/swap/v2/trade/order", lambda: client.cancel_order("BTC-USDT", order_id="1")),
            ("DELETE", "/openApi/swap/v2/trade/batchOrders", lambda: client.cancel_orders("BTC-USDT", order_ids=["1"])),
            ("DELETE", "/openApi/swap/v2/trade/allOpenOrders", lambda: client.cancel_all_orders()),
            ("POST", "/openApi/swap/v1/trade/amend", lambda: client.amend_order("BTC-USDT", "0.01", order_id="1")),
            ("POST", "/openApi/swap/v1/trade/cancelReplace", lambda: client.cancel_replace(
                symbol="BTC-USDT", cancelOrderId="1", side="BUY",
                positionSide="BOTH", type="LIMIT",
                cancelReplaceMode="STOP_ON_FAILURE",
            )),
            ("POST", "/openApi/swap/v1/trade/closePosition", lambda: client.close_position("1")),
        )
        calls = []

        def record(method, path, *args, **kwargs):
            calls.append((method, path))
            return {"code": 0, "data": {}}

        with (
            patch.object(client, "request", side_effect=record),
            patch.object(client, "_server_timestamp", return_value=1_000_000),
        ):
            for _method, _path, invoke in cases:
                invoke()
        self.assertEqual(calls, [(method, path) for method, path, _ in cases])


if __name__ == "__main__":
    unittest.main()
