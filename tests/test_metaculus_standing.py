from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "metaculus_standing.py"
spec = importlib.util.spec_from_file_location("metaculus_standing", SCRIPT)
assert spec and spec.loader
standing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(standing)


def _entry(user_id: int, name: str, rank: int, score: float, count: int) -> dict:
    return {
        "user": {"id": user_id, "username": name, "is_bot": True},
        "rank": rank,
        "score": score,
        "contribution_count": count,
        "coverage": float(count),
        "excluded": False,
    }


def test_leaderboard_summary_finds_us_the_leaders_and_preseen() -> None:
    board = {
        "score_type": "spot_peer_tournament",
        "finalized": False,
        "entries": [
            _entry(1, "preseen", 1, 3597.9, 122),
            _entry(2, "other", 2, 10.0, 30),
            _entry(9, "ForecastLab", 3, -36.6, 5),
        ],
        "userEntry": _entry(9, "ForecastLab", 3, -36.6, 5),
    }
    lines = standing.leaderboard_summary(board, 9, "ForecastLab")
    assert "entries=3" in lines[0] and "type=spot_peer_tournament" in lines[0]
    assert "is_bot=3 of 3" in lines[1]
    assert any(line.startswith("top: rank=1 name=preseen score=3597.90 questions=122") for line in lines)
    assert "watch: rank=1 name=preseen score=3597.90 questions=122 coverage=122.00 excluded=False" in lines
    assert "ours: rank=3 name=ForecastLab score=-36.60 questions=5 coverage=5.00 excluded=False" in lines
    assert any(line.startswith("own_entry: rank=3") for line in lines)


def test_question_line_reads_own_scores_and_never_the_community() -> None:
    post = {
        "id": 42,
        "title": "Will X happen?",
        "question": {
            "type": "binary",
            "resolution": "no",
            "aggregations": {"recency_weighted": {"latest": {"centers": [0.3]}}},
            "my_forecasts": {"score_data": {"spot_peer_score": -12.34, "peer_score": -10.0}},
        },
    }
    line = standing.question_line(post)
    assert line == (
        "resolved: post 42 [binary] resolution=no spot_peer=-12.3 peer=-10.0 spot_baseline=n/a | Will X happen?"
    )
    assert "0.3" not in line
    assert standing.question_line({"id": 1}) is None


def test_no_token_does_nothing(monkeypatch, capsys) -> None:
    monkeypatch.delenv("METACULUS_TOKEN", raising=False)
    assert standing.main([]) == 0
    assert "METACULUS_TOKEN is not set" in capsys.readouterr().out


def test_contributions_only_report_scored_resolutions() -> None:
    scored = {
        "post_id": 7,
        "question_type": "binary",
        "question_resolution": "no",
        "score": 0,
        "comment_text": "private",
    }
    rows = [scored, dict(scored, score=None), dict(scored, question_resolution=None)]
    lines = standing.contribution_lines(123, {"contributions": rows})
    assert len(lines) == 1 and '"post": 7' in lines[0] and "private" not in lines[0]
