import math
import os
from dataclasses import dataclass, field

from .bingx_client import PRODUCTION_BASE_URL, VST_BASE_URL


def _env_bool(name, default):
    value = os.getenv(name, default).strip().lower()
    if value not in {"true", "false"}:
        raise ValueError(f"{name} must be true or false")
    return value == "true"


@dataclass(frozen=True)
class Config:
    mode: str = field(
        default_factory=lambda: os.getenv("TRADING_MODE", "PAPER").strip().upper()
    )
    starting_cash_usd: float = field(
        default_factory=lambda: float(os.getenv("PAPER_START_USD", "100"))
    )
    symbols: tuple = field(default_factory=lambda: tuple(
        symbol.strip()
        for symbol in os.getenv("SYMBOLS", "").split(",")
        if symbol.strip()
    ))
    db_path: str = field(
        default_factory=lambda: os.getenv(
            "ONYX_DB_PATH", os.getenv("PAPER_DB_PATH", "data/onyx.db")
        )
    )
    scan_interval: float = field(
        default_factory=lambda: float(os.getenv("SCAN_INTERVAL_SECONDS", "30"))
    )
    cooldown_seconds: float = field(
        default_factory=lambda: float(os.getenv("PAPER_COOLDOWN_SECONDS", "300"))
    )
    live_trading_enabled: bool = field(
        default_factory=lambda: _env_bool("LIVE_TRADING_ENABLED", "false")
    )
    demo_trading_enabled: bool = field(
        default_factory=lambda: _env_bool("DEMO_TRADING_ENABLED", "false")
    )
    bingx_demo_mode: bool = field(
        default_factory=lambda: _env_bool("BINGX_DEMO_MODE", "false")
    )
    bingx_base_url: str = field(
        default_factory=lambda: os.getenv(
            "BINGX_BASE_URL", PRODUCTION_BASE_URL
        ).strip()
    )
    live_leverage: int = field(
        default_factory=lambda: int(os.getenv("LIVE_LEVERAGE", "5"))
    )
    live_margin_mode: str = field(
        default_factory=lambda: os.getenv(
            "LIVE_MARGIN_MODE", "ISOLATED"
        ).strip().upper()
    )

    def validate(self):
        mode = self.mode.strip().upper()
        if mode not in {"PAPER", "DEMO", "LIVE"}:
            raise RuntimeError("TRADING_MODE must be LIVE, DEMO or PAPER.")
        if mode == "DEMO":
            if not self.bingx_demo_mode:
                raise RuntimeError("DEMO mode requires BINGX_DEMO_MODE=true.")
            if not self.demo_trading_enabled:
                raise RuntimeError("BingX demo trading is disabled.")
            if self.live_trading_enabled:
                raise RuntimeError("LIVE_TRADING_ENABLED must be false in DEMO mode.")
            if self.bingx_base_url != VST_BASE_URL:
                raise RuntimeError(
                    "DEMO mode requires BINGX_BASE_URL=https://open-api-vst.bingx.com"
                )
        if mode == "LIVE":
            if self.bingx_demo_mode:
                raise RuntimeError("Live trading cannot use BingX demo mode.")
            if not self.live_trading_enabled:
                raise RuntimeError("Live trading is disabled.")
            if self.bingx_base_url != PRODUCTION_BASE_URL:
                raise RuntimeError(
                    "LIVE mode requires BINGX_BASE_URL=https://open-api.bingx.com"
                )
            if isinstance(self.live_leverage, bool) or not 1 <= self.live_leverage <= 125:
                raise ValueError("LIVE_LEVERAGE must be between 1 and 125")
            if self.live_margin_mode not in {"CROSSED", "ISOLATED"}:
                raise ValueError("LIVE_MARGIN_MODE must be CROSSED or ISOLATED")
        if (
            mode == "PAPER"
            and (
                not math.isfinite(self.starting_cash_usd)
                or self.starting_cash_usd <= 0
            )
        ):
            raise ValueError("PAPER_START_USD must be positive and finite")
        if not math.isfinite(self.scan_interval) or self.scan_interval < 5:
            raise ValueError("Scan interval must be at least 5 seconds")
        if not math.isfinite(self.cooldown_seconds) or self.cooldown_seconds < 0:
            raise ValueError("Cooldown must be non-negative")
        if not self.db_path:
            raise ValueError("ONYX_DB_PATH is required")
        return self

    @property
    def live_credentials_configured(self):
        return bool(
            os.getenv("BINGX_API_KEY", "").strip()
            and os.getenv("BINGX_API_SECRET", "").strip()
        )


CFG = Config().validate()
