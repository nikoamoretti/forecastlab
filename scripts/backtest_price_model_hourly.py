#!/usr/bin/env python3
"""Backtest the price-math model on decided crypto questions at the exact forecast hour.

The first backtest (scripts/backtest_price_model.py, 2026-11-05) read the last DAILY close before the
forecast day, so its spot price could be a day and a half old. This one reads Coinbase HOURLY candles:

* spot = close of the last hour that ended before the moment of the forecast;
* volatility = hourly log returns over the 30 days (and, as a second variant, 7 days) before that hour;
* the horizon runs to the moment the question is settled: noon New York time on the day for
  "above / below on <date>" questions, and the end of the window (midnight New York) for "reach / dip" ones;
* window highs and lows seen before the forecast count ("already touched" is yes).

Every probability is computed twice: at the moment Claude forecast, and at the moment the market's price
was captured (so the comparison with the market uses the same information time). No prediction-market
price is an input; the market's Brier score is printed for comparison only, as totals.

Decided questions only. Prints totals only. Standard library only. The pricing itself is forecastlab.price_model.hourly_probability, the function the
daily run's `prices` step uses (scripts/live_prices.py).

    python scripts/backtest_price_model_hourly.py [--out artifacts/replay]
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "forecasting"))
sys.path.insert(0, str(ROOT / "scripts"))

import replay  # noqa: E402
from live_prices import COINBASE, fetch_hourly  # noqa: E402

from forecastlab.price_model import CRYPTO, ParsedQuestion, hourly_probability, parse_question  # noqa: E402

CLIP = (0.02, 0.98)
OWN_CALL_FROM = date(2026, 11, 23)


def probability(q: ParsedQuestion, bars: dict, at: datetime, vol_days: int) -> dict | None:
    found = hourly_probability(q, bars, at, vol_days)
    if found is None:
        return None
    spot_at = datetime.strptime(found["spot_at"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=UTC)
    return {**found, "p": found["probability"], "spot_age_h": round((at - spot_at).total_seconds() / 3600, 2),
            "already": found["already_touched"]}


def brier(pairs: list[tuple[float, int]]) -> float:
    return sum((p - o) ** 2 for p, o in pairs) / len(pairs)


def report(label: str, rows: list[dict]) -> str:
    if not rows:
        return f"{label:34s} n=  0"
    n = len(rows)
    clip = lambda p: min(max(p, CLIP[0]), CLIP[1])  # noqa: E731
    line = (f"{label:34s} n={n:3d}  model@claude-time {brier([(clip(r['p30']), r['outcome']) for r in rows]):.3f}"
            f"  (7-day vol {brier([(clip(r['p7']), r['outcome']) for r in rows]):.3f})"
            f"  claude {brier([(r['claude'], r['outcome']) for r in rows]):.3f}"
            f"  blend {brier([((clip(r['p30']) + r['claude']) / 2, r['outcome']) for r in rows]):.3f}")
    priced = [r for r in rows if r.get("market") is not None and r.get("p30_mkt") is not None]
    if priced:
        line += (f"  | priced n={len(priced)}: model@market-time {brier([(clip(r['p30_mkt']), r['outcome']) for r in priced]):.3f}"
                 f" market {brier([(r['market'], r['outcome']) for r in priced]):.3f}"
                 f" claude {brier([(r['claude'], r['outcome']) for r in priced]):.3f}")
    return line


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "artifacts" / "replay"))
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    track = json.loads(replay.TRACK.read_text())
    made: dict[str, dict[str, str]] = {}
    for q in track["questions"]:
        for f in q.get("forecasts") or []:
            if f.get("made_at"):
                made.setdefault(q["id"], {}).setdefault(f["method"], f["made_at"])

    todo = []
    for r in replay.load_questions():
        if r["claude"] is None or not r["forecast_day"]:
            continue
        pq = parse_question(r["title"], r["detail"], date.fromisoformat(r["forecast_day"]))
        when = made.get(r["id"], {}).get(replay.CLAUDE)
        if pq is None or pq.calendar != CRYPTO or pq.asset not in COINBASE or not when:
            continue
        mkt_when = next((made[r["id"]][m] for m in replay.MARKET_METHODS if m in made.get(r["id"], {})), None)
        todo.append((r, pq, datetime.fromisoformat(when.replace("Z", "+00:00")),
                     datetime.fromisoformat(mkt_when.replace("Z", "+00:00")) if mkt_when else None))
    print(f"crypto price questions parsed: {len(todo)}", flush=True)
    if not todo:
        return 1

    first = min(min(t for t in (c, m) if t) for _r, _q, c, m in todo) - timedelta(days=32)
    last = max(max(t for t in (c, m) if t) for _r, _q, c, m in todo) + timedelta(hours=1)  # nothing after a forecast is used
    history = {}
    for asset in sorted({pq.asset for _r, pq, _c, _m in todo}):
        history[asset] = fetch_hourly(COINBASE[asset], first, last)
        print(f"{asset}: {len(history[asset])} hourly candles", flush=True)

    rows, probs, skipped = [], {}, 0
    for r, pq, claude_at, market_at in todo:
        a30 = probability(pq, history[pq.asset], claude_at, 30)
        a7 = probability(pq, history[pq.asset], claude_at, 7)
        m30 = probability(pq, history[pq.asset], market_at, 30) if market_at else None
        if not a30 or not a7:
            skipped += 1
            continue
        rows.append({"id": r["id"], "kind": pq.kind, "asset": pq.asset, "forecast_day": r["forecast_day"],
                     "outcome": r["outcome"], "claude": r["claude"], "market": r["market"],
                     "p30": a30["p"], "p7": a7["p"], "p30_mkt": m30["p"] if m30 else None,
                     "spot_age_h": a30["spot_age_h"], "daily_vol": a30["daily_vol"], "already": a30.get("already", False)})
        probs[r["id"]] = min(max(a30["p"], CLIP[0]), CLIP[1])
    print(f"priced {len(rows)}, skipped {skipped} (no candles near the forecast time)")
    print(f"mean spot age at Claude's forecast: {sum(x['spot_age_h'] for x in rows) / len(rows):.2f} h")

    lines = [report("all crypto price questions", rows),
             report("  first forecast before Nov 23", [x for x in rows if x["forecast_day"] < OWN_CALL_FROM.isoformat()]),
             report("  first forecast Nov 23 or later", [x for x in rows if x["forecast_day"] >= OWN_CALL_FROM.isoformat()])]
    for kind in sorted({x["kind"] for x in rows}):
        lines.append(report(f"  kind {kind}", [x for x in rows if x["kind"] == kind]))
    for asset in sorted({x["asset"] for x in rows}):
        lines.append(report(f"  asset {asset}", [x for x in rows if x["asset"] == asset]))
    big = [x for x in rows if x["market"] is not None and abs(x["claude"] - x["market"]) >= 0.2]
    lines.append(report("  Claude 20+ points from the market", big))
    print("\n".join(lines))
    (out / "price_model_v2_hourly.json").write_text(json.dumps(probs, indent=1, sort_keys=True) + "\n")
    (out / "price_model_v2_hourly_summary.txt").write_text("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
