from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from forecastlab import cursor_research as cr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import weekly_check  # noqa: E402

CLAUDE, LOOK = "claude_code_forecaster_v1", "claude_second_look_v1"
TODAY = date(2026, 12, 28)  # a Monday: the week checked is Dec 21 to Dec 27
WEEKDAYS = ("20261221", "20261222", "20261223", "20261224", "20261225")


def write_day(root: Path, day: str, ids: list[str], *, forecast: list[str] | None = None, skipped: dict[str, str] | None = None,
              research: dict[str, Any] | None = None) -> Path:
    """A market directory with ``ids`` prepared, ``forecast`` of them forecast by Claude, and a research file."""
    directory = root / "artifacts" / f"prospective_markets_{day}"
    directory.mkdir(parents=True)
    (directory / "questions.json").write_text(json.dumps({"questions": [{"id": qid} for qid in ids]}))
    done = ids if forecast is None else forecast
    (directory / "forecasts.json").write_text(json.dumps({
        "questions": [{"id": qid, "forecasts": [{"method": CLAUDE, "probability": 0.5}] if qid in done else []} for qid in ids],
        "skipped": [{"id": qid, "reason": reason} for qid, reason in (skipped or {}).items()]}))
    quoted = {"sources": {qid: [{"quotes": ["a quote"]}] for qid in ids}, "researched_by": dict.fromkeys(ids, "claude-haiku")}
    (directory / "research.json").write_text(json.dumps({**quoted, **(research or {})}))
    return directory


def good_week(root: Path, record: dict[str, Any] | None = None, trial: dict[str, Any] | None = None) -> Path:
    """A root with five full weekdays, a fresh track record and no model trial unless one is given."""
    for day in WEEKDAYS:
        write_day(root, day, [f"{day}-{n}" for n in range(10)])
    (root / "data").mkdir()
    built = {"generated_on": "2026-12-27", "questions": [], "summary": {}}
    (root / "data" / "track_record.json").write_text(json.dumps({**built, **(record or {})}))
    config = {k: v for k, v in json.loads((ROOT / cr.CONFIG_FILE).read_text()).items() if k != "trial"}
    (root / "configs").mkdir()
    (root / "configs" / "research.json").write_text(json.dumps({**config, **({"provider":"claude", "model":"haiku", "trial": trial} if trial else {})}))
    return root


def replace_day(root: Path, day: str, ids: list[str], **kwargs: Any) -> None:  # noqa: ANN401 -- write_day's own arguments
    directory = root / "artifacts" / f"prospective_markets_{day}"
    for path in directory.iterdir():
        path.unlink()
    directory.rmdir()
    write_day(root, day, ids, **kwargs)


def test_a_week_where_every_day_ran_and_no_rule_is_due_has_nothing_off(tmp_path: Path) -> None:
    problems, lines = weekly_check.check(good_week(tmp_path), TODAY)
    assert problems == [] and lines == ["5 forecast days, 50 questions picked, 50 forecast"]


def test_a_missing_weekday_an_unforecast_day_and_a_stale_track_record_are_off(tmp_path: Path) -> None:
    root = good_week(tmp_path, {"generated_on": "2026-12-24"})
    replace_day(root, "20261222", ["a", "b"])
    (root / "artifacts" / "prospective_markets_20261222" / "forecasts.json").unlink()
    for path in (root / "artifacts" / "prospective_markets_20261223").iterdir():
        path.unlink()
    (root / "artifacts" / "prospective_markets_20261223").rmdir()
    problems, _ = weekly_check.check(root, TODAY)
    assert problems == ["Tue Dec 22: 2 questions were prepared and never forecast", "Wed Dec 23: no market questions were prepared",
                        "The track record was last rebuilt on 2026-12-24: the nightly scoring is not running"]
    # A missing Saturday or Sunday is not a problem: only the three above are reported.


def test_backup_research_dropped_questions_and_unquoted_research_are_off(tmp_path: Path) -> None:
    root = good_week(tmp_path)
    ids = [f"q{n}" for n in range(8)]
    replace_day(root, "20261221", ids, research={"backup": ["q0", "q1", "q2"]})
    replace_day(root, "20261222", ids, forecast=ids[2:], skipped={"q0": "research opened no page", "q1": "no live tally for a count/total question"})
    replace_day(root, "20261223", ids, forecast=ids[3:], skipped=dict.fromkeys(ids[:3], "no live tally for a count/total question"))
    replace_day(root, "20261224", ids, forecast=ids[1:], skipped={"q0": "no live tally for a count/total question"})
    # q0's research quoted nothing and q7 has no research entry at all: both were forecast on no opened page.
    replace_day(root, "20261225", ids, research={"sources": {"q0": [{"quotes": []}], **{qid: [{"quotes": ["x"]}] for qid in ids[1:7]}}})
    problems, lines = weekly_check.check(root, TODAY)
    assert problems == [
        "Mon Dec 21: the Mac did not research 3 of 8 questions; the backup in Actions did",
        "Tue Dec 22: 1 question(s) got no forecast because no page could be opened or for no recorded reason",
        "Wed Dec 23: 3 of 8 questions got no forecast",  # more than a quarter; Dec 24's one tally drop is not reported
        "Fri Dec 25: 2 question(s) were forecast on research that opened no page"]
    assert lines[0] == "5 forecast days, 40 questions picked, 34 forecast"  # all five days rewritten with 8 questions


def test_a_thin_week_is_one_line(tmp_path: Path) -> None:
    root = good_week(tmp_path)
    for day in WEEKDAYS:
        replace_day(root, day, [f"{day}-{n}" for n in range(5)])
    assert weekly_check.check(root, TODAY)[0] == ["Only 25 questions were picked in 7 days"]


