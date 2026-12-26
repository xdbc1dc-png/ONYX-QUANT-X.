import math
import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Config:
    mode: str = field(default_factory=lambda: os.getenv("TRADING_MODE", "paper").lower())
    starting_cash_usd: float = field(
        default_factory=lambda: float(os.getenv("PAPER_START_USD", "100"))
    )
    symbols: tuple = field(default_factory=lambda: tuple(
        symbol.strip()
        for symbol in os.getenv("SYMBOLS", "").split(",")
        if symbol.strip()
    ))
    db_path: str = field(
        default_factory=lambda: os.getenv("PAPER_DB_PATH", "data/onyx.db")
    )
    scan_interval: float = field(
        default_factory=lambda: float(os.getenv("SCAN_INTERVAL_SECONDS", "30"))
    )
    cooldown_seconds: float = field(
        default_factory=lambda: float(os.getenv("PAPER_COOLDOWN_SECONDS", "300"))
    )
    live_trading_enabled: bool = field(
        default_factory=lambda:
        os.getenv("LIVE_TRADING_ENABLED", "false").lower() == "true"
    )
    bingx_demo_mode: bool = field(
        default_factory=lambda:
        os.getenv("BINGX_DEMO_MODE", "true").lower() == "true"
    )

    def validate(self):
        if self.mode not in {"paper", "live"}:
            raise RuntimeError("TRADING_MODE must be paper or live.")
        if self.mode == "live":
            if not self.live_trading_enabled:
                raise RuntimeError("Live trading is disabled.")
            if not self.bingx_demo_mode:
                raise RuntimeError(
                    "Live trading must remain in the verified demo environment "
                    "until separate production authorization is granted."
                )
        if not math.isfinite(self.starting_cash_usd) or self.starting_cash_usd <= 0:
            raise ValueError("PAPER_START_USD must be positive and finite")
        if not math.isfinite(self.scan_interval) or self.scan_interval < 5:
            raise ValueError("Scan interval must be at least 5 seconds")
        if not math.isfinite(self.cooldown_seconds) or self.cooldown_seconds < 0:
            raise ValueError("Cooldown must be non-negative")
        if not self.db_path:
            raise ValueError("PAPER_DB_PATH is required")
        return self

CFG = Config().validate()
