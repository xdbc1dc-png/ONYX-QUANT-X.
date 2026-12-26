import unittest

from onyx_quantx.config import Config


class ConfigTests(unittest.TestCase):
    def test_only_paper_mode_is_allowed(self):
        with self.assertRaises(RuntimeError):
            Config(mode="live").validate()
        self.assertEqual(Config(mode="paper").validate().mode, "paper")

    def test_invalid_scan_interval_is_rejected(self):
        with self.assertRaises(ValueError):
            Config(scan_interval=1).validate()

    def test_empty_symbol_allowlist_uses_dynamic_exchange_universe(self):
        self.assertEqual(Config(symbols=()).validate().symbols, ())


if __name__ == "__main__":
    unittest.main()
