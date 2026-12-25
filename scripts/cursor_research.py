"""Optional local Codex pass for explicitly staged inputs. No remote or paid fallback."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "forecasting"))

from forecastlab.cursor_research import (  # noqa: E402
    CHECKLIST_FILE,
    CONFIG_FILE,
    codex_agent,
    codex_binary,
    digest,
    load_checklists,
    load_settings,
    record_notes,
    related_forecasts,
    research,
    tasks,
)
from forecastlab.research import RESEARCH_FILE  # noqa: E402

UTC = timezone.utc  # noqa: UP017 -- datetime.UTC needs Python 3.11; the Mac may run 3.9
STATE = Path.home() / ".codex" / "operations" / "state" / "forecast-research"
WORK = STATE / "work"  # a git worktree of the daily branch, so the job never touches another checkout
LEDGER = STATE / "ledger.json"
REQUEST = "daily-run-request.json"
PUSH_TRIES = 3  # a refused push is redone on top of the branch at most this many times


def log(message: str) -> None:
    print(f"{datetime.now(UTC):%Y-%m-%d %H:%M:%S}Z {message}", flush=True)


def git(*args: str, cwd: Path = ROOT, check: bool = True) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and done.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {done.stderr.strip()[-300:]}")
    return done


def on_origin(branch: str) -> bool:
    return git("ls-remote", "--exit-code", "--heads", "origin", branch, check=False).returncode == 0


def checkout(ref: str) -> Path:
    """A fresh detached worktree of ``ref`` at WORK."""
    git("worktree", "remove", "--force", str(WORK), check=False)
    git("worktree", "prune")
    if WORK.exists():  # left by another clone (each cloud session clones afresh); only this script writes there
        shutil.rmtree(WORK)
    git("worktree", "add", "--detach", str(WORK), ref)
    return WORK


def push_request(branch: str, step: str, dirs: list[str], message: str) -> list[str]:
    """Commit ``dirs`` with a request for ``step`` and push; returns the directories actually pushed.

    Someone else may push to the branch first (the routine's ``fill`` while Cursor is still researching, or
    the other way round). A rejected push is then redone on top of what is there instead of failing the run:
    a ``prepare`` is dropped (the branch exists), and research is merged in, keeping research the branch
    already has and adding ours only for questions still without it (``merge_research``); a directory that
    has been forecast meanwhile is left alone.
    """
    for _ in range(PUSH_TRIES):
        pending = _read_json(WORK / REQUEST)
        wanted = sorted(set(dirs) | set(pending.get("dirs", []))) if pending.get("step") == step else dirs
        (WORK / REQUEST).write_text(json.dumps({"step": step, "dirs": wanted,
                                                "requested_at": datetime.now(UTC).isoformat()}) + "\n")
        git("add", "-A", REQUEST, *dirs, cwd=WORK)
        git("commit", "-q", "-m", message, cwd=WORK)
        pushed = git("push", "-q", "origin", f"HEAD:refs/heads/{branch}", cwd=WORK, check=False)
        if not pushed.returncode:
            return dirs
        if step == "research":
            raise RuntimeError(f"{branch}: backup request push refused; retry from the latest branch")
        if step != "download":
            return []  # the branch exists now; whoever created it asked for the same step
        log(f"{branch}: push refused; redoing it on top of the branch")
        ours = {name: _read_json(WORK / name / RESEARCH_FILE) for name in dirs}
        git("fetch", "-q", "origin", branch, cwd=WORK)
        git("reset", "-q", "--hard", f"origin/{branch}", cwd=WORK)
        dirs = rebase_research(ours)
        if not dirs:
            log(f"{branch}: the branch already has research for every question; nothing to push")
            return []
    raise RuntimeError(f"{branch}: push refused {PUSH_TRIES} times")


def _read_json(path: Path) -> dict[str, Any]:
    try:
        found: dict[str, Any] = json.loads(path.read_text())
        return found
    except (OSError, ValueError):
        return {}


PER_QUESTION = ("findings", "sources", "researched_by", "seconds", "cost_usd")


def merge_research(theirs: dict[str, Any], ours: dict[str, Any]) -> dict[str, Any]:
    """``theirs`` (already on the branch) with ``ours`` added for the questions ``theirs`` has no findings for."""
    if not theirs.get("findings") and not theirs.get("failed"):
        return ours
    have = set(theirs.get("findings", {}))
    merged = dict(theirs)
    for key in PER_QUESTION:
        part = dict(theirs.get(key, {}))
        part.update({qid: value for qid, value in ours.get(key, {}).items() if qid not in have})
        merged[key] = part
    failed = {qid: reason for qid, reason in theirs.get("failed", {}).items() if qid not in merged["findings"]}
    failed.update({qid: reason for qid, reason in ours.get("failed", {}).items()
                   if qid not in merged["findings"] and qid not in failed})
    merged["failed"] = failed
    merged["runs"] = int(theirs.get("runs", 0)) + int(ours.get("runs", 0))
    return merged


def rebase_research(ours: dict[str, dict[str, Any]]) -> list[str]:
    """Write ``ours`` into the freshly reset worktree, merged with what the branch has; the directories changed."""
    changed = []
    for name, research_data in ours.items():
        directory = WORK / name
        if (directory / "briefs.json").exists():
            log(f"{name}: already forecast from the research on the branch; leaving it")
            continue
        path = directory / RESEARCH_FILE
        theirs = _read_json(path)
        merged = merge_research(theirs, research_data)
        if merged.get("findings") == theirs.get("findings") and merged.get("failed") == theirs.get("failed"):
            continue
        path.write_text(json.dumps(merged, indent=2, sort_keys=True) + "\n")
        changed.append(name)
    return changed


def prepared(branch: str) -> bool:
    """Whether Actions has run the prepare step: the branch exists and its request file is gone."""
    if not on_origin(branch):
        return False
    git("fetch", "-q", "origin", branch)
    return git("cat-file", "-e", f"origin/{branch}:{REQUEST}", check=False).returncode != 0


def week_of(day: datetime) -> str:
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def ledger() -> dict[str, int]:
    try:
        found: dict[str, int] = json.loads(LEDGER.read_text())
        return found
    except (OSError, ValueError):
        return {}


def count_runs(now: datetime, runs: int) -> None:
    used = ledger()
    for key in (f"{now:%Y-%m-%d}", week_of(now)):
        used[key] = used.get(key, 0) + runs
    LEDGER.write_text(json.dumps(used, indent=2, sort_keys=True) + "\n")



def daily(args: argparse.Namespace) -> None:
    settings = load_settings(ROOT / CONFIG_FILE)
    if settings.provider != "codex" or settings.fallback_model or settings.trial_model:
        raise SystemExit("Local research requires signed-in Codex only")
    now = datetime.now(UTC)
    if not args.branch and not settings.in_window(now):
        return
    branch = args.branch or f"codex/daily-forecasts-{now:%Y%m%d}"
    match = re.fullmatch(r"codex/daily-forecasts-([0-9]{8})", branch)
    if not match:
        raise SystemExit("Expected codex/daily-forecasts-YYYYMMDD")
    dirs = day_dirs(ROOT, match.group(1))
    if not dirs:
        return
    binary = codex_binary()
    if not binary:
        raise SystemExit("Signed-in Codex CLI missing")
    used = ledger()
    budget = min(settings.daily_run_cap - used.get(f"{now:%Y-%m-%d}", 0),
                 settings.weekly_run_cap - used.get(week_of(now), 0))
    agent = codex_agent(settings.model, settings.timeout_s, binary=binary)
    STATE.mkdir(parents=True, exist_ok=True)
    for directory in dirs:
        if (directory / "forecasts.json").exists() or any(directory.glob("*_supplement.json")):
            continue
        result = research(directory, agent, f"{now:%Y-%m-%d}", parallel=settings.parallel, budget=budget,
                          by=f"codex-{settings.model}", passes=settings.passes, provider="codex",
                          checklists=load_checklists(ROOT / CHECKLIST_FILE))
        if result["runs"]:
            count_runs(now, result["runs"])
            budget -= result["runs"]
            result.update(model=settings.model, model_family=settings.model_family, mode=settings.mode)
            (directory / RESEARCH_FILE).write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
        if result["failed"] or len(result["findings"]) != len(tasks(directory)):
            raise SystemExit("Incomplete Codex evidence. No fallback requested.")


def day_dirs(root: Path, day: str) -> list[Path]:
    """The question directories of ``day`` under ``root``."""
    return [d for d in sorted((root / "artifacts").glob(f"prospective_*_{day}"))
            if (d / "questions.json").exists() or (d / "forecasts.json").exists()]


def show_digest(directories: list[str]) -> None:
    record = ROOT / "data" / "track_record.json"
    history: dict[str, Any] = json.loads(record.read_text()) if record.exists() else {}
    if history:
        print(f"{record_notes(history)}\n")
    today = f"{datetime.now(UTC):%Y-%m-%d}"
    for name in directories:
        directory = ROOT / name
        data: dict[str, Any] = json.loads((directory / RESEARCH_FILE).read_text())
        for task in tasks(directory):
            text = digest(data, task["id"], task, today)
            related = related_forecasts(history, task, today) if task["id"] in data.get("findings", {}) else ""
            print(f"## {task['id']}: {task['question']}\n{text}\n" + (f"{related}\n" if related else ""))


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("daily")
    run.add_argument("--branch")
    show = sub.add_parser("digest")
    show.add_argument("dirs", nargs="+")
    args = parser.parse_args(argv)
    if args.command == "daily":
        daily(args)
    else:
        show_digest(args.dirs)


if __name__ == "__main__":
    main(sys.argv[1:])
