"""Print the bot's standing in the FutureEval tournaments: leaderboard rank and score, and its resolved questions.

Read-only: it only GETs from the Metaculus API with the bot's token (METACULUS_TOKEN) and prints ranks, scores,
counts and the outcomes of RESOLVED questions. It never prints the token, community predictions or open questions.
Run by .github/workflows/metaculus-standing.yml (push to ``claude/metaculus-standing-**``).
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

import httpx

BASE = "https://www.metaculus.com/api"
DEFAULT_TOURNAMENTS = ["33121", "minibench"]
LEADERBOARD_PATHS = ["/leaderboards/project/{t}/", "/leaderboards/project/{t}/?primary=true"]
WATCH = ("preseen",)  # bots we compare with (Preseen-Atlas, Preseen-Chestnut)
PAGE = 100


def entry_name(entry: dict[str, Any]) -> str:
    user = entry.get("user")
    if isinstance(user, dict):
        return str(user.get("username") or user.get("id") or "?")
    return str(entry.get("username") or entry.get("aggregation_method") or "?")


def entry_user_id(entry: dict[str, Any]) -> int | None:
    user = entry.get("user")
    if isinstance(user, dict) and isinstance(user.get("id"), int):
        return user["id"]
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tournament", action="append", help="tournament id or slug (repeatable)")
    args = parser.parse_args(argv)
    token = os.environ.get("METACULUS_TOKEN", "").strip()
    if not token:
        print("standing: METACULUS_TOKEN is not set; nothing to do")
        return 0
    client = httpx.Client(
        headers={"Authorization": f"Token {token}", "Accept-Language": "en"}, timeout=40, follow_redirects=True
    )

    me_id: int | None = None
    me_name: str | None = None
    response = client.get(f"{BASE}/users/me/")
    if response.status_code == 200:
        body = response.json()
        me_id = body.get("id") if isinstance(body.get("id"), int) else None
        me_name = body.get("username")
    print(f"me: status={response.status_code} id={me_id} name={me_name}")

    for tournament in args.tournament or DEFAULT_TOURNAMENTS:
        print(f"== tournament {tournament}")
        for template in LEADERBOARD_PATHS:
            path = template.format(t=tournament)
            response = client.get(f"{BASE}{path}")
            print(f"leaderboard {path}: status={response.status_code}")
            if response.status_code == 200:
                try:
                    data = response.json()
                except ValueError:
                    print("leaderboard: not JSON")
                    continue
                if isinstance(data, dict):
                    for line in leaderboard_summary(data, me_id, me_name):
                        print(line)
                break

        counts: dict[str, int] = {}
        details = 0
        shown_keys = False
        for status in ("open", "closed", "resolved"):
            if me_id is None:
                break
            seen = 0
            for page in range(20):
                response = client.get(
                    f"{BASE}/posts/",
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
                if status == "resolved":
                    for post in results:
                        question = post.get("question")
                        if isinstance(question, dict) and not score_fields(question) and details < 60:
                            # The list may leave out the bot's own scores; the single-post view carries them.
                            details += 1
                            detail = client.get(f"{BASE}/posts/{post.get('id')}/")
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
                        if line:
                            print(line)
                if len(results) < PAGE:
                    break
            counts[status] = seen
        print(f"our questions: {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
