import argparse
import json

from .config import CFG
from .engine import PaperTradingEngine


def main():
    parser = argparse.ArgumentParser(description="ONYX QUANT-X paper trading engine")
    parser.add_argument("--venue", choices=["coinbase", "bingx"], default="bingx")
    parser.add_argument("--symbols", default=",".join(CFG.symbols))
    parser.add_argument("--once", action="store_true", help="Run one scan and exit")
    parser.add_argument("--interval", type=float, default=CFG.scan_interval)
    args = parser.parse_args()

    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    engine = PaperTradingEngine(args.venue, symbols)

    if args.once:
        print(json.dumps(engine.run_once(), indent=2, default=str))
    else:
        engine.run_forever(args.interval)


if __name__ == "__main__":
    main()
