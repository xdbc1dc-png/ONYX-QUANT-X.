import unittest
from types import SimpleNamespace

from onyx_quantx.dashboard import DashboardHandler, validate_binding


class DashboardSecurityTests(unittest.TestCase):
    def test_loopback_binding_needs_no_remote_token(self):
        validate_binding("127.0.0.1", None)
        validate_binding("localhost", None)

    def test_remote_binding_requires_long_token(self):
        with self.assertRaises(RuntimeError):
            validate_binding("0.0.0.0", None)
        with self.assertRaises(RuntimeError):
            validate_binding("0.0.0.0", "too-short")
        validate_binding("0.0.0.0", "a" * 32)

    def test_remote_requests_require_bearer_token(self):
        handler = object.__new__(DashboardHandler)
        handler.server = SimpleNamespace(
            server_address=("0.0.0.0", 8765),
            dashboard_token="s" * 40,
        )
        handler.headers = {"Authorization": "Bearer " + "s" * 40}
        self.assertTrue(handler._authorized())
        handler.headers = {"Authorization": "Bearer wrong"}
        self.assertFalse(handler._authorized())
        handler.headers = {}
        self.assertFalse(handler._authorized())


if __name__ == "__main__":
    unittest.main()
