"""The shell steps of .github/workflows/metaculus-bot.yml, run against stand-ins for gh, uv, date and sleep.

Time is a number in a file: ``sleep`` moves it forward, so five hours of watch loop take a second.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = yaml.safe_load((ROOT / ".github" / "workflows" / "metaculus-bot.yml").read_text())
NOW = 1_798_000_000  # 2026-12-23, 04:26:40 UTC

STUBS = {
    "date": """
case "$*" in
  "+%s") cat "$FAKE/clock" ;;
  "-u +%F") cat "$FAKE/today" ;;
  *) echo "a time" ;;
esac
""",
    "sleep": """
echo "$1" >> "$FAKE/sleeps"
echo $(($(cat "$FAKE/clock") + $1)) > "$FAKE/clock"
""",
    "timeout": 'shift; exec "$@"\n',
    # One bot run: note when it started and exit as told; "fatal" writes the run log of a rejected token.
    "uv": """
cat "$FAKE/clock" >> "$FAKE/bot_runs"
while [ $# -gt 0 ]; do if [ "$1" = "--out-dir" ]; then OUT=$2; fi; shift; done
if [ "$BOT" = "fatal" ]; then mkdir -p "$OUT"; echo '{"fatal": true}' > "$OUT/run.json"; fi
if [ "$BOT" != "ok" ]; then exit 1; fi
""",
    # `gh api` answers from $FAKE/api.json through the real jq filter; without that file it fails as gh does on a 404.
    "gh": """
if [ "$1" = "api" ]; then
  if [ ! -f "$FAKE/api.json" ]; then echo '{"message":"Not Found","status":"404"}'; exit 1; fi
  exec jq -r "$4" "$FAKE/api.json"
fi
echo "$*" >> "$FAKE/dispatches"
[ "$(wc -l < "$FAKE/dispatches")" -gt "$DISPATCH_FAILURES" ]
""",
}


class Runner:
    def __init__(self, tmp_path: Path) -> None:
        self.dir = tmp_path
        stubs = tmp_path / "bin"
        stubs.mkdir()
        for name, body in STUBS.items():
            (stubs / name).write_text(f"#!/bin/bash\n{body}")
            (stubs / name).chmod(0o755)
        (tmp_path / "clock").write_text(f"{NOW}\n")
        (tmp_path / "today").write_text("2026-12-23\n")

    def api(self, answer: Any) -> None:  # noqa: ANN401 -- any JSON
        (self.dir / "api.json").write_text(json.dumps(answer))

    def lines(self, name: str) -> list[str]:
        path = self.dir / name
        return path.read_text().split("\n")[:-1] if path.exists() else []

    def step(self, job: str, name: str, **env: str) -> tuple[int, dict[str, str]]:
        """(exit code, outputs) of one step, run the way GitHub runs it."""
        script = next(s["run"] for s in WORKFLOW["jobs"][job]["steps"] if s.get("name") == name)
        output = self.dir / "output"
        output.write_text("")
        done = subprocess.run(
            ["bash", "-e", "-c", script],
            env={
                "PATH": f"{self.dir / 'bin'}:{os.environ['PATH']}", "FAKE": str(self.dir), "BOT": "ok",
                "DISPATCH_FAILURES": "0", "RUNNER_TEMP": str(self.dir), "GITHUB_OUTPUT": str(output), "GITHUB_JOB": job,
                "GITHUB_RUN_ID": "7", "GH_REPO": "o/r", "METACULUS_TOKEN": "t", "DRY_RUN": "false",
                "TOURNAMENT": "33121,minibench", "MAX_QUESTIONS": "15", "LOOP_SWITCH": "", "WAIT_FROM": "", **env,
            },
            capture_output=True, text=True, timeout=60, check=False,
        )
        return done.returncode, dict(line.split("=", 1) for line in output.read_text().splitlines())


@pytest.fixture
def runner(tmp_path: Path) -> Runner:
    return Runner(tmp_path)


CHECK = "Look for the wait timer"
LOOP = "Run bot (watch loop)"
CHAIN = "Start next watch run"
WAITED = {"WAIT_FROM": str(NOW - 17 * 60)}


def _timer(minutes: int) -> dict[str, Any]:
    return {"id": 1, "type": "wait_timer", "wait_timer": minutes}


@pytest.mark.parametrize("minutes", [15, 17, 60])
def test_the_timer_is_used_when_the_environment_has_one(runner: Runner, minutes: int) -> None:
    runner.api({"protection_rules": [_timer(minutes)]})
    assert runner.step("timer", CHECK) == (0, {"checked_at": str(NOW), "minutes": str(minutes)})


@pytest.mark.parametrize("answer", [
    None,  # 404, or any other error
    {},
    {"protection_rules": []},  # what GitHub creates when a workflow names a missing environment
    {"protection_rules": [_timer(14)]},
    {"protection_rules": [_timer(61)]},
    {"protection_rules": [{"id": 2, "type": "branch_policy"}]},
    {"protection_rules": [_timer(17), {"id": 3, "type": "required_reviewers"}]},
])
def test_any_other_answer_keeps_the_watch_loop(runner: Runner, answer: dict[str, Any] | None) -> None:
    if answer is not None:
        runner.api(answer)
    assert runner.step("timer", CHECK) == (0, {})


def test_exactly_one_job_runs_the_bot_and_only_the_timer_job_names_the_environment() -> None:
    loop, waited = WORKFLOW["jobs"]["forecast"], WORKFLOW["jobs"]["forecast-after-wait"]
    assert loop["if"] == "${{ !cancelled() && needs.timer.outputs.minutes == '' }}"
    assert waited["if"] == "${{ !cancelled() && needs.timer.outputs.minutes != '' }}"
    assert "environment" not in loop
    assert waited["environment"] == {"name": "metaculus-watch", "deployment": False}
    assert (waited["steps"], waited["env"]) == (loop["steps"], loop["env"])
    assert WORKFLOW["concurrency"] == {"group": "metaculus-bot", "cancel-in-progress": False}


def test_the_watch_loop_keeps_its_hours_and_chains(runner: Runner) -> None:
    assert runner.step("forecast", LOOP) == (0, {"chain": "true", "failed": "false"})
    first, *rest = [int(line) for line in runner.lines("bot_runs")]
    assert first == NOW and len(rest) == 16
    assert {t % 3600 // 60 for t in rest} == {8, 28, 48}
    assert rest[-1] < NOW + 320 * 60


def test_after_the_wait_the_bot_runs_once_and_chains(runner: Runner) -> None:
    assert runner.step("forecast-after-wait", LOOP, **WAITED) == (0, {"chain": "true", "failed": "false"})
    assert len(runner.lines("bot_runs")) == 1 and runner.lines("sleeps") == []


@pytest.mark.parametrize("wait_from", [str(NOW - 20), ""])
def test_a_timer_that_did_not_hold_the_run_falls_back_to_the_watch_loop(runner: Runner, wait_from: str) -> None:
    assert runner.step("forecast-after-wait", LOOP, WAIT_FROM=wait_from)[1]["chain"] == "true"
    assert len(runner.lines("bot_runs")) == 17


@pytest.mark.parametrize("job", ["forecast", "forecast-after-wait"])
def test_the_stops_hold_in_both_ways_of_waiting(runner: Runner, job: str) -> None:
    for env in ({"LOOP_SWITCH": "off"}, {"DRY_RUN": "true"}, {"TOURNAMENT": "minibench"}, {"METACULUS_TOKEN": ""}):
        assert runner.step(job, LOOP, **WAITED, **env)[1] == {"chain": "false", "failed": "false"}
    assert runner.step(job, LOOP, **WAITED, BOT="fatal")[1] == {"chain": "false", "failed": "true"}
    (runner.dir / "today").write_text("2027-05-01\n")
    assert runner.step(job, LOOP, **WAITED)[1] == {"chain": "false", "failed": "false"}
    assert len(runner.lines("bot_runs")) == 6 and runner.lines("sleeps") == []


def test_a_failed_bot_run_after_the_wait_still_chains(runner: Runner) -> None:
    assert runner.step("forecast-after-wait", LOOP, **WAITED, BOT="broken")[1] == {"chain": "true", "failed": "true"}


@pytest.mark.parametrize(("failures", "code", "tries"), [(0, 0, 1), (3, 0, 4), (9, 1, 5)])
def test_starting_the_next_run_is_retried(runner: Runner, failures: int, code: int, tries: int) -> None:
    assert runner.step("forecast", CHAIN, DISPATCH_FAILURES=str(failures))[0] == code
    assert runner.lines("dispatches") == ["workflow run metaculus-bot.yml --ref grok/forecastlab-mvp"] * tries


@pytest.mark.parametrize(("waiting", "tries"), [([], 1), ([7], 1), ([7, 8], 0), (None, 1)])
def test_no_second_chain_beside_a_run_already_on_the_timer(
    runner: Runner, waiting: list[int] | None, tries: int
) -> None:
    if waiting is not None:
        runner.api({"workflow_runs": [{"id": i} for i in waiting]})
    assert runner.step("forecast-after-wait", CHAIN)[0] == 0
    assert len(runner.lines("dispatches")) == tries
