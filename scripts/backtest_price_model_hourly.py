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

Decided questions only. Prints totals only. Standard library only.

    python scripts/backtest_price_model_hourly.py [--out artifacts/replay]
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "forecasting"))
sys.path.insert(0, str(ROOT / "scripts"))

import replay  # noqa: E402

from forecastlab.price_model import (  # noqa: E402
    ABOVE,
    CRYPTO,
    TOUCH_DOWN,
    TOUCH_UP,
    ParsedQuestion,
    barrier_hit_probability,
    parse_question,
    terminal_above_probability,
)

UA = {"User-Agent": "Mozilla/5.0 (forecastlab replay backtest)"}
COINBASE = {"BTC": "BTC-USD", "ETH": "ETH-USD", "SOL": "SOL-USD", "XRP": "XRP-USD"}
CLIP = (0.02, 0.98)
HOUR = 3600
OWN_CALL_FROM = date(2026, 11, 23)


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


def fetch_hourly(product: str, start: datetime, end: datetime) -> dict[int, tuple[float, float, float]]:
    """{hour start (unix seconds): (low, high, close)}; Coinbase returns at most 300 candles per call."""
    bars: dict[int, tuple[float, float, float]] = {}
    cur = start
    while cur < end:
        stop = min(cur + timedelta(hours=290), end)
        url = (f"https://api.exchange.coinbase.com/products/{product}/candles?granularity=3600"
               f"&start={cur.strftime('%Y-%m-%dT%H:%M:%SZ')}&end={stop.strftime('%Y-%m-%dT%H:%M:%SZ')}")
        for ts, low, high, _open, close, _vol in json.loads(_get(url)):
            bars[int(ts)] = (float(low), float(high), float(close))
        cur = stop
        time.sleep(0.4)
    return bars


def _first_sunday(year: int, month: int, nth: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(6 - d.weekday()) % 7)
    return d + timedelta(weeks=nth - 1)


def new_york_offset(day: date) -> int:
    """Hours New York is behind UTC on that day (4 in summer time, 5 in winter)."""
    return 4 if _first_sunday(day.year, 3, 2) <= day < _first_sunday(day.year, 11, 1) else 5


def ny(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC) + timedelta(hours=new_york_offset(day))


def _days(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds() / 86400


def daily_vol(closes: list[float]) -> float | None:
    r = [math.log(b / a) for a, b in zip(closes, closes[1:], strict=False) if a > 0 and b > 0]
    if len(r) < 48:
        return None
    mean = sum(r) / len(r)
    return math.sqrt(sum((x - mean) ** 2 for x in r) / (len(r) - 1)) * math.sqrt(24)


def probability(q: ParsedQuestion, bars: dict[int, tuple[float, float, float]], at: datetime, vol_days: int) -> dict | None:
    """Model probability with only candles that closed before `at`."""
    cutoff = int(at.timestamp()) - HOUR  # the candle starting here closes at `at`
    hours = sorted(t for t in bars if t <= cutoff)
    if not hours or cutoff - hours[-1] > 3 * HOUR:
        return None
    spot_t = datetime.fromtimestamp(hours[-1] + HOUR, UTC)
    spot = bars[hours[-1]][2]
    window = [bars[t][2] for t in hours if t > hours[-1] - vol_days * 24 * HOUR]
    sigma = daily_vol(window)
    if not sigma:
        return None
    out = {"spot": spot, "spot_age_h": round(_days(spot_t, at) * 24, 2), "daily_vol": round(sigma, 5)}
    if q.kind in (TOUCH_UP, TOUCH_DOWN):
        up = q.kind == TOUCH_UP
        opens, closes = ny(q.window_start, 0), ny(q.window_end, 23, 59) + timedelta(minutes=1)
        seen = [bars[t] for t in hours if t >= int(opens.timestamp())]
        if (up and any(h >= q.threshold for _l, h, _c in seen)) or (not up and any(lo <= q.threshold for lo, _h, _c in seen)):
            return {**out, "p": 1.0, "already": True}
        if spot_t >= opens:
            p = barrier_hit_probability(spot, q.threshold, sigma, max(_days(spot_t, closes), 1e-4), up)
        else:  # the window opens later: average the touch probability over the price at the opening
            t_gap, t_in = _days(spot_t, opens), max(_days(opens, closes), 1e-4)
            s = sigma * math.sqrt(t_gap)
            total = wsum = 0.0
            for i in range(-20, 21):
                z = i * 0.15
                w = math.exp(-0.5 * z * z)
                s0 = spot * math.exp(-0.5 * sigma * sigma * t_gap + s * z)
                total += w * barrier_hit_probability(s0, q.threshold, sigma, t_in, up)
                wsum += w
            p = total / wsum
        return {**out, "p": p}
    settle = ny(q.window_end, 12)
    above = terminal_above_probability(spot, q.threshold, sigma, max(_days(spot_t, settle), 1e-4))
    return {**out, "p": above if q.kind == ABOVE else 1.0 - above}


def normalize(title: str) -> str:
    t = re.sub(r"\bless than\b", "below", title, flags=re.I)
    return re.sub(r"\b(greater|more|higher) than\b", "above", t, flags=re.I)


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
        pq = parse_question(normalize(r["title"]), r["detail"], date.fromisoformat(r["forecast_day"]))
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
        history[asset] = fetch_hourly(COINBASE[asset], first.replace(minute=0, second=0, microsecond=0), last)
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
