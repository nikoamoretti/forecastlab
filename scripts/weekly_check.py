#!/usr/bin/env python3
"""Weekly check of the daily forecasts: what went wrong in the last seven days, and where each call rule stands.

  python scripts/weekly_check.py [--today YYYY-MM-DD] [--days 7]

It reads only committed files (``artifacts/prospective_markets_<day>/``, ``data/track_record.json`` and
``configs/research.json``), prints one line per problem under ``OFF`` and the state of each rule under ``Rules``,
and exits 1 when something is off, 0 when nothing is. What counts as off:

- a weekday with no market questions, or a day whose questions were prepared and never forecast;
- research done by the backup in Actions (``backup`` in research.json): the Mac job did not deliver;
- questions dropped because no page could be opened or for no recorded reason, or more than a quarter of a day dropped;
- a question forecast on research that quoted no page;
- fewer than ``FEW`` questions in the whole period;
- during the research model trial, a question the trial model should have researched that the main model did;
- a track record that was not rebuilt in the last two days;
- a call rule that has reached its test: the second look scoring worse than Claude's first forecast after
  ``RULE_BAR`` decided second-look calls, or better than it on ``RULE_BAR`` decided Tech questions (the two rules of
  2026-12-07 and 2026-12-22 in forecastlab_api.track_record), or both research models at ``TRIAL_BAR`` decided questions.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "forecasting"))
sys.path.insert(0, str(ROOT / "apps" / "api"))

from forecastlab.cursor_research import NO_QUOTES, SKIP_REASONS, Settings, Trial, load_settings  # noqa: E402
from forecastlab.research import RESEARCH_FILE  # noqa: E402
from forecastlab_api.track_record import (  # noqa: E402
    CLAUDE,
    RESEARCH_TRIAL_FROM,
    SECOND_LOOK,
    TECH_FIRST_FORECAST_FROM,
)

FEW = 30  # a week with fewer questions than this is reported
RULE_BAR = 20  # decided questions before a call rule is judged
TRIAL_BAR = 40  # decided questions per research model before the trial can be read
STALE_DAYS = 2


def _json(path: Path) -> Any:  # noqa: ANN401 -- whatever the file holds
    return json.loads(path.read_text()) if path.exists() else None


def _day(day: date) -> str:
    return f"{day:%a %b} {day.day}"


def day_problems(directory: Path, day: date, settings: Settings) -> tuple[list[str], int, int]:
    """(problems, questions prepared, questions forecast) for one day's market directory."""
    prepared = [q["id"] for q in (_json(directory / "questions.json") or {}).get("questions", [])]
    recorded = _json(directory / "forecasts.json")
    if recorded is None:
        return [f"{_day(day)}: {len(prepared)} questions were prepared and never forecast"], len(prepared), 0
    forecast = {q["id"] for q in recorded["questions"] if any(f["method"] in (CLAUDE, "codex_forecaster_v1") for f in q["forecasts"])}
    prepared = prepared or sorted(forecast)
    problems = []
    reasons = {s["id"]: s.get("reason", "") for s in recorded.get("skipped", [])}
    dropped = [qid for qid in prepared if qid not in forecast]
    unread = [qid for qid in dropped if reasons.get(qid, "") in ("", SKIP_REASONS[NO_QUOTES])]
    if unread:
        problems.append(f"{_day(day)}: {len(unread)} question(s) got no forecast because no page could be opened "
                        "or for no recorded reason")
    elif len(dropped) * 4 > len(prepared):
        problems.append(f"{_day(day)}: {len(dropped)} of {len(prepared)} questions got no forecast")
    research = _json(directory / RESEARCH_FILE)
    if research is None:
        return [*problems, f"{_day(day)}: forecasts were made with no research file"], len(prepared), len(forecast)
    sources = research.get("sources", {})
    bare = [qid for qid in forecast if not any(s.get("quotes") or (research.get("provider") == "codex" and s.get("url"))
                                             for s in sources.get(qid, []))]
    if bare:
        problems.append(f"{_day(day)}: {len(bare)} question(s) were forecast on research that opened no page")
    backup = set(research.get("backup", []))
    if backup:
        problems.append(f"{_day(day)}: the Mac did not research {len(backup)} of {len(prepared)} questions; "
                        "the backup in Actions did")
    if day >= RESEARCH_TRIAL_FROM and settings.trial_on(day):
        trial = Trial(lambda text: text, f"claude-{settings.trial_model}", settings.trial_one_in)
        missed = [qid for qid, who in research.get("researched_by", {}).items()
                  if trial.takes(qid) and who != trial.by and qid not in backup]
        if missed:
            problems.append(f"{_day(day)}: {len(missed)} question(s) meant for {trial.by} were researched by another model")
    return problems, len(prepared), len(forecast)


