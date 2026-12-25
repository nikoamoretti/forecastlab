"""The ForecastLab research job on Nico's Mac (see forecastlab.cursor_research).

    cursor_research.py daily [--dry-run] [--branch claude/daily-forecasts-YYYYMMDD[-suffix]]
    cursor_research.py fill [--branch claude/daily-forecasts-YYYYMMDD] [--here]
    cursor_research.py digest artifacts/<dir> [...]

Since 2026-11-10 (configs/research.json provider "claude") ``daily`` researches on the Mac with the ``claude``
CLI (Claude Haiku, full web access, the owner's Max subscription): the same steps as below, with claude_agent
instead of cursor-agent. If the CLI is not found it logs that and exits 0. The cloud routine's ``fill`` is the
backup for questions the Mac did not research. The steps below are the same for both providers.

``daily`` is what the LaunchAgent ai.forecastlab.research runs every 30 minutes through
scripts/mac_research.sh. On weekdays inside the configured window (Pacific time), once per day, it:

1. creates today's branch and has Actions prepare the questions, if that has not happened yet;
2. researches each new question with cursor-agent, in up to five passes (rules, outside view, inside view with the topic's
   checklist from configs/research_checklists.json, the other side, gaps) plus a primary-source check, and saves research.json next to it;
3. pushes that with a request for the Actions ``download`` step, which checks the quotes against the pages.

In ``dry_run`` mode (configs/research.json) the branch carries a ``-dryrun`` suffix and nothing is
forecast from it. Agent runs (one per pass) are counted against daily and weekly caps, so the job stops at the cap
instead of using up Nico's Cursor allowance; the CLI cannot read Cursor's own usage meter.

``--dry-run`` is a hand test: at most 3 questions from an existing ``--branch``, nothing pushed.
``fill`` is the backup when the Mac has not delivered; the daily routine runs it. A cloud session cannot open web
pages (on the five days it researched there, no page was opened and the forecasts scored worse than a coin flip),
so ``fill`` does not research where it runs: it asks the "Daily run steps" workflow for its ``research`` step and
says where things stand each time it is run again. That step runs ``fill --here`` on a GitHub machine, which can
open pages: Claude with the main model, passes and timeout of configs/research.json (provider "cursor": its
``fallback``), paid from ANTHROPIC_API_KEY and capped by ``cloud_run_cap``. One backup round per day.
``digest`` prints the forecaster's own record so far (calibration, topics, latest misses), then each
question's evidence the way the forecaster reads it, followed by the forecaster's own earlier calls on related
questions (same topic, a shared name or word; pending or decided in the last 30 days) so answers stay coherent.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "forecasting"))

from forecastlab.cursor_research import (  # noqa: E402
    CHECKLIST_FILE,
    CONFIG_FILE,
    NO_QUOTES,
    Trial,
    claude_agent,
    cursor_agent,
    digest,
    load_checklists,
    load_settings,
    record_notes,
    related_forecasts,
    research,
    runs_per_question,
    tasks,
)
from forecastlab.research import RESEARCH_FILE  # noqa: E402

UTC = timezone.utc  # noqa: UP017 -- datetime.UTC needs Python 3.11; the Mac may run 3.9
STATE = Path.home() / ".forecastlab"
WORK = STATE / "work"  # a git worktree of the daily branch, so the job never touches another checkout
LEDGER = STATE / "ledger.json"
REQUEST = "daily-run-request.json"
PREPARE_WAIT_S = 15 * 60
BACKUP_COMMIT = "Daily run: research"  # what the workflow commits when its research step ends
BACKUP_STALE_S = 90 * 60  # a research request older than this was lost (the job timed out or crashed): ask again
PUSH_TRIES = 3  # a refused push is redone on top of the branch at most this many times
HAND_TEST_QUESTIONS = 3  # a hand test researches at most this many questions, whatever their passes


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


def claude_binary() -> Optional[str]:  # noqa: UP045 -- the Mac may run Python 3.9
    """The claude CLI: on PATH, else ~/.local/bin/claude (where the installer puts it); None if neither exists."""
    found = shutil.which("claude")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / "claude"
    return str(fallback) if fallback.is_file() else None


BILLING_ERROR = re.compile(
    r"claude\.ai/settings/billing|pay or renew|credit balance is too low|subscription (?:has )?expired|"
    r"billing (?:is )?(?:disabled|required)|insufficient credits", re.IGNORECASE,
)


def daily(args: argparse.Namespace) -> None:  # noqa: C901, PLR0912, PLR0915
    settings = load_settings(ROOT / CONFIG_FILE)
    binary = None
    if settings.provider == "claude":
        binary = claude_binary()
        if not binary:
            # The LaunchAgent keeps firing; exit 0 and touch nothing, the cloud routine's `fill` covers the day.
            log("claude CLI not found (not on PATH, no ~/.local/bin/claude): the Mac does no research; "
                "the cloud routine's fill will cover it")
            return
    now = datetime.now(UTC)
    STATE.mkdir(parents=True, exist_ok=True)
    if args.branch:
        branch = args.branch
    else:
        if not settings.in_window(now):
            return  # the LaunchAgent fires every 30 minutes; outside the window there is nothing to do
        branch = f"claude/daily-forecasts-{now:%Y%m%d}" + ("-dryrun" if settings.mode == "dry_run" else "")
    found = re.search(r"claude/daily-forecasts-(\d{8})", branch)
    if not found:
        raise SystemExit(f"{branch} is not a daily branch")
    marker = STATE / f"done2-{branch.replace('/', '_')}"  # done2: markers from the first version are ignored
    if marker.exists() and not args.dry_run:
        return
    used = ledger()
    budget = min(settings.daily_run_cap - used.get(f"{now:%Y-%m-%d}", 0),
                 settings.weekly_run_cap - used.get(week_of(now), 0))
    if args.dry_run:
        budget = min(budget, HAND_TEST_QUESTIONS * runs_per_question(settings.passes))
    if budget <= 0:
        log(f"{branch}: the research cap is reached ({json.dumps(used)}); skipping")
        return

    dirs = question_dirs(branch, found.group(1), settings.base_branch, create=not args.dry_run)
    if not dirs:
        return
    if binary:  # Claude on the Mac: full web access, the owner's Claude subscription
        agent = claude_agent(settings.model, settings.timeout_s, binary=binary)
        by, label = f"claude-{settings.model}", f"claude-{settings.model}"
    else:
        agent = cursor_agent(settings.model, settings.timeout_s)
        by, label = settings.model, "cursor-agent"
    checklists = load_checklists(ROOT / CHECKLIST_FILE)
    trial = None
    if binary and settings.trial_on(now.date()):  # the model under test takes its share of the questions
        trial = Trial(claude_agent(settings.trial_model, settings.timeout_s, binary=binary),
                      f"claude-{settings.trial_model}", settings.trial_one_in)
    runs, changed = 0, []
    billing_blocked = False
    have_evidence = False
    for directory in dirs:
        result = research(directory, agent, f"{now:%Y-%m-%d}", parallel=settings.parallel, budget=budget - runs,
                          by=by, passes=settings.passes, checklists=checklists, trial=trial)
        runs += result["runs"]
        have_evidence |= bool(result["findings"])
        billing_blocked |= any(BILLING_ERROR.search(reason) for reason in result["failed"].values())
        if not result["runs"]:
            continue
        result.update(model=settings.model, model_family=settings.model_family, mode=settings.mode)
        (directory / RESEARCH_FILE).write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
        changed.append(f"artifacts/{directory.name}")
        log(f"{directory.name}: {len(result['findings'])} researched, {len(result['failed'])} failed "
            f"({result['runs']} runs)")
        for qid, reason in sorted(result["failed"].items()):
            log(f"  {qid}: {reason}")
    count_runs(now, runs)
    if args.dry_run:
        for name in changed:
            data = json.loads((WORK / name / RESEARCH_FILE).read_text())
            for qid in data["findings"]:
                print(f"\n{qid}\n{digest(data, qid)}")
        log(f"hand test done: {runs} runs, nothing pushed")
        return
    # With no evidence a download alone would succeed without checking a single page.
    # Send only the request, leaving the failed local run and its account error off the public branch.
    if binary and billing_blocked and not have_evidence and settings.mode == "live" and not branch.endswith("-dryrun"):
        if not backup_ran(branch):
            push_request(branch, "research", [], "Daily run: request research")
            log(f"{branch}: local billing blocked research; requested the capped Actions backup")
        marker.touch()
        return
    if changed:
        pushed = push_request(branch, "download", changed, f"Research: {label} evidence ({runs} runs)")
        if pushed:
            log(f"{branch}: pushed research for {', '.join(pushed)}; Actions now downloads the cited pages")
    marker.touch()


def day_dirs(root: Path, day: str) -> list[Path]:
    """The question directories of ``day`` under ``root``."""
    return [d for d in sorted((root / "artifacts").glob(f"prospective_*_{day}"))
            if (d / "questions.json").exists() or (d / "forecasts.json").exists()]


def question_dirs(branch: str, day: str, base_branch: str, *, create: bool) -> list[Path]:
    """The branch's question directories for ``day`` in a fresh worktree, creating and preparing it if needed."""
    git("fetch", "-q", "origin", base_branch)
    if not on_origin(branch):
        if not create:
            raise SystemExit(f"{branch} does not exist on origin")
        log(f"{branch}: creating it and asking Actions to prepare the questions")
        checkout(f"origin/{base_branch}")
        push_request(branch, "prepare", [], "Daily run: request prepare")
    deadline = time.monotonic() + PREPARE_WAIT_S
    while not prepared(branch):
        if time.monotonic() > deadline:
            log(f"{branch}: Actions has not prepared the questions yet; trying again next run")
            return []
        time.sleep(30)
    dirs = day_dirs(checkout(f"origin/{branch}"), day)
    if not dirs:
        log(f"{branch}: no questions to research yet; trying again next run")
    return dirs


