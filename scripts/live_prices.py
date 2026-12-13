#!/usr/bin/env python3
"""Read live crypto prices for a day's price questions and price them: the daily run's ``prices`` step.

    python scripts/live_prices.py run artifacts/prospective_markets_YYYYMMDD [...]

For each crypto price question ("Will the price of Bitcoin be above $52,000 on December 7?", "Will Solana dip to
$60 November 30-December 6?") it reads Coinbase hourly candles for the last 31 days and writes
``<dir>/live_prices.json``: the spot price and when it was read, the daily volatility, when the question settles
and the price-math probability (``forecastlab.price_model.hourly_probability``). The digest shows that line first.

Why (2026-12-13): since Nov 23 crypto price questions were most of Claude's gap to the market, because the research
quoted prices from search results, often missing or out of date. Priced this way at the forecast hour, 89 decided
crypto questions scored 0.157 (Brier) against Claude's 0.187 and the market's 0.154
(scripts/backtest_price_model_hourly.py). No prediction-market price is read here.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "forecasting"))

from forecastlab.cursor_research import tasks  # noqa: E402
from forecastlab.price_model import CRYPTO, hourly_probability, parse_question  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0 (forecastlab live prices)"}
COINBASE = {"BTC": "BTC-USD", "ETH": "ETH-USD", "SOL": "SOL-USD", "XRP": "XRP-USD"}
FILE = "live_prices.json"
Bars = dict[int, tuple[float, float, float]]


def _get(url: str, timeout: int = 60, tries: int = 4) -> bytes:
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return r.read()
        except Exception:  # noqa: BLE001
            if i == tries - 1:
                raise
            time.sleep(3 * (i + 1))
    raise AssertionError


def fetch_hourly(product: str, start: datetime, end: datetime) -> Bars:
    """{candle start (unix seconds): (low, high, close)}; Coinbase returns at most 300 candles per call."""
    bars: Bars = {}
    cur = start.replace(minute=0, second=0, microsecond=0)
    while cur < end:
        stop = min(cur + timedelta(hours=290), end)
        url = (f"https://api.exchange.coinbase.com/products/{product}/candles?granularity=3600"
               f"&start={cur.strftime('%Y-%m-%dT%H:%M:%SZ')}&end={stop.strftime('%Y-%m-%dT%H:%M:%SZ')}")
        for ts, low, high, _open, close, _volume in json.loads(_get(url)):
            bars[int(ts)] = (float(low), float(high), float(close))
        cur = stop
        time.sleep(0.4)
    return bars


def price_tasks(found: list[dict[str, str]], history: dict[str, Bars], now: datetime) -> tuple[dict, dict]:
    """(priced, skipped): one entry per crypto price question, keyed by question id."""
    priced: dict[str, dict] = {}
    skipped: dict[str, str] = {}
    for task in found:
        q = parse_question(task["question"], task.get("criteria", ""), now.date())
        if q is None or q.calendar != CRYPTO or q.asset not in COINBASE:
            continue
        result = hourly_probability(q, history.get(q.asset, {}), now)
        if result is None:
            skipped[task["id"]] = f"no recent {q.asset} candles"
            continue
        priced[task["id"]] = {"asset": q.asset, "kind": q.kind, "threshold": q.threshold,
                              "probability": round(result["probability"], 4),
                              **{k: result[k] for k in ("spot", "spot_at", "daily_vol", "settles_at", "already_touched")}}
    return priced, skipped


def run(directories: list[str], now: datetime | None = None, fetch=fetch_hourly) -> int:
    now = now or datetime.now(UTC)
    found = {name: tasks(ROOT / name) for name in directories}
    assets = set()
    for listed in found.values():
        for task in listed:
            q = parse_question(task["question"], task.get("criteria", ""), now.date())
            if q is not None and q.calendar == CRYPTO and q.asset in COINBASE:
                assets.add(q.asset)
    history: dict[str, Bars] = {}
    for asset in sorted(assets):
        try:
            history[asset] = fetch(COINBASE[asset], now - timedelta(days=31), now)
        except Exception as error:  # noqa: BLE001 -- one asset failing must not cost the others
            print(f"{asset}: Coinbase read failed ({type(error).__name__}); its questions keep the research price")
    for name in directories:
        priced, skipped = price_tasks(found[name], history, now)
        (ROOT / name / FILE).write_text(json.dumps(
            {"read_at": now.strftime("%Y-%m-%dT%H:%MZ"), "source": "Coinbase hourly candles",
             "method": "forecastlab.price_model.hourly_probability (30-day volatility)",
             "questions": priced, "skipped": skipped}, indent=2, sort_keys=True) + "\n")
        print(f"{name}: priced {len(priced)} crypto price questions" + (f", skipped {len(skipped)}" if skipped else ""))
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run").add_argument("dirs", nargs="+")
    args = parser.parse_args(argv)
    return run(args.dirs)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
