import unittest
from decimal import Decimal

from onyx_quantx.futures import (
    ContractSpec,
    account_equity,
    contract_quantity,
    initial_margin,
    liquidation_price,
    notional_value,
    realised_pnl,
    unrealised_pnl,
)


class FuturesCalculationTests(unittest.TestCase):
    def setUp(self):
        self.spec = ContractSpec.create(
            "BTC/USDT:USDT",
            contract_size="1",
            minimum_quantity="0.001",
            quantity_step="0.001",
            price_step="0.01",
            maintenance_margin_rate="0.005",
            taker_fee_rate="0.0004",
        )

    def test_contract_quantity_rounds_down_to_step(self):
        quantity = contract_quantity(self.spec, "123.456", "30000")
        self.assertEqual(quantity, Decimal("0.004"))

    def test_initial_margin_and_notional(self):
        quantity = Decimal("0.100")
        notional = notional_value(self.spec, quantity, "100")
        self.assertEqual(notional, Decimal(10))
        self.assertEqual(initial_margin(notional, "10"), Decimal(1))

    def test_long_and_short_unrealised_pnl(self):
        long_pnl = unrealised_pnl(
            self.spec, "long", "1", "100", "110"
        )
        short_pnl = unrealised_pnl(
            self.spec, "short", "1", "100", "90"
        )
        self.assertEqual(long_pnl, Decimal(10))
        self.assertEqual(short_pnl, Decimal(10))

    def test_realised_pnl_includes_fees_and_funding(self):
        pnl = realised_pnl(
            self.spec, "long", "1", "100", "110",
            entry_fee="0.04", exit_fee="0.044", funding="0.10",
        )
        self.assertEqual(pnl, Decimal("9.816"))

    def test_account_equity_does_not_confuse_margin_or_notional(self):
        equity = account_equity(
            "100", "10", "5", fees="1", funding="0.50"
        )
        self.assertEqual(equity, Decimal("113.5"))

    def test_liquidation_is_different_for_long_and_short(self):
        long_liquidation = liquidation_price(
            self.spec, "long", "100", "1",
            "5", "20", "10"
        )
        short_liquidation = liquidation_price(
            self.spec, "short", "100", "1",
            "5", "20", "10"
        )
        self.assertLess(long_liquidation, Decimal(100))
        self.assertGreater(short_liquidation, Decimal(100))

    def test_invalid_contract_spec_fails_closed(self):
        with self.assertRaises(ValueError):
            ContractSpec.create(
                "BTC/USDT:USDT",
                quantity_step="0",
            )


if __name__ == "__main__":
    unittest.main()
