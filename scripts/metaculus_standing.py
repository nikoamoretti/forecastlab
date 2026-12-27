"""Print the bot's standing in the FutureEval tournaments: leaderboard rank and score, and its resolved questions.

Read-only: it only GETs from the Metaculus API with the bot's token (METACULUS_TOKEN) and prints ranks, scores,
counts and the outcomes of RESOLVED questions. It never prints the token, community predictions or open questions.
Run by .github/workflows/metaculus-standing.yml (push to ``codex/metaculus-standing-**``).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any

import httpx

BASE = "https://www.metaculus.com/api"
DEFAULT_TOURNAMENTS = ["33121", "minibench"]
WATCH = ("preseen",)  # bots we compare with (Preseen-Atlas, Preseen-Chestnut)
PAGE = 100


TOURNAMENT_WORDS = ("minibench", "futureeval", "bot", "aib", "benchmark")


def entry_name(entry: dict[str, Any]) -> str:
    user = entry.get("user")
    if isinstance(user, dict):
        return str(user.get("username") or user.get("id") or "?")
    return str(entry.get("username") or entry.get("aggregation_method") or "?")


def entry_user_id(entry: dict[str, Any]) -> int | None:
    user = entry.get("user")
    found = user.get("id") if isinstance(user, dict) else None
    if isinstance(found, int):
        return found
    value = entry.get("user_id")
    return value if isinstance(value, int) else None


def entry_line(entry: dict[str, Any]) -> str:
    def num(key: str) -> str:
        value = entry.get(key)
        return f"{value:.2f}" if isinstance(value, (int, float)) else str(value)

    return (
        f"rank={entry.get('rank')} name={entry_name(entry)} score={num('score')} "
        f"questions={entry.get('contribution_count')} coverage={num('coverage')} excluded={entry.get('excluded')}"
    )


def leaderboard_summary(data: dict[str, Any], me_id: int | None, me_name: str | None) -> list[str]:
    entries = [e for e in (data.get("entries") or []) if isinstance(e, dict)]
    lines = [
        f"keys={sorted(k for k in data if k != 'entries')} entries={len(entries)} "
        f"bots_ranked={sum(1 for e in entries if not e.get('excluded'))} "
        f"type={data.get('score_type')} finalized={data.get('finalized')} "
        f"updated={data.get('finalize_time') or data.get('end_time') or data.get('calculated_on')}"
    ]
    users: list[dict[str, Any]] = [u for u in (e.get("user") for e in entries) if isinstance(u, dict)]
    if users:
        bots = sum(1 for u in users if u.get("is_bot"))
        lines.append(f"user keys={sorted(users[0])} is_bot={bots} of {len(users)}")
    scored = [e for e in entries if isinstance(e.get("contribution_count"), int)]
    if scored:
        counts = sorted(e["contribution_count"] for e in scored)
        lines.append(
            f"questions per entry: median={counts[len(counts) // 2]} max={counts[-1]} "
            f"with 50+={sum(1 for c in counts if c >= 50)} with 100+={sum(1 for c in counts if c >= 100)}"
        )
    for entry in entries[:5]:
        lines.append("top: " + entry_line(entry))
    for entry in entries:
        name = entry_name(entry)
        mine = (me_id is not None and entry_user_id(entry) == me_id) or (me_name and name == me_name)
        if mine:
            lines.append("ours: " + entry_line(entry))
        elif any(w in name.lower() for w in WATCH):
            lines.append("watch: " + entry_line(entry))
    own = data.get("userEntry") or data.get("user_entry")
    if isinstance(own, dict):
        lines.append("own_entry: " + entry_line(own))
    return lines


def score_fields(question: dict[str, Any]) -> dict[str, Any]:
    mine = question.get("my_forecasts")
    if not isinstance(mine, dict):
        return {}
    data = mine.get("score_data")
    return data if isinstance(data, dict) else {}


def question_line(post: dict[str, Any]) -> str | None:
    question = post.get("question")
    if not isinstance(question, dict):
        return None
    scores = score_fields(question)

    def num(key: str) -> str:
        value = scores.get(key)
        return f"{value:.1f}" if isinstance(value, (int, float)) else "n/a"

    title = str(post.get("title") or question.get("title") or "")[:70]
    return (
        f"resolved: post {post.get('id')} [{question.get('type')}] resolution={question.get('resolution')} "
        f"spot_peer={num('spot_peer_score')} peer={num('peer_score')} spot_baseline={num('spot_baseline_score')} "
        f"| {title}"
    )


def contribution_lines(project: int, data: dict[str, Any]) -> list[str]:
    """Only print scored resolutions, never forecasts, comments or raw API responses."""
    lines = []
    for row in data.get("contributions") or []:
        if not isinstance(row, dict) or not isinstance(row.get("score"), (float, int)):
            continue
        resolution = row.get("question_resolution")
        if resolution in (None, "", "annulled", "ambiguous") or not isinstance(row.get("post_id"), int):
            continue
        summary = {
            "project": project,
            "post": row["post_id"],
            "type": row.get("question_type"),
            "resolution": resolution,
            "score": row["score"],
        }
        lines.append("contribution " + json.dumps(summary))
    return lines


def main(argv: list[str] | None = None) -> int:  # noqa: C901, PLR0912, PLR0915
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tournament", action="append", help="tournament id or slug (repeatable)")
    parser.add_argument("--score-project", type=int, action="append", help="Additional completed round ID")
    args = parser.parse_args(argv)
    token = os.environ.get("METACULUS_TOKEN", "").strip()
    if not token:
        print("standing: METACULUS_TOKEN is not set; nothing to do")
        return 0
    client = httpx.Client(
        headers={"Authorization": f"Token {token}", "Accept-Language": "en"}, timeout=40, follow_redirects=True
    )

    def get(path: str, params: dict[str, Any] | None = None) -> httpx.Response:
        # Metaculus rate-limits (429): space requests out and back off when told to.
        response = client.get(f"{BASE}{path}", params=params)
        for attempt in range(4):
            if response.status_code != 429:
                break
            wait = min(float(response.headers.get("Retry-After") or 10 * (attempt + 1)), 60.0)
            time.sleep(wait)
            response = client.get(f"{BASE}{path}", params=params)
        time.sleep(1.5)
        return response

    def print_leaderboard(path: str) -> bool:
        response = get(path)
        print(f"leaderboard {path}: status={response.status_code}")
        if response.status_code != 200:
            return False
        try:
            data = response.json()
        except ValueError:
            print("leaderboard: not JSON")
            return False
        boards = data if isinstance(data, list) else [data]
        if isinstance(data, list):
            print(f"leaderboard: a list of {len(data)}")
        for board in boards:
            if isinstance(board, dict):
                print(f"board: name={board.get('name')} type={board.get('score_type')} id={board.get('id')}")
                for line in leaderboard_summary(board, me_id, me_name):
                    print(line)
            else:
                print(f"board: {type(board).__name__}")
        return True

    me_id: int | None = None
    me_name: str | None = None
    response = get("/users/me/")
    if response.status_code == 200:
        body = response.json()
        me_id = body.get("id") if isinstance(body.get("id"), int) else None
        me_name = body.get("username")
    print(f"me: status={response.status_code} id={me_id} name={me_name}")

    if me_id is not None:
        projects_to_score = [int(t) for t in args.tournament or DEFAULT_TOURNAMENTS if t.isdigit()]
        for project_id in dict.fromkeys(projects_to_score + (args.score_project or [])):
            response = get("/medals/contributions/", {"for_user": me_id, "project": project_id})
            print(f"contributions {project_id}: status={response.status_code}")
            if response.status_code == 200:
                for summary in contribution_lines(project_id, response.json()):
                    print(summary)

    # Which bot tournaments exist and what they hold now (all questions, not only ours): a new season or MiniBench
    # round shows here before the bot's default list knows it.
    response = get("/projects/tournaments/")
    print(f"tournaments list: status={response.status_code}")
    if response.status_code == 200:
        try:
            listing = response.json()
        except ValueError:
            listing = []
        items = listing.get("results", []) if isinstance(listing, dict) else listing
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            label = f"{item.get('slug')} {item.get('name')}".lower()
            if any(word in label for word in TOURNAMENT_WORDS):
                print(
                    f"  tournament: id={item.get('id')} slug={item.get('slug')} name={item.get('name')!r} "
                    f"start={item.get('start_date')} close={item.get('close_date')} "
                    f"forecasting_end={item.get('forecasting_end_date')} questions={item.get('questions_count')}"
                )

    project_ids: dict[str, int] = {}
    for tournament in args.tournament or DEFAULT_TOURNAMENTS:
        print(f"== tournament {tournament}")
        for status in ("open", "upcoming"):
            response = get("/posts/", params={"tournaments": tournament, "statuses": status, "limit": PAGE})
            if response.status_code == 200:
                body = response.json()
                results = body.get("results") or []
                times = sorted(str(post.get("open_time") or "")[:16] for post in results if isinstance(post, dict))
                print(
                    f"all {status} questions: {body.get('count', len(results))} "
                    f"open_time first={times[0] if times else None} last={times[-1] if times else None}"
                )
                for post in results[:10]:
                    if not isinstance(post, dict):
                        continue
                    raw = post.get("question")
                    question: dict[str, Any] = raw if isinstance(raw, dict) else {}
                    kinds = [
                        key for key in ("question", "group_of_questions", "conditional", "notebook") if post.get(key)
                    ]
                    print(
                        f"  {status}: post {post.get('id')} kinds={kinds} type={question.get('type')} "
                        f"close={str(question.get('scheduled_close_time') or '')[:10]} {str(post.get('title') or '')[:80]!r}"
                    )
            else:
                print(f"all {status} questions: status={response.status_code}")
        if tournament.isdigit():
            print_leaderboard(f"/leaderboards/project/{tournament}/")
        counts: dict[str, int] = {}
        resolve_months: dict[str, int] = {}
        details = 0
        shown_keys = False
        for status in ("open", "closed", "resolved"):
            if me_id is None:
                break
            seen = 0
            for page in range(20):
                response = get(
                    "/posts/",
                    params={
                        "tournaments": tournament,
                        "statuses": status,
                        "forecaster_id": me_id,
                        "limit": PAGE,
                        "offset": page * PAGE,
                        "order_by": "-scheduled_resolve_time",
                    },
                )
                if response.status_code != 200:
                    print(f"posts {status}: status={response.status_code}")
                    break
                results = response.json().get("results") or []
                seen += len(results)
                for post in results:
                    projects = post.get("projects") if isinstance(post.get("projects"), dict) else {}
                    for project in projects.get("tournament") or []:
                        if isinstance(project, dict) and isinstance(project.get("id"), int):
                            key = f"{project.get('id')} {project.get('slug')} {project.get('name')}"
                            project_ids[key] = project_ids.get(key, 0) + 1
                    month = str(post.get("scheduled_resolve_time") or "")[:7] or "none"
                    if status == "closed":
                        resolve_months[month] = resolve_months.get(month, 0) + 1
                if status in ("closed", "resolved"):
                    for post in results:
                        question = post.get("question")
                        if isinstance(question, dict) and not score_fields(question) and details < 120:
                            # The list may leave out the bot's own scores; the single-post view carries them.
                            details += 1
                            detail = get(f"/posts/{post.get('id')}/")
                            if detail.status_code == 200:
                                post = detail.json()
                        if not shown_keys and isinstance(post.get("question"), dict):
                            mine = post["question"].get("my_forecasts")
                            print(
                                f"score keys: {sorted(score_fields(post['question']))} "
                                f"my_forecasts keys: {sorted(mine) if isinstance(mine, dict) else None}"
                            )
                            shown_keys = True
                        line = question_line(post)
                        scored = isinstance(post.get("question"), dict) and bool(score_fields(post["question"]))
                        if line and (status == "resolved" or scored):
                            print(f"{status} " + line)
                if len(results) < PAGE:
                    break
            counts[status] = seen
        print(f"our questions: {counts}")
        print(f"closed questions by scheduled resolve month: {dict(sorted(resolve_months.items()))}")

    print("tournaments our questions belong to (id slug name: count):")
    for key, count in sorted(project_ids.items()):
        print(f"  {key}: {count}")
    for key in sorted(project_ids):
        project_id = key.split(" ", 1)[0]
        if project_id not in (args.tournament or DEFAULT_TOURNAMENTS):
            print_leaderboard(f"/leaderboards/project/{project_id}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
