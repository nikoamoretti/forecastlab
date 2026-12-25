"""Publish a sealed daily packet against already frozen inputs. No model or credential access."""
import hashlib
import json
import re
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from forecastlab.cursor_research import tasks
from forecastlab_api.artifact_scoring import write_scores
from scripts import build_track_record, daily_forecasts, market_questions


def read(path: Path) -> Any:
    return json.loads(path.read_bytes())


def publish(state: Path, day: str, root: Path) -> None:
    if not re.fullmatch(r"[0-9]{8}", day):
        raise ValueError("Invalid date")
    packet = state / (day + "-blind.json")
    data = read(state / (day + ".json"))
    made = datetime.fromisoformat(data["recorded_at"])
    if (made.tzinfo is None or made > datetime.now(UTC) or made.astimezone(UTC).strftime("%Y%m%d") != day
            or data["provider"] != "codex" or data["method"] != "codex_forecaster_v1"
            or not re.fullmatch(r"gpt-[a-zA-Z0-9._-]+", data["model"])
            or hashlib.sha256(packet.read_bytes()).hexdigest() != data["blind_sha256"]):
        raise ValueError("Invalid prediction provenance")
    blind = {q["id"]: q for q in read(packet)}
    rows = {r["id"]: r for r in data["forecasts"]}
    if (not rows or rows.keys() != blind.keys() or len(rows) != len(data["forecasts"]) or len(blind) != len(read(packet))
            or data["researched_by"] != {key: "codex-" + data["model"] for key in rows}):
        raise ValueError("Incomplete coverage or attribution")
    groups = []
    remaining = set(rows)
    for kind in ("daily", "markets"):
        directory = root / f"prospective_{kind}_{day}"
        if not directory.exists():
            continue
        if any(directory.glob("*_supplement.json")) or any((directory / f).exists() for f in ("research.json", "forecasts.json", "calls.json")):
            raise ValueError("Already recorded")
        raw = read(directory / "questions.json")
        limits = ({r["entry_id"]: r["cutoff"] for r in raw} if kind == "daily"
                  else {r["id"]: r["closes_at"] for r in raw["questions"]})
        ids = []
        for q in tasks(directory):
            key = q["id"]
            if (key not in remaining or any(blind[key][k] != v for k, v in q.items())
                    or blind[key]["cutoff"] != limits[key] or made >= datetime.fromisoformat(limits[key])):
                raise ValueError("Question or deadline mismatch")
            remaining.remove(key)
            ids.append(key)
        groups.append((directory, kind, ids))
    if remaining:
        raise ValueError("Missing frozen inputs")
    validate_rows(rows)
    for directory, kind, ids in groups:
        record_group(directory, kind, [rows[key] for key in ids], data)


def validate_rows(rows: dict[str, Any]) -> None:
    for row in rows.values():
        if "skip" in row:
            if not row["skip"].strip() or "probability" in row:
                raise ValueError("Invalid skip")
        elif (type(row["probability"]) not in (int, float) or not .02 <= row["probability"] <= .98
              or not row["rationale"].strip() or not row["sources"]
              or not all(urlsplit(s).scheme in ("http", "https") and urlsplit(s).hostname for s in row["sources"])):
            raise ValueError("Invalid forecast")


def record_group(directory: Path, kind: str, rows: list[dict[str, Any]], data: dict[str, Any]) -> None:
    forecasts = [{k: r[k] for k in ("id", "probability", "rationale", "sources")} for r in rows if "skip" not in r]
    skipped = {r["id"]: r["skip"] for r in rows if "skip" in r}
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "answers.json"
        path.write_text(json.dumps({"method": data["method"], "forecast_made_at": data["recorded_at"], "forecasts": forecasts}))
        module = daily_forecasts if kind == "daily" else market_questions
        module.record(directory, path, skip=set(skipped))
    research = {"provider": "codex", "model": data["model"], "researched_at": data["recorded_at"],
                "researched_by": {r["id"]: data["researched_by"][r["id"]] for r in rows},
                "findings": {r["id"]: {"facts": []} for r in forecasts}, "failed": skipped,
                "sources": {r["id"]: [{"url": url, "title": url, "quotes": []} for url in r["sources"]] for r in forecasts}}
    (directory / "research.json").write_text(json.dumps(research, indent=2, sort_keys=True) + "\n")
    if kind == "daily":
        write_scores(directory)


def verify(root: Path) -> None:
    public = {q["id"]: q for q in read(root / "data/track_record.json")["questions"]}
    seen: set[str] = set()
    for path in (root / "artifacts").glob("prospective_*/research.json"):
        research = read(path)
        if research.get("provider") != "codex":
            continue
        directory = path.parent
        macro = (directory / "frozen_manifest.json").exists()
        raw = read(directory / "questions.json")
        limits = ({r["entry_id"]: r["cutoff"] for r in raw} if macro
                  else {r["id"]: r["closes_at"] for r in raw["questions"]})
        if macro:
            saved = read(directory / "codex_supplement.json")
            if saved["method"] != "codex_forecaster_v1":
                raise ValueError("Invalid supplement")
            rows = {r["entry_id"]: r for r in saved["cells"]}
        else:
            rows = {q["id"]: next(f for f in q["forecasts"] if f["method"] == "codex_forecaster_v1")
                    for q in read(directory / "forecasts.json")["questions"]}
        if rows.keys() & seen or rows.keys() != limits.keys() - research["failed"].keys():
            raise ValueError("Duplicate or missing forecast")
        seen.update(rows)
        for key, row in rows.items():
            check_call(public[key], row, research, limits[key], directory.name)
    if seen != {k for k, q in public.items() if (q.get("call") or {}).get("method") == "codex_call_v1"
                and not q["source"].startswith("prospective_requests_")}:
        raise ValueError("Codex calls lack matching evidence")
    print(f"Verified {len(seen)} public Codex forecasts")


def check_call(question: dict[str, Any], row: dict[str, Any], research: dict[str, Any], limit: str, source: str) -> None:
    key = question["id"]
    call = question.get("call") or {}
    made = row.get("computed_at") or row["created_at"]
    links = [s["url"] for s in research["sources"][key]]
    if (question["source"] != source or call.get("method") != "codex_call_v1"
            or call["probability"] != row["probability"] or not .02 <= row["probability"] <= .98
            or datetime.fromisoformat(made) >= datetime.fromisoformat(limit)
            or not links or links != row["sources"] or not row["rationale"].strip()
            or research["researched_by"][key] != "codex-" + research["model"]):
        raise ValueError(f"Invalid published call for {key}")


if __name__ == "__main__":
    if sys.argv[1:] != ["--verify"]:
        publish(Path(sys.argv[1]), sys.argv[2], Path("artifacts"))
        if build_track_record.main():
            sys.exit(1)
    verify(Path("."))
