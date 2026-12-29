import hashlib
import hmac
import ipaddress
import json
import os
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from onyx_quantx.config import CFG
from onyx_quantx.exchange_state import ExchangeStateStore
from onyx_quantx.paper import PaperBroker

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
if not WEB.exists():
    WEB = Path(sys.prefix) / "web"
DB = Path(CFG.db_path).resolve()

broker = None
live_state = None


def _public_row(row):
    return {
        key: value for key, value in row.items()
        if key not in {"raw_response", "raw_intent", "details"}
    }


def _loopback(host):
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_binding(host, token):
    if not _loopback(host) and (not token or len(token) < 32):
        raise RuntimeError(
            "Remote dashboard binding requires DASHBOARD_TOKEN "
            "with at least 32 characters"
        )


def _cookie_value(token):
    """Cookie value derived from the token (the raw token never leaves)."""
    return hmac.new(
        token.encode(), b"onyx-dashboard-cookie-v1", hashlib.sha256
    ).hexdigest()


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # Do not log request targets, which may contain sensitive query strings.
        return

    def send_data(self, data, content_type, status=200):
        body = data if isinstance(data, bytes) else data.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _cookie_token(self):
        raw = self.headers.get("Cookie", "") or ""
        for part in raw.split(";"):
            part = part.strip()
            if part.startswith("dashboard_token="):
                return part.split("=", 1)[1].strip()
        return None

    def _authorized(self):
        if _loopback(self.server.server_address[0]):
            return True
        token = getattr(self.server, "dashboard_token", None)
        if not token:
            return False
        supplied = self.headers.get("Authorization", "")
        if hmac.compare_digest(supplied, f"Bearer {token}"):
            return True
        cookie = self._cookie_token()
        return bool(cookie) and hmac.compare_digest(
            cookie, _cookie_value(token)
        )

    def _send_token_login(self, token):
        cookie = (
            f"dashboard_token={_cookie_value(token)}; Path=/; "
            "Max-Age=2592000; HttpOnly; SameSite=Lax"
        )
        if self.headers.get("X-Forwarded-Proto", "") == "https":
            cookie += "; Secure"
        self.send_response(302)
        self.send_header("Location", "/")
        self.send_header("Set-Cookie", cookie)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _same_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        parsed = urlparse(origin)
        host = self.headers.get("Host", "")
        return parsed.scheme in {"http", "https"} and hmac.compare_digest(
            parsed.netloc.lower(), host.lower()
        )

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            server_token = getattr(self.server, "dashboard_token", None)
            supplied = parse_qs(parsed.query).get("token", [])
            if (
                server_token
                and supplied
                and hmac.compare_digest(supplied[0], server_token)
            ):
                self._send_token_login(server_token)
                return

        if not self._authorized():
            self.send_error(401, "Bearer authentication required")
            return

        path = parsed.path

        if path == "/api/state":
            try:
                if CFG.mode in {"LIVE", "DEMO"}:
                    live = live_state.live_snapshot()
                    account = live["account"]
                    if account is None:
                        account_view = None
                    else:
                        account_view = {
                            "equity": account["equity"],
                            "available_cash": account["available_margin"],
                            "cash": account["available_margin"],
                            "gross_exposure": sum(
                                abs(float(position["quantity"])
                                    * float(position["mark_price"] or position["entry_price"]))
                                for position in live["positions"]
                            ),
                            "available_margin": account["available_margin"],
                            "reserved_margin": sum(
                                float(position["initial_margin"])
                                for position in live["positions"]
                            ),
                            "realised_pnl": account["realized_pnl"],
                            "unrealised_pnl": account["unrealized_pnl"],
                            "open_positions": [
                                {
                                    "symbol": position["symbol"],
                                    "side": (
                                        "long"
                                        if position["position_side"] == "LONG"
                                        else "short"
                                    ),
                                    "quantity": position["quantity"],
                                    "entry_price": position["entry_price"],
                                    "mark_price": position["mark_price"],
                                    "unrealised_pnl": position["unrealized_pnl"],
                                    "leverage": position["leverage"],
                                }
                                for position in live["positions"]
                            ],
                            "position_count": len(live["positions"]),
                        }
                    state = {
                        "account": account_view,
                        "trades": [_public_row(row) for row in live["executions"]],
                        "executions": [_public_row(row) for row in live["executions"]],
                        "open_orders": [_public_row(row) for row in live["open_orders"]],
                        "income": live["income"],
                        "performance": live["performance"],
                        "positions": [_public_row(row) for row in live["positions"]],
                        "protections": [_public_row(row) for row in live["protections"]],
                        "events": [_public_row(row) for row in live["audit_events"]],
                        "operating_state": live_state.operating_state(),
                        "health": live_state.engine_health(),
                        "mode": CFG.mode,
                        "live_trading_enabled": bool(
                            CFG.live_trading_enabled
                            if CFG.mode == "LIVE"
                            else CFG.demo_trading_enabled
                            if CFG.mode == "DEMO"
                            else False
                        ),
                    }
                else:
                    state = {
                        "account": broker.snapshot(),
                        "trades": broker.history(50),
                        "events": broker.recent_events(50),
                        "open_orders": [],
                        "positions": [],
                        "operating_state": broker.operating_state(),
                        "health": {
                            **broker.engine_health(),
                            "exchange": "public_market_data_only",
                        },
                        "mode": "PAPER",
                        "live_trading_enabled": False,
                    }
                self.send_data(
                    json.dumps(state, default=str),
                    "application/json; charset=utf-8",
                )
            except (sqlite3.Error, ValueError, TypeError):
                body = json.dumps({"error": "dashboard state unavailable"}).encode()
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.end_headers()
                self.wfile.write(body)
            return

        if path in ("/", "/index.html"):
            file = WEB / "index.html"
            if file.exists():
                self.send_data(file.read_bytes(), "text/html; charset=utf-8")
            else:
                self.send_error(404, "Dashboard frontend not found")
            return

        self.send_error(404)

    def do_POST(self):
        if not self._authorized():
            self.send_error(401, "Bearer authentication required")
            return
        if not self._same_origin():
            self.send_error(403, "Same-origin request required")
            return
        if urlparse(self.path).path != "/api/control":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 128:
                raise ValueError("invalid request size")
            if self.headers.get_content_type() != "application/json":
                raise ValueError("application/json required")
            payload = json.loads(self.rfile.read(length))
            action = payload.get("action") if isinstance(payload, dict) else None
            desired_state = {
                "start": "RUNNING",
                "stop": "STOPPED",
            }.get(action)
            if desired_state is None:
                raise ValueError("action must be start or stop")
            if CFG.mode in {"LIVE", "DEMO"}:
                state = live_state.request_operating_state(desired_state)
            else:
                state = broker.request_operating_state(desired_state)
        except (ValueError, TypeError, json.JSONDecodeError):
            body = json.dumps({"error": "invalid control request"})
            self.send_data(body, "application/json; charset=utf-8", status=400)
            return
        except sqlite3.Error:
            body = json.dumps({"error": "operating state unavailable"})
            self.send_data(body, "application/json; charset=utf-8", status=500)
            return
        except RuntimeError as exc:
            body = json.dumps({"error": str(exc)})
            self.send_data(body, "application/json; charset=utf-8", status=409)
            return

        self.send_data(
            json.dumps({"operating_state": state}),
            "application/json; charset=utf-8",
            status=202,
        )


def create_server(host=None, port=8765, token=None):
    global broker, live_state
    host = host or os.getenv("DASHBOARD_HOST", "127.0.0.1")
    if port == 8765:
        try:
            port = int(os.getenv("DASHBOARD_PORT") or port)
        except ValueError as exc:
            raise RuntimeError("DASHBOARD_PORT must be an integer") from exc
    token = os.getenv("DASHBOARD_TOKEN") if token is None else token
    validate_binding(host, token)
    if CFG.mode in {"LIVE", "DEMO"}:
        if live_state is None:
            live_state = ExchangeStateStore(str(DB))
    elif broker is None:
        broker = PaperBroker(db_path=str(DB), starting_cash=CFG.starting_cash_usd)
    server = ThreadingHTTPServer((host, port), DashboardHandler)
    server.dashboard_token = token
    return server


if __name__ == "__main__":
    server = create_server()
    print(f"ONYX dashboard listening on {server.server_address[0]}:{server.server_address[1]}")
    print("Database:", DB)
    server.serve_forever()
