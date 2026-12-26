import unittest

from onyx_quantx.config import Config


class ConfigTests(unittest.TestCase):
    def test_startup_is_paper_safe_and_live_requires_explicit_configuration(self):
        config = Config().validate()
        self.assertEqual(config.mode, "PAPER")
        self.assertFalse(config.bingx_demo_mode)
        self.assertFalse(config.live_trading_enabled)
        paper = Config(mode="PAPER").validate()
        self.assertEqual(paper.mode, "PAPER")
        live = Config(
            mode="LIVE",
            live_trading_enabled=True,
            bingx_demo_mode=False,
            bingx_base_url="https://open-api.bingx.com",
        ).validate()
        self.assertEqual(live.mode, "LIVE")
        self.assertTrue(live.live_trading_enabled)
        self.assertEqual(
            live.bingx_base_url, "https://open-api.bingx.com"
        )

    def test_live_mode_rejects_demo_and_disabled_live_configuration(self):
        with self.assertRaisesRegex(RuntimeError, "cannot use BingX demo"):
            Config(mode="LIVE", bingx_demo_mode=True).validate()
        with self.assertRaisesRegex(RuntimeError, "disabled"):
            Config(mode="LIVE", live_trading_enabled=False).validate()

    def test_invalid_scan_interval_is_rejected(self):
        with self.assertRaises(ValueError):
            Config(scan_interval=1).validate()

    def test_demo_mode_requires_vst_and_separate_demo_enablement(self):
        demo = Config(
            mode="DEMO",
            bingx_demo_mode=True,
            demo_trading_enabled=True,
            live_trading_enabled=False,
            bingx_base_url="https://open-api-vst.bingx.com",
        ).validate()
        self.assertEqual(demo.mode, "DEMO")
        self.assertTrue(demo.demo_trading_enabled)
        with self.assertRaisesRegex(RuntimeError, "demo trading is disabled"):
            Config(
                mode="DEMO",
                bingx_demo_mode=True,
                demo_trading_enabled=False,
                bingx_base_url="https://open-api-vst.bingx.com",
            ).validate()
        with self.assertRaisesRegex(RuntimeError, "LIVE_TRADING_ENABLED"):
            Config(
                mode="DEMO",
                bingx_demo_mode=True,
                demo_trading_enabled=True,
                live_trading_enabled=True,
                bingx_base_url="https://open-api-vst.bingx.com",
            ).validate()

    def test_empty_symbol_allowlist_uses_dynamic_exchange_universe(self):
        self.assertEqual(Config(symbols=()).validate().symbols, ())


if __name__ == "__main__":
    unittest.main()
