from dataclasses import dataclass
import math
import os

@dataclass(frozen=True)
class Config:
    mode: str = os.getenv("TRADING_MODE", "paper").lower()
    starting_cash_usd: float = float(os.getenv("PAPER_START_USD", "100"))
    symbols: tuple = tuple(
        x.strip() for x in os.getenv(
            "SYMBOLS", "BTC/USDT,ETH/USDT"
        ).split(",") if x.strip()
    )
    db_path: str = os.getenv("PAPER_DB_PATH", "data/onyx.db")
    scan_interval: float = float(os.getenv("SCAN_INTERVAL_SECONDS", "30"))
    cooldown_seconds: float = float(os.getenv("PAPER_COOLDOWN_SECONDS", "300"))

    def validate(self):
        if self.mode != "paper":
            raise RuntimeError("Live trading is disabled.")
        if not math.isfinite(self.starting_cash_usd) or self.starting_cash_usd <= 0:
            raise ValueError("PAPER_START_USD must be positive and finite")
        if not self.symbols:
            raise ValueError("At least one trading symbol is required")
        if not math.isfinite(self.scan_interval) or self.scan_interval < 5:
            raise ValueError("Scan interval must be at least 5 seconds")
        if not math.isfinite(self.cooldown_seconds) or self.cooldown_seconds < 0:
            raise ValueError("Cooldown must be non-negative")
        if not self.db_path:
            raise ValueError("PAPER_DB_PATH is required")
        return self

CFG = Config().validate()
