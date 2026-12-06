"""Read-only supply check: how many market questions each closing window and cap would give. Prints counts only."""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "forecasting"))
sys.path.insert(0, str(ROOT / "scripts"))

import market_questions as script  # noqa: E402
from forecastlab import market_questions as mq  # noqa: E402


def main() -> None:
    now = script.as_utc(script.utcnow())
    seen, held = script.known_ids(ROOT / "artifacts"), script.pending_questions(ROOT / "artifacts")
    print(f"sweep at {now.isoformat()}: {len(seen)} seen, {len(held)} pending")
    for max_days in (10, 21, 30, 45, 60):
        mq.MAX_DAYS = max_days
        for source, find in (("polymarket", mq.candidates), ("kalshi", mq.kalshi_candidates)):
            try:
                found = find(now, script.fetch_json)
            except Exception as exc:  # noqa: BLE001 - a diagnostic: show which source fails
                print(f"window 2-{max_days}d {source}: ERROR {type(exc).__name__}: {str(exc)[:160]}")
                continue
            fresh = [c for c in found if c["id"] not in seen]
            topics = Counter(c["topic"] for c in fresh)
            days = Counter(min(60, max(0, (mq._day(c) - now.date()).days)) // 10 * 10 for c in fresh if mq._day(c))
            floors = Counter("10k_up" if c["volume"] >= 10_000 else "under_10k" for c in fresh) if source == "polymarket" else {}
            print(f"window 2-{max_days}d {source}: candidates {len(found)}, not seen {len(fresh)}, by topic {dict(sorted(topics.items()))}, "
                  f"by days ahead (decade) {dict(sorted(days.items()))}, volume {dict(floors)}")
            if source != "polymarket":
                continue
            for topic_limit, daily_limit in ((4, 18), (8, 40), (20, 100)):
                mq.TOPIC_LIMIT = topic_limit
                picked = mq.select(found, seen, daily_limit, held)
                print(f"    caps topic {topic_limit} / day {daily_limit}: chosen {len(picked)} {dict(sorted(Counter(c['topic'] for c in picked).items()))}")
            mq.TOPIC_LIMIT = 4


if __name__ == "__main__":
    main()
