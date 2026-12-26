import unittest

from onyx_quantx.config import Config


class ConfigTests(unittest.TestCase):
    def test_live_production_is_default_but_explicit_paper_remains_available(self):
        config = Config().validate()
        self.assertEqual(config.mode, "LIVE")
        self.assertFalse(config.bingx_demo_mode)
        self.assertTrue(config.live_trading_enabled)
        self.assertEqual(
            config.bingx_base_url, "https://open-api.bingx.com"
        )
        self.assertEqual(Config(mode="paper").validate().mode, "paper")

    def test_live_mode_rejects_demo_and_disabled_live_configuration(self):
        with self.assertRaisesRegex(RuntimeError, "cannot use BingX demo"):
            Config(mode="LIVE", bingx_demo_mode=True).validate()
        with self.assertRaisesRegex(RuntimeError, "disabled"):
            Config(mode="LIVE", live_trading_enabled=False).validate()

    def test_invalid_scan_interval_is_rejected(self):
        with self.assertRaises(ValueError):
            Config(scan_interval=1).validate()

    def test_empty_symbol_allowlist_uses_dynamic_exchange_universe(self):
        self.assertEqual(Config(symbols=()).validate().symbols, ())


if __name__ == "__main__":
    unittest.main()
