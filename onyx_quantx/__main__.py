import argparse
import json
import sys

import pandas as pd

from .backtest import backtest
from .bingx_client import BingXCredentialsMissing
from .config import CFG
from .engine import LiveTradingEngine, PaperTradingEngine
from .strategies import momentum


def main():
    parser = argparse.ArgumentParser(description="ONYX QUANT-X trading engine")
    parser.add_argument("--venue", choices=["bingx"], default="bingx")
    parser.add_argument("--symbols", default=",".join(CFG.symbols))
    parser.add_argument("--once", action="store_true", help="Run one scan and exit")
    parser.add_argument(
        "--service",
        action="store_true",
        help="Run persistently and honor the dashboard's saved START/STOP state",
    )
    parser.add_argument("--interval", type=float, default=CFG.scan_interval)
    parser.add_argument("--backtest", metavar="CSV", help="Run a paper backtest on OHLCV CSV")
    args = parser.parse_args()

    if args.backtest:
        frame = pd.read_csv(args.backtest)
        report = backtest(frame, momentum)
        print(json.dumps(report, indent=2, default=str))
        return

    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    if CFG.mode in {"LIVE", "DEMO"}:
        try:
            engine = LiveTradingEngine(args.venue, symbols)
        except BingXCredentialsMissing:
            print(json.dumps({
                "mode": CFG.mode,
                "status": "AUTHENTICATION_BLOCKED",
                "phase": "configuration",
                "reason": "BingX credentials are missing",
            }), file=sys.stderr, flush=True)
            raise SystemExit(78) from None
    else:
        engine = PaperTradingEngine(args.venue, symbols)

    if args.once:
        print(json.dumps(engine.run_once(), indent=2, default=str))
    elif args.service:
        result = engine.run_forever(args.interval)
        if result is not None:
            raise SystemExit(result)
    else:
        parser.error("specify --once or --service")


if __name__ == "__main__":
    main()