def fill_plan(settings: Any) -> tuple[Any, str, int, str]:
    """(agent, researched_by, passes, label) for ``fill``: the main provider when it is Claude, else the Cursor fallback."""
    if settings.provider == "claude":
        return (claude_agent(settings.model, settings.timeout_s), f"claude-{settings.model}", settings.passes,
                settings.model)
    if not settings.fallback_model:
        raise SystemExit("configs/research.json has no fallback")
    return (claude_agent(settings.fallback_model, settings.fallback_timeout_s), f"claude-{settings.fallback_model}",
            settings.fallback_passes, settings.fallback_model)


def pending_request(branch: str) -> dict[str, Any]:
    """The request waiting on the branch for the workflow, {} when there is none (or no branch yet)."""
    if not on_origin(branch):
        return {}
    git("fetch", "-q", "origin", branch)
    shown = git("show", f"origin/{branch}:{REQUEST}", check=False)
    try:
        found: dict[str, Any] = json.loads(shown.stdout) if shown.returncode == 0 else {}
    except ValueError:
        return {}
    return found


def backup_ran(branch: str) -> bool:
    """Whether the workflow's research step has already ended on this branch (it commits BACKUP_COMMIT)."""
    return BACKUP_COMMIT in git("log", "--format=%s", "-200", f"origin/{branch}").stdout.splitlines()


