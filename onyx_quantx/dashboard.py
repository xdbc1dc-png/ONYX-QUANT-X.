import hmac
import json
import ipaddress
import os
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from onyx_quantx.config import CFG
from onyx_quantx.paper import PaperBroker

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
if not WEB.exists():
    WEB = Path(sys.prefix) / "web"
DB = Path(CFG.db_path).resolve()

broker = None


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


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print("[dashboard]", fmt % args)

    def send_data(self, data, content_type):
        body = data if isinstance(data, bytes) else data.encode()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self):
        if _loopback(self.server.server_address[0]):
            return True
        token = getattr(self.server, "dashboard_token", None)
        supplied = self.headers.get("Authorization", "")
        expected = f"Bearer {token}" if token else ""
        return bool(expected) and hmac.compare_digest(supplied, expected)

    def do_GET(self):
        if not self._authorized():
            self.send_error(401, "Bearer authentication required")
            return

        path = urlparse(self.path).path

        if path == "/api/state":
            try:
                state = {
                    "account": broker.snapshot(),
                    "trades": broker.history(50),
                    "events": broker.recent_events(50),
                    "health": {
                        "engine": "not_observed",
                        "market_data": "not_observed",
                        "exchange": "not_observed",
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


def create_server(host=None, port=8765, token=None):
    global broker
    host = host or os.getenv("DASHBOARD_HOST", "127.0.0.1")
    token = os.getenv("DASHBOARD_TOKEN") if token is None else token
    validate_binding(host, token)
    if broker is None:
        broker = PaperBroker(db_path=str(DB), starting_cash=CFG.starting_cash_usd)
    server = ThreadingHTTPServer((host, port), DashboardHandler)
    server.dashboard_token = token
    return server


if __name__ == "__main__":
    server = create_server()
    print(f"ONYX dashboard listening on {server.server_address[0]}:{server.server_address[1]}")
    print("Database:", DB)
    server.serve_forever()
