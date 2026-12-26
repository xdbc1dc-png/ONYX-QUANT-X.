"""BingX market/private WebSocket lifecycle."""
from __future__ import annotations

import gzip
import json
import threading
import time
from collections.abc import Callable
from typing import Any

from .bingx_client import BingXClient, redact_credentials
from .exchange_state import ExchangeStateStore

MARKET_WS_URL = "wss://open-api-swap.bingx.com/swap-market"
PRIVATE_WS_URL = MARKET_WS_URL


class BingXStream:
    def __init__(self, client: BingXClient, state: ExchangeStateStore):
        self.client = client
        self.state = state
        self.listen_key = None
        self._socket: Any = None
        self._stop = threading.Event()

    def create_private_stream(self):
        self.listen_key = self.client.create_listen_key()
        return f"{PRIVATE_WS_URL}?listenKey={self.listen_key}"

    def renew_listen_key(self):
        if not self.listen_key:
            raise RuntimeError("listen key has not been created")
        self.client.keep_listen_key_alive(self.listen_key)

    def close_private_stream(self):
        self._stop.set()
        if self.listen_key:
            self.client.delete_listen_key(self.listen_key)
            self.listen_key = None
        if self._socket is not None:
            self._socket.close()

    def decode_message(self, raw):
        if isinstance(raw, bytes):
            try:
                raw = gzip.decompress(raw)
            except (gzip.BadGzipFile, OSError):
                pass
            raw = raw.decode("utf-8")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("BingX WebSocket payload must be an object")
        return payload

    def record_event(self, payload):
        payload = redact_credentials(
            payload, self.client.api_key, self.client.api_secret
        )
        if isinstance(payload.get("data"), dict):
            event = payload["data"]
        else:
            event = payload
        if isinstance(event, dict) and isinstance(event.get("e"), str):
            self.state.record_websocket_event(event)

    def run_forever(
        self,
        on_market_message: Callable[[dict], None] | None = None,
        on_private_message: Callable[[dict], None] | None = None,
    ):
        try:
            import websocket
        except ImportError as exc:
            raise RuntimeError("websocket-client is required for BingX streams") from exc

        websocket.enableTrace(False)
        listen_key = self.create_private_stream()

        def open(socket):
            socket.send(json.dumps({
                "id": f"onyx-{int(time.time() * 1000)}",
                "reqType": "sub",
                "dataType": "account",
            }))

        def private_message(socket, raw):
            del socket
            payload = redact_credentials(
                self.decode_message(raw), self.client.api_key, self.client.api_secret
            )
            self.record_event(payload)
            if on_private_message:
                on_private_message(payload)

        while not self._stop.is_set():
            try:
                self._socket = websocket.WebSocketApp(
                    listen_key,
                    on_open=open,
                    on_message=private_message,
                )
                self._socket.run_forever(
                    ping_interval=20,
                    ping_timeout=10,
                )
            except Exception:
                self._socket = None
            if self._stop.is_set():
                break
            try:
                listen_key = self.create_private_stream()
            except Exception:
                time.sleep(5)
                continue
            try:
                self.renew_listen_key()
            except Exception:
                print(
                    json.dumps({
                        "status": "LISTEN_KEY_RENEW_FAILED",
                    }),
                    flush=True,
                )
            time.sleep(30)