def unresearched(directory: Path) -> int:
    """How many of the directory's questions have no findings."""
    done = set(_read_json(directory / RESEARCH_FILE).get("findings", {}))
    return sum(task["id"] not in done for task in tasks(directory))


def fill(args: argparse.Namespace) -> None:
    """The backup research: ask Actions for it and report where it stands (``--here``: do it, in this checkout)."""
    settings = load_settings(ROOT / CONFIG_FILE)
    now = datetime.now(UTC)
    branch = args.branch or f"claude/daily-forecasts-{now:%Y%m%d}" + ("-dryrun" if settings.mode == "dry_run" else "")
    found = re.search(r"claude/daily-forecasts-(\d{8})", branch)
    if not found:
        raise SystemExit(f"{branch} is not a daily branch")
    if args.here:
        fill_here(day_dirs(ROOT, found.group(1)), settings, now)
        return
    pending = pending_request(branch)
    asked = pending.get("requested_at", "")
    if pending and not (pending.get("step") == "research" and asked
                        and (now - datetime.fromisoformat(asked)).total_seconds() > BACKUP_STALE_S):
        log(f"{branch}: Actions is still working on '{pending.get('step')}'; run fill again in 5 minutes")
        return
    dirs = question_dirs(branch, found.group(1), settings.base_branch, create=True)
    if not dirs:
        return
    waiting = sum(unresearched(d) for d in dirs)
    if not waiting:
        log(f"{branch}: research is on the branch for every question; pull and read the digest")
    elif backup_ran(branch):
        log(f"{branch}: the backup research has run; {waiting} question(s) still have none and are not forecast")
    else:
        push_request(branch, "research", [], "Daily run: request research")
        log(f"{branch}: asked Actions to research {waiting} question(s) where web pages can be opened; "
            "run fill again in 10 minutes")


