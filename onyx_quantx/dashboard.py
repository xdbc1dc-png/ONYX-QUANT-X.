import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from onyx_quantx.config import CFG
from onyx_quantx.paper import PaperBroker

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
DB = Path(CFG.db_path)
if not DB.is_absolute():
    DB = ROOT / DB

broker = PaperBroker(db_path=str(DB), starting_cash=CFG.starting_cash_usd)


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

    def do_GET(self):
        path = urlparse(self.path).path

        if path == "/api/state":
            try:
                state = {
                    "account": broker.snapshot(),
                    "trades": broker.history(50),
                    "events": broker.recent_events(50),
                    "mode": "PAPER",
                    "live_trading_enabled": False,
                }
                self.send_data(
                    json.dumps(state, default=str),
                    "application/json; charset=utf-8",
                )
            except Exception as exc:
                body = json.dumps({"error": str(exc)}).encode()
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


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", 8765), DashboardHandler)
    print("ONYX dashboard listening on 127.0.0.1:8765")
    print("Database:", DB)
    server.serve_forever()
