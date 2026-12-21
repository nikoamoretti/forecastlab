#!/usr/bin/env python3
"""Run the Metaculus FutureEval forecasting bot once (rule: forecastlab.metaculus_bot, docs/metaculus-bot.md).

  python scripts/metaculus_bot.py [--dry-run] [--tournament ID_OR_SLUG ...] [--max-questions N] [--print-details]

Forecasts binary, multiple choice, numeric and discrete questions.

Reads METACULUS_TOKEN, TAVILY_API_KEY and the model keys from the environment: OPENAI_API_KEY for OpenAI model ids
(gpt-...), OPENROUTER_API_KEY for vendor/model ids. Without METACULUS_TOKEN it prints one line and exits 0. Writes a run log JSON to --out-dir (never committed).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "forecasting"))

from forecastlab.metaculus_bot import (  # noqa: E402
    DEFAULT_MODEL,
    FALL_2026_TOURNAMENT,
    MINIBENCH_TOURNAMENT,
    RESEARCH_BACKENDS,
    RESEARCH_TAVILY,
    SUPPORTED_TYPES,
    RunConfig,
    run,
    write_run_log,
)


def print_details(log: dict[str, Any]) -> None:
    """One compact block per question: type, post id, title, mode, forecast, members, searches, cost, error."""
    print(
        f"open by type: {log.get('open_questions', {})} unsupported: {log.get('unsupported', {})} "
        f"already forecast: {log.get('already_forecasted', 0)} forecasts last 24h: {log.get('forecasts_last_24h', 0)} "
        f"spent last 24h: ${log.get('spent_last_24h_usd', 0):.2f} modes: {log.get('modes', {})} "
        f"usage: {log.get('usage', {})}"
    )
    for r in log.get("results", []):
        print(f"[{r['qtype']}] post {r['post_id']} {r['title'][:90]!r}")
        print(f"  mode={r['mode']} cost=${r['cost_usd']:.4f} posted={r['posted']}")
        if r.get("info"):
            print(f"  question: {r['info']}")
        print(f"  forecast: {r['forecast']}")
        for number, member in enumerate(r.get("members", []), start=1):
            print(f"  member {number}: {member}")
        if r.get("critic"):
            print(f"  critic: {r['critic']}")
        print(f"  searches: {r['searches']} in {r['search_passes']} pass(es)")
        for warning in r.get("warnings", []):
            print(f"  warning: {warning}")
        print(f"  error: {r['error'] or 'none'}")


def main(argv: list[str] | None = None) -> int:  # noqa: PLR0915
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="do everything except the forecast and comment POSTs")
    parser.add_argument(
        "--tournament",
        action="append",
        help=(
            f"tournament id or slug, repeatable or comma separated (default {FALL_2026_TOURNAMENT},{MINIBENCH_TOURNAMENT}; "
            "also 'bot-testing-area')"
        ),
    )
    parser.add_argument("--max-questions", type=int, default=15)
    parser.add_argument("--max-per-24h", type=int, default=60)
    parser.add_argument("--cost-ceiling", type=float, default=6.0, help="USD per run")
    parser.add_argument("--panel-size", type=int, default=3, help="independent forecasts per question in full mode")
    parser.add_argument(
        "--full-per-24h",
        type=int,
        default=30,
        help="questions answered in full mode per rolling 24 hours; later ones use lean mode",
    )
    parser.add_argument(
        "--daily-full-budget",
        type=float,
        default=4.0,
        help="USD: full mode until this much was spent in the last 24 hours (needs --state-file); then lean mode",
    )
    parser.add_argument("--question-workers", type=int, default=3, help="questions processed in parallel")
    parser.add_argument(
        "--include-forecasted", action="store_true", help="practice only: also forecast questions already forecast"
    )
    parser.add_argument("--types", default=",".join(SUPPORTED_TYPES), help="comma separated question types")
    parser.add_argument(
        "--state-file", default=None, help="JSON file with failure counts per question and the spend of recent runs"
    )
    parser.add_argument(
        "--reasoning-effort", default="medium", help="reasoning effort for full-mode forecasts; 'none' switches it off"
    )
    parser.add_argument("--followup-search-depth", default="basic", choices=["basic", "advanced"])
    parser.add_argument(
        "--research-backend",
        default=os.environ.get("METACULUS_BOT_RESEARCH_BACKEND") or RESEARCH_TAVILY,
        choices=list(RESEARCH_BACKENDS),
        help="tavily: planned queries on the Tavily key; openai-web: the research model searches the web itself",
    )
    parser.add_argument("--web-searches", type=int, default=10, help="openai-web: most searches per full-mode question")
    parser.add_argument("--web-searches-lean", type=int, default=4, help="openai-web: most searches per lean question")
    parser.add_argument(
        "--no-lenses", action="store_true", help="full mode: give every panel member the same prompt (no angles)"
    )
    parser.add_argument("--no-critic", action="store_true", help="full mode: skip the lead forecaster's review")
    parser.add_argument(
        "--critic-reasoning-effort", default="high", help="reasoning effort for the review; 'none' = off"
    )
    parser.add_argument("--print-details", action="store_true", help="print a block per question")
    parser.add_argument(
        "--model",
        default=os.environ.get("METACULUS_BOT_MODEL") or DEFAULT_MODEL,
        help="full-mode panel model: an OpenAI id (gpt-6.3-astra) goes to OpenAI, a vendor/model id to OpenRouter",
    )
    parser.add_argument(
        "--research-model",
        default=os.environ.get("METACULUS_BOT_RESEARCH_MODEL") or None,
        help="model for queries, notes and digest (default: --model)",
    )
    parser.add_argument(
        "--lean-model",
        default=os.environ.get("METACULUS_BOT_LEAN_MODEL") or None,
        help="model for the single lean-mode forecast (default: --model)",
    )
    parser.add_argument("--out-dir", default="data/local/metaculus-bot")
    args = parser.parse_args(argv)
    types = tuple(t.strip() for t in args.types.split(",") if t.strip())
    unknown = [t for t in types if t not in SUPPORTED_TYPES]
    if unknown or not types:
        parser.error(f"--types must be a comma separated subset of {','.join(SUPPORTED_TYPES)}")

    token = os.environ.get("METACULUS_TOKEN", "").strip()
    if not token:
        print("METACULUS_TOKEN not set; skipping")
        return 0
    defaults = [FALL_2026_TOURNAMENT, MINIBENCH_TOURNAMENT]
    tournaments = [t.strip() for raw in (args.tournament or defaults) for t in raw.split(",") if t.strip()]
    effort = args.reasoning_effort.strip().lower()
    critic_effort = args.critic_reasoning_effort.strip().lower()
    config = RunConfig(
        tournaments=tournaments or defaults,
        max_questions=args.max_questions,
        max_per_24h=args.max_per_24h,
        cost_ceiling_usd=args.cost_ceiling,
        dry_run=args.dry_run,
        model=args.model,
        research_model=args.research_model,
        lean_model=args.lean_model,
        panel_size=args.panel_size,
        full_per_24h=args.full_per_24h,
        daily_full_budget_usd=args.daily_full_budget,
        question_workers=args.question_workers,
        include_forecasted=args.include_forecasted,
        types=types,
        state_path=args.state_file,
        forecast_reasoning_effort=None if effort in ("", "none") else effort,
        research_backend=args.research_backend,
        web_searches_full=args.web_searches,
        web_searches_lean=args.web_searches_lean,
        panel_lenses=not args.no_lenses,
        critic=not args.no_critic,
        critic_reasoning_effort=None if critic_effort in ("", "none") else critic_effort,
        followup_search_depth=args.followup_search_depth,
    )
    log = run(
        config,
        metaculus_token=token,
        openrouter_key=os.environ.get("OPENROUTER_API_KEY", "").strip(),
        openai_key=os.environ.get("OPENAI_API_KEY", "").strip(),
        tavily_key=os.environ.get("TAVILY_API_KEY", "").strip(),
    )
    path = write_run_log(log, args.out_dir)
    done = [r for r in log["results"] if r.get("forecast") is not None]
    errors = [r for r in log["results"] if r.get("error")]
    usage = log.get("usage", {})
    print(
        f"{'dry run: ' if config.dry_run else ''}open binary={log.get('open_binary_questions', 0)} "
        f"forecast={len(done)} posted={sum(1 for r in done if r['posted'])} errors={len(errors)} "
        f"cost=${usage.get('cost_usd', 0):.4f} stopped={log.get('stopped', 'no')} "
        f"open={sum(log.get('open_questions', {}).values())} lean={sum(1 for r in log['results'] if r['mode'] == 'lean')} "
        f"log={path}"
    )
    if "searches_per_question" in log:
        # Printed whenever questions were up for forecasting: the weekly health check reads it.
        print(
            f"search credits left={log.get('search_credits_left')} searches per question={log['searches_per_question']}"
        )
    for r in errors:
        # One line per failed question, so the cause shows in the job log itself: the run-log artifact cannot be
        # downloaded from every place the weekly health check runs. Errors are already redacted and cut short.
        print(f"failed: [{r['qtype']}] post {r['post_id']} mode={r['mode']} error={r['error']}")
    if args.print_details:
        print_details(log)
    else:
        # One line per warning (web research that fell back to Tavily, a failed lead-forecaster review, a blocked
        # site cited), so the weekly health check can count them from the job log. Warnings are redacted and short.
        for r in log["results"]:
            for warning in r.get("warnings", []):
                print(f"warning: [{r['qtype']}] post {r['post_id']} {warning}")
    if log.get("skipped"):
        print(log["skipped"])
    if log.get("error"):
        print(log["error"])
    return 1 if log.get("fatal") else 0


if __name__ == "__main__":
    raise SystemExit(main())