def fill_here(dirs: list[Path], settings: Any, now: datetime) -> None:
    """Research with Claude every question in ``dirs`` that has no findings yet, and save research.json.

    Run by the workflow's research step, which then downloads the cited pages and commits. The cap is per run:
    cloud_run_cap (the paid backup's budget) wins over daily_run_cap.
    """
    agent, by, passes, label = fill_plan(settings)
    checklists = load_checklists(ROOT / CHECKLIST_FILE)
    each = runs_per_question(passes)
    cap = settings.cloud_run_cap if settings.cloud_run_cap is not None else settings.daily_run_cap
    left = cap if settings.provider == "claude" else None
    for directory in dirs:
        path = directory / RESEARCH_FILE
        saved = json.loads(path.read_text()) if path.exists() else {}
        budget = len(tasks(directory)) * each
        if left is not None:
            budget = min(budget, left)
        result = research(directory, agent, f"{now:%Y-%m-%d}", parallel=settings.parallel, budget=budget,
                          by=by, passes=passes, checklists=checklists, backup=True)
        if left is not None:
            left -= result["runs"]
            known = set(saved.get("findings", {})) | set(result["findings"]) | set(result["failed"])
            waiting = sum(t["id"] not in known for t in tasks(directory))
            if waiting:
                log(f"{directory.name}: the cloud run cap of {cap} leaves {waiting} question(s) without research")
        if not result["runs"]:
            log(f"{directory.name}: every question already has research (or the run cap is reached)")
            continue
        result.update(model=saved.get("model", settings.model), model_family=saved.get("model_family", settings.model_family),
                      mode=settings.mode)
        path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
        log(f"{directory.name}: {len(result['findings'])} researched, {len(result['failed'])} failed "
            f"({result['runs']} Claude {label} runs, ${sum(result['cost_usd'].values()):.2f})")
        for qid, reason in sorted(result["failed"].items()):
            log(f"  {qid}: {reason}")
        bare = sorted(qid for qid, reason in result["failed"].items() if reason == NO_QUOTES)
        if bare:
            log(f"WARNING: no page could be opened for {', '.join(bare)}: they are not forecast")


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
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--branch")
    gaps = sub.add_parser("fill")
    gaps.add_argument("--branch")
    gaps.add_argument("--here", action="store_true", help="research in this checkout (the workflow's research step)")
    show = sub.add_parser("digest")
    show.add_argument("dirs", nargs="+")
    args = parser.parse_args(argv)
    if args.command == "daily":
        if args.dry_run and not args.branch:
            parser.error("--dry-run needs --branch")
        daily(args)
    elif args.command == "fill":
        fill(args)
    else:
        show_digest(args.dirs)


if __name__ == "__main__":
    main(sys.argv[1:])