def _brier(question: dict[str, Any], method: str) -> float | None:
    found = next((f["probability"] for f in question["forecasts"] if f["method"] == method), None)
    return None if found is None else (found - question["outcome"]) ** 2


def _mean(values: list[float]) -> float:
    return sum(values) / len(values)


def tech_rule(questions: list[dict[str, Any]]) -> tuple[int, float, float] | None:
    """(decided Tech questions since the Tech rule with both forecasts, first forecast's Brier, second look's)."""
    since = f"{TECH_FIRST_FORECAST_FROM:%Y%m%d}"
    pairs = [(_brier(q, CLAUDE), _brier(q, SECOND_LOOK)) for q in questions
             if q["topic"] == "Tech" and q.get("outcome") is not None and q["source"][-8:] >= since]
    both = [(first, second) for first, second in pairs if first is not None and second is not None]
    return (len(both), _mean([f for f, _ in both]), _mean([s for _, s in both])) if both else None


def rule_lines(record: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(problems, status lines) for the call rules and the research model trial."""
    problems, lines = [], []
    look = record["summary"].get("second_look_check") or {}
    if look.get("questions"):
        lines.append(f"Second look as the call: {look['questions']} of {RULE_BAR} decided; second look {look['call']:.3f}, "
                     f"first forecast {look['claude']:.3f}, market {look['market']:.3f}")
        if look["questions"] >= RULE_BAR and look["call"] > look["claude"]:
            problems.append("Stop rule reached: the second look as the call scores worse than Claude's first forecast "
                            f"on {look['questions']} decided questions")
    tech = tech_rule(record["questions"])
    if tech:
        count, first, second = tech
        lines.append(f"Tech keeps the first forecast: {count} of {RULE_BAR} decided; first forecast {first:.3f}, "
                     f"second look {second:.3f}")
        if count >= RULE_BAR and second < first:
            problems.append(f"The Tech rule looks wrong: the second look beats the first forecast on {count} decided "
                            "Tech questions")
    models = record["summary"].get("research_models") or []
    for m in models:
        lines.append(f"Research by {m['model']}: {m['questions']} of {TRIAL_BAR} decided; Claude {m['claude']:.3f}, "
                     f"market {m['market']:.3f}")
    if len(models) > 1 and all(m["questions"] >= TRIAL_BAR for m in models):
        problems.append(f"The research model trial can be read: every model has {TRIAL_BAR} decided questions")
    return problems, lines


def check(root: Path, today: date, days: int = 7) -> tuple[list[str], list[str]]:
    """(problems, status lines) for the ``days`` days before ``today``."""
    settings = load_settings(root / "configs" / "research.json")
    problems, prepared, forecast, seen = [], 0, 0, 0
    for day in (today - timedelta(days=back) for back in range(days, 0, -1)):
        directory = root / "artifacts" / f"prospective_markets_{day:%Y%m%d}"
        if not directory.exists():
            if day.weekday() < 5:  # noqa: PLR2004 -- Monday to Friday
                problems.append(f"{_day(day)}: no market questions were prepared")
            continue
        found, asked, answered = day_problems(directory, day, settings)
        problems += found
        prepared, forecast, seen = prepared + asked, forecast + answered, seen + 1
    lines = [f"{seen} forecast days, {prepared} questions picked, {forecast} forecast"]
    if prepared < FEW:
        problems.append(f"Only {prepared} questions were picked in {days} days")
    record = _json(root / "data" / "track_record.json")
    built = date.fromisoformat(record["generated_on"]) if record else None
    if built is None or (today - built).days > STALE_DAYS:
        problems.append(f"The track record was last rebuilt on {built or 'no date'}: the nightly scoring is not running")
    if record:
        found, status = rule_lines(record)
        problems, lines = problems + found, lines + status
    return problems, lines


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--today", type=date.fromisoformat, default=datetime.now(UTC).date())
    parser.add_argument("--days", type=int, default=7)
    args = parser.parse_args(argv)
    problems, lines = check(ROOT, args.today, args.days)
    print(f"Week to {args.today - timedelta(days=1)}: " + ("nothing is off" if not problems else f"OFF ({len(problems)})"))
    for problem in problems:
        print(f"- {problem}")
    print("Rules and totals:")
    for line in lines:
        print(f"- {line}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