def test_during_the_trial_a_question_meant_for_the_trial_model_and_researched_by_another_is_off(tmp_path: Path) -> None:
    root = good_week(tmp_path, trial={"model": "sonnet", "one_in": 3, "until": "2027-01-16"})
    ids = [f"q{n}" for n in range(1, 13)]
    taken = [qid for qid in ids if cr.Trial(lambda text: text, "", 3).takes(qid)]
    assert len(taken) > 1
    right = {qid: "claude-sonnet" if qid in taken else "claude-haiku" for qid in ids}
    replace_day(root, "20261221", ids, research={"researched_by": dict.fromkeys(ids, "claude-haiku")})  # the day before the trial
    replace_day(root, "20261222", ids, research={"researched_by": right})
    replace_day(root, "20261223", ids, research={"researched_by": dict.fromkeys(ids, "claude-haiku")})
    replace_day(root, "20261224", ids, research={"researched_by": dict.fromkeys(ids, "claude-haiku"), "backup": taken})
    replace_day(root, "20261225", ids, research={"researched_by": right})
    problems, _ = weekly_check.check(root, TODAY)
    assert problems == [f"Wed Dec 23: {len(taken)} question(s) meant for claude-sonnet were researched by another model",
                        f"Thu Dec 24: the Mac did not research {len(taken)} of 12 questions; the backup in Actions did"]


def tech(day: str, first: float, second: float, outcome: int | None = 1, topic: str = "Tech") -> dict[str, Any]:
    return {"topic": topic, "outcome": outcome, "source": f"prospective_markets_{day}",
            "forecasts": [{"method": CLAUDE, "probability": first}, {"method": LOOK, "probability": second}]}


def test_rules_are_reported_and_are_off_only_once_they_reach_their_bar(tmp_path: Path) -> None:
    early = {"questions": [tech("20261222", 0.9, 0.6)] * 19 + [tech("20261221", 0.1, 0.9), tech("20261222", 0.1, 0.9, None),
                                                              tech("20261222", 0.1, 0.9, 1, "Politics")],
             "summary": {"second_look_check": {"questions": 19, "call": 0.3, "claude": 0.2, "market": 0.25},
                         "research_models": [{"model": "claude-haiku", "questions": 40, "claude": 0.15, "market": 0.14},
                                             {"model": "claude-sonnet", "questions": 39, "claude": 0.12, "market": 0.14}]}}
    problems, lines = weekly_check.check(good_week(tmp_path / "early", early), TODAY)
    assert problems == []
    assert lines[1:] == ["Second look as the call: 19 of 20 decided; second look 0.300, first forecast 0.200, market 0.250",
                         "Tech keeps the first forecast: 19 of 20 decided; first forecast 0.010, second look 0.160",
                         "Research by claude-haiku: 40 of 40 decided; Claude 0.150, market 0.140",
                         "Research by claude-sonnet: 39 of 40 decided; Claude 0.120, market 0.140"]
    due = {"questions": [tech("20261222", 0.6, 0.9)] * 20,
           "summary": {"second_look_check": {"questions": 20, "call": 0.3, "claude": 0.2, "market": 0.25},
                       "research_models": [{"model": "claude-haiku", "questions": 40, "claude": 0.15, "market": 0.14},
                                           {"model": "claude-sonnet", "questions": 40, "claude": 0.12, "market": 0.14}]}}
    problems, _ = weekly_check.check(good_week(tmp_path / "due", due), TODAY)
    assert problems == [
        "Stop rule reached: the second look as the call scores worse than Claude's first forecast on 20 decided questions",
        "The Tech rule looks wrong: the second look beats the first forecast on 20 decided Tech questions",
        "The research model trial can be read: every model has 40 decided questions"]
    # The rules the right way round at their bar are not a problem.
    fine = {"questions": [tech("20261222", 0.9, 0.6)] * 20,
            "summary": {"second_look_check": {"questions": 20, "call": 0.2, "claude": 0.3, "market": 0.25}}}
    assert weekly_check.check(good_week(tmp_path / "fine", fine), TODAY)[0] == []


def test_the_command_prints_the_verdict_first_and_exits_1_only_when_something_is_off(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(weekly_check, "ROOT", good_week(tmp_path))
    assert weekly_check.main(["--today", "2026-12-28"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "Week to 2026-12-27: nothing is off"
    (tmp_path / "artifacts" / "prospective_markets_20261221" / "forecasts.json").unlink()
    assert weekly_check.main(["--today", "2026-12-28"]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[:2] == ["Week to 2026-12-27: OFF (1)", "- Mon Dec 21: 10 questions were prepared and never forecast"]


def test_the_backup_marks_the_questions_it_researched_and_a_later_run_keeps_the_mark(tmp_path: Path) -> None:
    import test_cursor_research as helpers

    directory = helpers.rates_dir(tmp_path, 2)
    first = cr.research(directory, helpers.five_agent([]), "2026-10-31", parallel=1, budget=6, by="claude-haiku", passes=5, backup=True)
    assert first["backup"] == ["q1"] and set(first["findings"]) == {"q1"}
    (directory / "research.json").write_text(json.dumps(first))
    later = cr.research(directory, helpers.five_agent([]), "2026-10-31", parallel=1, budget=6, by="claude-haiku", passes=5)
    assert later["backup"] == ["q1"] and set(later["findings"]) == {"q1", "q2"}
    assert "backup" not in cr.research(helpers.rates_dir(tmp_path / "mac"), helpers.five_agent([]), "2026-10-31", parallel=1, budget=6, passes=5)
