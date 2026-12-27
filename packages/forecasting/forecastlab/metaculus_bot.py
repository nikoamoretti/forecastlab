"""Forecasting bot for the Metaculus FutureEval tournament: binary, multiple choice, numeric and discrete questions.

API facts come from the official ``forecasting-tools`` SDK (``helpers/metaculus_client.py`` v0.3.7):

* base ``https://www.metaculus.com/api``, header ``Authorization: Token <token>``
* ``GET /posts/?tournaments=<id|slug>&statuses=open&forecast_type=<type>&limit&offset&order_by`` (``forecast_type``
  repeated once per supported type)
* ``POST /questions/forecast/`` with ``[{"question": <question id>, "source": "api", ...}]`` where ``...`` is
  ``probability_yes`` (binary), ``probability_yes_per_category`` (multiple choice, keyed by the exact option labels)
  or ``continuous_cdf`` (numeric and discrete; see :mod:`forecastlab.metaculus_cdf`)
* ``POST /comments/create/`` with ``{"on_post": <post id>, "text", "is_private": true, "included_forecast": true}``

The forecaster only ever sees an allowlisted view of the question (:func:`build_question_view`) plus a research
digest built from searches that exclude forecasting and prediction-market sites. No aggregate, community
prediction, forecaster count or price reaches a model. Nothing is posted that has not passed validation.
"""

from __future__ import annotations

import calendar
import json
import math
import os
import re
import statistics
import tempfile
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

import httpx

from forecastlab.hashing import redact_secrets
from forecastlab.metaculus_cdf import (
    CdfError,
    NumericBounds,
    average_cdfs,
    build_cdf,
    cdf_percentile_value,
    validate_cdf,
)
from forecastlab.question_interest import unwanted

DEFAULT_OPENAI_BASE = "https://api.openai.com/v1"
DEFAULT_OPENROUTER_BASE = "https://openrouter.ai/api/v1"

METACULUS_BASE = "https://www.metaculus.com/api"
TAVILY_URL = "https://api.tavily.com/search"
FALL_2026_TOURNAMENT = "33121"  # slug fall-futureeval-2026
MINIBENCH_TOURNAMENT = "minibench"
TESTING_TOURNAMENT = "bot-testing-area"
DEFAULT_MODEL = (
    "anthropic/claude-sonnet-5.5"  # OpenRouter slug (listed 2026-11-28); override with --model / METACULUS_BOT_MODEL
)
MIN_PROBABILITY = 0.01
MAX_PROBABILITY = 0.99
PAGE_SIZE = 100
MAX_PAGES = 5
SUPPORTED_TYPES = ("binary", "multiple_choice", "numeric", "discrete")
NUMERIC_TYPES = ("numeric", "discrete")
SUMMARY_PERCENTILES = (5, 25, 50, 75, 95)
MAX_FAILURES_PER_QUESTION = 3
SPEND_HISTORY_HOURS = 48
MODE_FULL = "full"
MODE_LEAN = "lean"
# Used only when OpenRouter reports no cost: USD per million tokens (input, output), OpenRouter list price for
# anthropic/claude-sonnet-5.5 on 2026-11-28.
FALLBACK_RATE_PER_MTOK = (2.0, 10.0)
REASONING_FALLBACK_MAX_TOKENS = 2500
# A model id that names an OpenAI model (``gpt-6.3-astra``, ``o3``) is called directly at api.openai.com with the
# OPENAI_API_KEY; an id with a vendor prefix (``anthropic/claude-sonnet-5.5``) goes through OpenRouter. OpenAI sends no
# cost, so spend is counted from these list prices (USD per million input and output tokens, read 2026-12-20; cached
# input is counted at the full rate). An OpenAI model not listed counts at the dearest rate here, so caps err safe.
OPENAI_RATES_PER_MTOK: dict[str, tuple[float, float]] = {
    "gpt-6.3-astra": (8.0, 40.0),
    "gpt-6.2-astra": (8.0, 40.0),
    "gpt-6-astra": (10.0, 50.0),
    "gpt-6.2-sol": (2.0, 10.0),
    "gpt-6.1-sol": (2.0, 10.0),
    "gpt-6.1-terra": (1.0, 5.0),
    "gpt-6-luna": (0.1, 0.5),
}
OPENAI_UNKNOWN_RATE_PER_MTOK = (10.0, 50.0)
# OpenAI's reasoning models take no temperature and count reasoning tokens against max_completion_tokens: a call that
# asks for no reasoning runs at low effort, and every call gets this much room on top of its answer's token limit.
OPENAI_LOW_EFFORT = "low"
OPENAI_REASONING_HEADROOM_TOKENS = 4000
# Research backends. "tavily": planned queries on the Tavily key (free plan, 1,000 credits a month). "openai-web": the
# research model searches the web itself through OpenAI's Responses API web search tool, with forecasting and
# prediction-market sites blocked (EXCLUDED_DOMAINS); Tavily is the fallback when that call fails. Search content is
# billed as input tokens (counted from usage); each search call is also counted at this fee, an estimate on the high
# side of OpenAI's per-call price.
RESEARCH_TAVILY = "tavily"
RESEARCH_OPENAI_WEB = "openai-web"
RESEARCH_BACKENDS = (RESEARCH_TAVILY, RESEARCH_OPENAI_WEB)
OPENAI_WEB_SEARCH_FEE_USD = 0.025
WEB_NOTES_MAX_OUTPUT_TOKENS = 6000
# Tavily bills in credits: 1 per basic search, 2 per advanced one, $0.008 a credit at the pay-as-you-go price
# (2026-12-08). Counted as spend so the daily budget covers searches as well as model calls.
SEARCH_FEE_USD = {"basic": 0.008, "advanced": 0.016}
SEARCH_CREDITS = {"basic": 1, "advanced": 2}
TAVILY_USAGE_URL = "https://api.tavily.com/usage"
# Search credits one question may use: full mode plans 5 queries and up to 3 follow-ups; a question is not started
# with fewer than MIN_SEARCHES credits left.
MAX_SEARCHES = 8
MIN_SEARCHES = 3

# Forecasting and prediction-market sites: searches never return them, so their odds cannot leak into research.
EXCLUDED_DOMAINS = [
    "metaculus.com",
    "polymarket.com",
    "manifold.markets",
    "kalshi.com",
    "predictit.org",
    "goodjudgment.com",
    "gjopen.com",
    "insightprediction.com",
    "betfair.com",
    "smarkets.com",
    "augur.net",
    "hypermind.com",
    "infer-pub.com",
    "forecastex.com",
    "limitless.exchange",
    "myriad.markets",
    "futuur.com",
    "oddschecker.com",
]

# The only question fields a model may see (Metaculus question json key -> view key). Question type, options, unit
# and bounds are added by build_question_view from their own fields.
QUESTION_VIEW_FIELDS = {
    "title": "title",
    "description": "description",
    "resolution_criteria": "resolution_criteria",
    "fine_print": "fine_print",
    "open_time": "open_time",
    "scheduled_close_time": "close_time",
    "scheduled_resolve_time": "scheduled_resolve_time",
}

PERCENTILE_KEYS = ("2.5", "5", "10", "20", "30", "40", "50", "60", "70", "80", "90", "95", "97.5")

TYPE_LABELS = {
    "binary": "yes/no",
    "multiple_choice": "multiple choice (exactly one option will be the outcome)",
    "numeric": "numeric (a number in the stated unit)",
    "discrete": "discrete numeric (a whole-number count or a value from a short list, in the stated unit)",
}

QUERY_FOCUS = {
    "binary": "the facts that decide a yes/no outcome",
    "multiple_choice": "the evidence for and against each of the options",
    "numeric": "dated source readings, reference units, matched-horizon changes and tail events",
    "discrete": "the latest observed values of the quantity, its trend and its usual range",
}

DIGEST_FOCUS = {
    "binary": "key current facts, relevant dates and deadlines, base rates and historical analogues, and what could change the outcome",
    "multiple_choice": "the evidence for and against each option (name every option), relevant dates and deadlines, base rates and historical analogues, and what could change the outcome",
    "numeric": "the latest observed value or values with their dates, the recent trend, the historical range or volatility, upcoming scheduled releases or events, and what could move the number",
    "discrete": "the latest observed value or values with their dates, the recent trend, the historical range or volatility, upcoming scheduled releases or events, and what could move the number",
}

PLAN_PROMPT = """You help a forecaster research a question. Today is {today}.
Write exactly 5 web search queries that would surface {focus}. Cover, one query each: (1) the current state of
affairs; (2) the latest data release or the official source named in the resolution criteria; (3) scheduled dates
and deadlines that matter; (4) history and base rates; (5) what could change the outcome. Search for facts and
data, never for forecasts, odds, or prediction markets. Return JSON only: {{"queries": ["...", "..."]}}

{question}
"""

LEAN_QUERY_PROMPT = """You help a forecaster research a question. Today is {today}.
Write 3 to 4 web search queries that would surface {focus}: the current state of affairs, recent news, scheduled
events and dates, and historical base rates. Search for facts and data, never for forecasts, odds, or prediction
markets. Return JSON only: {{"queries": ["...", "..."]}}

{question}
"""

NOTES_PROMPT = """You write research notes for a forecaster. Today is {today}.
Use only the search results below. Write at most 500 words of notes: facts with their dates and source URLs.
Drop any probability, odds, price or forecast that comes from a prediction market, betting site or forecasting
platform or aggregator (Metaculus, Polymarket, Manifold, Kalshi, PredictIt, Good Judgment and the like); mention
nothing of them. Then name up to 3 follow-up web search queries for what is still missing (fresh data, the exact
official source, a date you could not find); leave the list empty if nothing important is missing.
Return JSON only: {{"notes": "<the notes>", "follow_up_queries": ["...", "..."]}}

{question}

SEARCH RESULTS
{results}
"""

WEB_RESEARCH_PROMPT = """You research a forecasting question for a forecaster. Today is {today}.
Search the web for {focus}. Run at least {min_searches} separate searches, one for each item below, and more where
a fact is missing or stale. Find, with dates: the current state of affairs and the latest developments; the official
data, source or statement the resolution criteria name, at its latest release; events through the outcome deadline
in the resolution criteria; history and base rates for similar past cases; and what could change the outcome.
Read the resolution criteria and fine print closely and research exactly what decides them. Never use or report
forecasting or prediction-market sites or their odds (Metaculus, Polymarket, Manifold, Kalshi, PredictIt, Good
Judgment and the like). Write research notes of at most {words} words: facts with their dates and source URLs, then
what is still unknown or conflicting. Give no forecast and no probability.

{question}
"""

DIGEST_PROMPT = """You write the research digest for a forecaster. Today is {today}.
Use only the {evidence_name} below. Write at most {words} words covering: {focus}. Cite sources by URL.
Drop any probability, odds, price or forecast that comes from a prediction market, betting site or forecasting
platform or aggregator (Metaculus, Polymarket, Manifold, Kalshi, PredictIt, Good Judgment and the like); mention
nothing of them. Say plainly when the results are thin or conflicting.

{question}

{evidence}
"""

FORECAST_COMMON = """You are a careful superforecaster. Today is {today}.
You see only the question and a research digest. The question is still open: never answer as if it were already
decided, even when the digest suggests the outcome is nearly settled, and stay inside the allowed range of answers.
Use the event window in the resolution criteria. Forecast submission closes earlier in many tournaments.
Check the time zone, exact threshold and source. Start with a matched base rate, adjust for reliable evidence
and state what is unknown.
"""

BINARY_FORECAST_TAIL = """Test both YES and NO. Distinguish an official claim from the underlying event. Check all qualifying paths,
including repeat opportunities, before assigning a low probability. Reserve extremes for strong evidence.

Return JSON only, with the reasoning first and the number after it:
{"reasoning": "<concise reasoning, under 180 words>", "probability": <number between 0.01 and 0.99, the chance the question resolves YES>}
"""

MC_FORECAST_TAIL = """Check how often the leader changes over this horizon. Account for new entrants and pooled options.
Before assigning near-zero mass, identify what would actually rule that option out.

Return JSON only, with the reasoning first and the numbers after it. Use every option exactly as written, give each
a probability between 0 and 1, and make them sum to 1:
{"reasoning": "<concise reasoning, under 180 words>", "probabilities": {"<option exactly as written>": <0-1>, "...": <0-1>}}
"""

NUMERIC_FORECAST_TAIL = """Anchor to the latest observation and estimate changes over comparable time windows in the same units.
Check both tails against historical changes and scheduled shocks. For water levels check upstream trends,
inflows, releases and travel time. Account for shared source uncertainty.

Give values in the question's unit as plain numbers: no scientific notation, no thousands separators, no unit
strings. Values must be strictly increasing from the 2.5th to the 97.5th percentile.

Return JSON only, with the reasoning first and the numbers after it:
{"reasoning": "<concise reasoning, under 180 words>", "percentiles": {"2.5": <v>, "5": <v>, "10": <v>, "20": <v>, "30": <v>, "40": <v>, "50": <v>, "60": <v>, "70": <v>, "80": <v>, "90": <v>, "95": <v>, "97.5": <v>}}
"""


# Full-mode panel members each get one angle, so the panel is three different looks at the question rather than
# three copies of one (without them the members came out nearly identical, practice run 2026-12-20).
PANEL_LENSES = (
    (
        "outside view",
        "Your angle: the OUTSIDE VIEW. Before anything else, name the reference class of similar past cases, estimate "
        "how often they turned out each way, and start from that base rate; then adjust only for evidence specific to "
        "this question.",
    ),
    (
        "inside view",
        "Your angle: the INSIDE VIEW. Work out exactly what has to happen, by whom and by when, for each outcome under "
        "the resolution criteria. Estimate each step conditional on earlier steps and check exceptions.",
    ),
    (
        "red team",
        "Your angle: the RED TEAM. First state the answer most forecasters would give, then make the strongest case "
        "that it is wrong (a misread criterion, a stale fact in the digest, a deadline closer or further than it "
        "looks), and only then give your own forecast.",
    ),
)

CRITIC_PROMPT = """You are the lead forecaster reviewing a panel. Today is {today}. The question is still open: never
answer as if it were already decided, and stay inside the allowed range of answers.
Below are the question, the research digest the panel used, and {count} independent forecasts with their reasoning.
Check the event window in the resolution criteria separately from submission and adjudication dates.
Verify thresholds, units, fine print, base rates and arithmetic. Flag shared assumptions unsupported by the digest. Name the most important errors or omissions, then give your own final forecast. Do not simply
average the panel: move away from it only where an argument is better supported.
"""

FORECAST_TAILS = {
    "binary": BINARY_FORECAST_TAIL,
    "multiple_choice": MC_FORECAST_TAIL,
    "numeric": NUMERIC_FORECAST_TAIL,
    "discrete": NUMERIC_FORECAST_TAIL,
}


def build_forecast_prompt(qtype: str, rendered: str, digest: str, today: str, lens: str | None = None) -> str:
    angle = f"{lens}\n\n" if lens else ""
    return (
        FORECAST_COMMON.format(today=today)
        + f"\n{rendered}\n\nRESEARCH DIGEST\n{digest}\n\n"
        + angle
        + FORECAST_TAILS[qtype]
    )


def build_critic_prompt(qtype: str, rendered: str, digest: str, today: str, panel: list[tuple[str, str, str]]) -> str:
    """``panel``: (angle, forecast summary, reasoning) for each usable member."""
    lines = [
        f"Forecaster {number} ({angle}): {summary}\nReasoning: {reasoning.strip() or '(none)'}"
        for number, (angle, summary, reasoning) in enumerate(panel, start=1)
    ]
    return (
        CRITIC_PROMPT.format(today=today, count=len(panel))
        + f"\n{rendered}\n\nRESEARCH DIGEST\n{digest}\n\nPANEL FORECASTS\n"
        + "\n\n".join(lines)
        + "\n\n"
        + FORECAST_TAILS[qtype]
    )


class MetaculusBotError(Exception):
    pass


class CreditUnavailable(MetaculusBotError):
    """Provider-wide billing failure, independent of question quality."""


def check_credit(response: httpx.Response) -> None:
    if response.status_code == 402:
        raise CreditUnavailable("HTTP 402: provider credits unavailable")
    if response.status_code in (403, 429):
        try:
            body = response.json()
        except ValueError:
            return
        error = body.get("error") if isinstance(body, dict) else None
        codes = ("insufficient_quota", "billing_hard_limit_reached", "insufficient_credits")
        if isinstance(error, dict) and (error.get("code") in codes or error.get("type") in codes):
            raise CreditUnavailable("provider quota exhausted")


@dataclass
class Question:
    post_id: int
    question_id: int
    url: str
    view: dict[str, Any]
    already_forecasted: bool
    forecast_times: list[float] = field(default_factory=list)
    qtype: str = "binary"
    title: str = ""
    options: list[str] = field(default_factory=list)
    bounds: NumericBounds | None = None

    @property
    def close_timestamp(self) -> float | None:
        closes = _parse_time(self.view.get("close_time"))
        return closes.timestamp() if closes else None


@dataclass
class CostTracker:
    ceiling_usd: float
    spent_usd: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    calls: int = 0
    reasoning_fallbacks: int = 0
    searches: int = 0
    search_usd: float = 0.0
    credit_pause: threading.Event = field(default_factory=threading.Event, repr=False, compare=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    @property
    def exceeded(self) -> bool:
        return self.spent_usd >= self.ceiling_usd

    def add(self, cost: float, prompt_tokens: int = 0, completion_tokens: int = 0) -> None:
        with self._lock:
            self.spent_usd += cost
            self.prompt_tokens += prompt_tokens
            self.completion_tokens += completion_tokens
            self.calls += 1

    def add_search(self, fee: float) -> None:
        with self._lock:
            self.spent_usd += fee
            self.search_usd += fee
            self.searches += 1

    def note_reasoning_fallback(self) -> None:
        with self._lock:
            self.reasoning_fallbacks += 1


@dataclass
class QuestionResult:
    post_id: int
    question_id: int
    title: str
    qtype: str = "binary"
    mode: str = ""
    probability: float | None = None
    forecast: Any = None
    posted: bool = False
    dry_run: bool = False
    deferred: bool = False
    error: str | None = None
    queries: list[str] = field(default_factory=list)
    searches: int = 0
    search_passes: int = 0
    search_budget: int = MAX_SEARCHES  # search credits this question may use (see searches_per_question)
    members: list[dict[str, Any]] = field(default_factory=list)
    critic: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)
    info: dict[str, Any] = field(default_factory=dict)
    cost_usd: float = 0.0


@dataclass
class RunConfig:
    tournaments: list[str] = field(default_factory=lambda: [FALL_2026_TOURNAMENT, MINIBENCH_TOURNAMENT])
    max_questions: int = 15
    max_per_24h: int = 60
    cost_ceiling_usd: float = 6.0
    dry_run: bool = False
    model: str = DEFAULT_MODEL  # full-mode panel forecasts
    research_model: str | None = None  # queries, notes and digest; None = model
    lean_model: str | None = None  # the single lean-mode forecast; None = model
    queries_max_tokens: int = 400
    digest_max_tokens: int = 1500
    notes_max_tokens: int = 1500
    forecast_max_tokens: int = 8000  # FULL mode panel calls (reasoning tokens count against it)
    lean_forecast_max_tokens: int = 1800
    search_results_per_query: int = 5
    panel_size: int = 3
    full_per_24h: int = 30
    daily_full_budget_usd: float = 4.0  # full mode until this much was spent in the last 24 hours (state file)
    question_workers: int = 3
    include_forecasted: bool = False
    types: Sequence[str] = SUPPORTED_TYPES
    state_path: str | None = None
    forecast_reasoning_effort: str | None = "medium"
    followup_search_depth: str = "basic"
    research_backend: str = RESEARCH_TAVILY  # RESEARCH_BACKENDS; the workflows choose openai-web
    web_searches_full: int = 6  # openai-web: most search calls in one research pass, full mode
    web_searches_lean: int = 4
    panel_lenses: bool = False  # full mode: give each panel member one angle (PANEL_LENSES); the script turns it on
    critic: bool = False  # full mode: a lead forecaster reviews the panel (CRITIC_PROMPT); the script turns it on
    critic_reasoning_effort: str | None = "high"


@dataclass
class Member:
    """One panel forecast: parsed and validated, or an error."""

    ok: bool
    reasoning: str = ""
    probability: float | None = None
    option_probs: dict[str, float] | None = None
    percentiles: dict[float, float] | None = None
    cdf: list[float] | None = None
    error: str | None = None
    reasoning_fallback: bool = False


@dataclass
class Forecast:
    """The final, validated forecast for one question plus how it was made."""

    qtype: str
    probability: float | None = None
    option_probs: dict[str, float] | None = None
    cdf: list[float] | None = None
    reasoning: str = ""
    digest: str = ""
    mode: str = MODE_FULL
    members: list[Member] = field(default_factory=list)
    used: int = 0
    asked: int = 0
    searches: int = 0
    passes: int = 1
    critic: Member | None = None  # the lead forecaster's review, when it ran and passed validation
    lensed: bool = False  # panel members each had one of PANEL_LENSES

    def payload(self) -> float | dict[str, float] | list[float]:
        if self.qtype == "binary" and self.probability is not None:
            return self.probability
        if self.qtype == "multiple_choice" and self.option_probs is not None:
            return self.option_probs
        if self.cdf is not None:
            return self.cdf
        raise MetaculusBotError("no forecast to post")


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def format_number(value: float) -> str:
    """Plain decimal text: never scientific notation, no trailing zeros."""
    text = format(Decimal(repr(float(value))), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def format_value(value: float) -> str:
    """A forecast value rounded to 6 significant digits, as plain text."""
    return format_number(float(f"{value:.6g}"))


def parse_numeric_bounds(question_json: dict[str, Any]) -> NumericBounds | None:
    """Bounds of a numeric or discrete question as the SDK reads them; None when anything is unusable."""
    scaling = question_json.get("scaling")
    if not isinstance(scaling, dict):
        return None
    raw_min: Any = scaling.get("range_min")
    raw_max: Any = scaling.get("range_max")
    if not _is_number(raw_min) or not _is_number(raw_max) or not raw_min < raw_max:
        return None
    range_min, range_max = float(raw_min), float(raw_max)
    zero_point = scaling.get("zero_point")
    if zero_point is not None:
        if not _is_number(zero_point) or range_min <= zero_point:
            return None
    count = scaling.get("inbound_outcome_count")
    if count is None:
        count = 200
    if isinstance(count, float) and count.is_integer():
        count = int(count)
    if isinstance(count, bool) or not isinstance(count, int) or not 2 <= count <= 1000:
        return None
    flags: list[bool] = []
    for key in ("open_lower_bound", "open_upper_bound"):
        flag = question_json.get(key, True)  # missing means open, as in the SDK
        if not isinstance(flag, bool):
            return None
        flags.append(flag)
    nominal_min, nominal_max = scaling.get("nominal_min"), scaling.get("nominal_max")
    unit = question_json.get("unit")
    return NumericBounds(
        range_min=float(range_min),
        range_max=float(range_max),
        zero_point=float(zero_point) if zero_point is not None else None,
        open_lower=flags[0],
        open_upper=flags[1],
        cdf_size=count + 1,
        nominal_min=float(nominal_min) if nominal_min is not None and _is_number(nominal_min) else None,
        nominal_max=float(nominal_max) if nominal_max is not None and _is_number(nominal_max) else None,
        unit=unit.strip() if isinstance(unit, str) and unit.strip() else None,
    )


def parse_options(question_json: dict[str, Any]) -> list[str] | None:
    options = question_json.get("options")
    if not isinstance(options, list) or len(options) < 2:
        return None
    if not all(isinstance(o, str) and o.strip() for o in options):
        return None
    if len({o.strip().casefold() for o in options}) != len(options):
        return None
    return list(options)


def bound_messages(bounds: NumericBounds) -> tuple[str, str]:
    """(upper, lower) bound sentences worded like the SDK's _create_upper_and_lower_bound_messages."""
    upper = bounds.nominal_max if bounds.nominal_max is not None else bounds.range_max
    lower = bounds.nominal_min if bounds.nominal_min is not None else bounds.range_min
    unit = bounds.unit or ""
    if bounds.open_upper:
        upper_message = (
            f"The question creator thinks the number is likely not higher than {format_number(upper)} {unit}."
        )
    else:
        upper_message = f"The outcome can not be higher than {format_number(upper)} {unit}."
    if bounds.open_lower:
        lower_message = (
            f"The question creator thinks the number is likely not lower than {format_number(lower)} {unit}."
        )
    else:
        lower_message = f"The outcome can not be lower than {format_number(lower)} {unit}."
    return upper_message.replace(" .", "."), lower_message.replace(" .", ".")


def build_question_view(question_json: dict[str, Any], today: datetime | None = None) -> dict[str, Any]:
    """Allowlisted fields only. Anything else in the API payload (aggregations, counts, scores) is dropped."""
    today = today or datetime.now(UTC)
    view: dict[str, Any] = {"today": today.date().isoformat()}
    for source_key, view_key in QUESTION_VIEW_FIELDS.items():
        value = question_json.get(source_key)
        if isinstance(value, str) and value.strip():
            view[view_key] = value.strip()
    qtype = question_json.get("type")
    if qtype in SUPPORTED_TYPES:
        view["question_type"] = qtype
    if qtype == "multiple_choice":
        options = parse_options(question_json)
        if options:
            view["options"] = [o.strip() for o in options]
    elif qtype in NUMERIC_TYPES:
        bounds = parse_numeric_bounds(question_json)
        if bounds:
            if bounds.unit:
                view["unit"] = bounds.unit
            view["upper_bound_message"], view["lower_bound_message"] = bound_messages(bounds)
    return view


def render_question_view(view: dict[str, Any]) -> str:
    labels = [
        ("title", "QUESTION"),
        ("question_type", "QUESTION TYPE"),
        ("description", "BACKGROUND"),
        ("resolution_criteria", "RESOLUTION CRITERIA"),
        ("fine_print", "FINE PRINT"),
        ("options", "OPTIONS (use exactly these labels)"),
        ("unit", "UNIT OF THE ANSWER"),
        ("lower_bound_message", "LOWER BOUND"),
        ("upper_bound_message", "UPPER BOUND"),
        ("open_time", "OPENED"),
        ("close_time", "FORECAST SUBMISSION CLOSES"),
        ("scheduled_resolve_time", "SCHEDULED TO RESOLVE"),
    ]
    blocks = []
    for key, label in labels:
        if key not in view:
            continue
        value = view[key]
        if key == "question_type":
            value = TYPE_LABELS.get(str(value), str(value))
        elif key == "options":
            value = "\n".join(f"- {option}" for option in value)
        blocks.append(f"{label}:\n{value}")
    return "\n\n".join(blocks)


def _extract_json_object(text: str) -> dict[str, Any] | None:
    candidates = [text.strip()]
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fenced:
        candidates.append(fenced.group(1))
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    return None


def parse_forecast_json(text: str) -> tuple[float, str]:
    """Pull {probability, reasoning} out of a model reply; clip the probability to [0.01, 0.99]."""
    data = _extract_json_object(text)
    if data is not None and "probability" in data:
        probability = _coerce_probability(data["probability"])
        if probability is not None:
            return probability, str(data.get("reasoning") or "").strip()
    match = re.search(r'"?probability"?\s*[:=]\s*"?([0-9.]+%?)', text)
    if match:
        probability = _coerce_probability(match.group(1))
        if probability is not None:
            return probability, text.strip()
    raise MetaculusBotError("could not parse a probability from the model reply")


def _coerce_probability(value: Any) -> float | None:
    try:
        if isinstance(value, str):
            value = value.strip()
            number = float(value[:-1]) / 100 if value.endswith("%") else float(value)
        else:
            number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    if number > 1.0:  # a percentage such as 35
        number /= 100
    return min(MAX_PROBABILITY, max(MIN_PROBABILITY, number))


def _coerce_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip().replace(",", "").replace(" ", "")
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def parse_multiple_choice_json(text: str, options: list[str]) -> tuple[dict[str, float], str]:
    """Option probabilities from a reply, normalised to sum 1. Raises MetaculusBotError when unusable."""
    data = _extract_json_object(text)
    if data is None or not isinstance(data.get("probabilities"), dict):
        raise MetaculusBotError("reply has no probabilities object")
    exact = {option.strip(): option for option in options}
    folded = {option.strip().casefold(): option for option in options}
    found: dict[str, float] = {}
    for key, raw in data["probabilities"].items():
        label = str(key).strip()
        option = exact.get(label) or folded.get(label.casefold())
        if option is None:
            continue  # unknown keys are ignored
        value = raw
        if isinstance(raw, str) and raw.strip().endswith("%"):
            percent = _coerce_number(raw.strip()[:-1])
            value = percent / 100 if percent is not None else None
        number = _coerce_number(value)
        if number is None or number < 0:
            raise MetaculusBotError(f"bad probability for option {option!r}")
        if option in found:
            raise MetaculusBotError(f"option {option!r} given twice")
        found[option] = number
    values = {option: found.get(option, 0.0) for option in options}  # a missing option counts as 0
    total = sum(values.values())
    if 90.0 <= total <= 110.0:  # given as percentages
        values = {option: value / 100.0 for option, value in values.items()}
        total /= 100.0
    if not 0.9 <= total <= 1.1:
        raise MetaculusBotError(f"option probabilities sum to {total:.3f}, expected about 1")
    return {option: value / total for option, value in values.items()}, str(data.get("reasoning") or "").strip()


_PERCENTILE_KEY = re.compile(r"^\s*(?:p|percentile)?\s*([0-9]*\.?[0-9]+)\s*%?\s*$", re.IGNORECASE)


def parse_percentiles_json(text: str) -> tuple[dict[float, float], str]:
    """Percentile map from a reply; keys may be "2.5", 2.5 or "p2.5". Needs at least 5 valid points."""
    data = _extract_json_object(text)
    if data is None or not isinstance(data.get("percentiles"), dict):
        raise MetaculusBotError("reply has no percentiles object")
    points: dict[float, float] = {}
    for key, raw in data["percentiles"].items():
        match = _PERCENTILE_KEY.match(str(key))
        number = _coerce_number(raw)
        if not match or number is None:
            continue
        percent = float(match.group(1))
        if not 0.0 < percent < 100.0 or percent in points:
            continue
        points[percent] = number
    if len(points) < 5:
        raise MetaculusBotError(f"only {len(points)} usable percentiles, need at least 5")
    return points, str(data.get("reasoning") or "").strip()


def parse_queries(text: str, limit: int = 4) -> list[str]:
    data = _extract_json_object(text)
    raw = data.get("queries", []) if data else []
    if not isinstance(raw, list):
        raw = []
    queries = [q.strip() for q in raw if isinstance(q, str) and q.strip()]
    return queries[:limit]


def parse_notes(text: str, limit: int = 3) -> tuple[str, list[str]]:
    """(notes, follow-up queries). When the JSON cannot be parsed the raw text is the notes and there are none."""
    data = _extract_json_object(text)
    if data is None or not isinstance(data.get("notes"), str):
        return text.strip(), []
    follow = data.get("follow_up_queries")
    queries = [q.strip() for q in follow if isinstance(q, str) and q.strip()] if isinstance(follow, list) else []
    return data["notes"].strip(), queries[:limit]


class MetaculusClient:
    def __init__(
        self, token: str, client: httpx.Client, base_url: str = METACULUS_BASE, retry_pause: float = 2.0
    ) -> None:
        self.token = token
        self.client = client
        self.base_url = base_url.rstrip("/")
        self.retry_pause = retry_pause

    def _post_with_retry(self, url: str, payload: Any, attempts: int = 3) -> None:
        """POST. Network errors, 429 and 5xx are retried after a short pause; any other 4xx is raised at once
        (a rejected forecast will not get better by resending it)."""
        last: Exception | None = None
        for attempt in range(attempts):
            try:
                response = self.client.post(url, json=payload, headers=self._headers())
                if response.status_code != 429 and response.status_code < 500:
                    response.raise_for_status()
                    return
                last = httpx.HTTPStatusError(
                    f"HTTP {response.status_code}", request=response.request, response=response
                )
            except httpx.TransportError as exc:
                last = exc
            if attempt + 1 < attempts:
                time.sleep(self.retry_pause * (attempt + 1))
        if last is None:  # attempts < 1
            raise MetaculusBotError("no attempt was made")
        raise last

    def _headers(self) -> dict[str, str]:
        headers = {"Accept-Language": "en"}
        if self.token:
            headers["Authorization"] = f"Token {self.token}"
        return headers

    def list_open_questions(
        self,
        tournament: str,
        today: datetime | None = None,
        types: Sequence[str] = SUPPORTED_TYPES,
        unsupported: dict[str, int] | None = None,
    ) -> list[Question]:
        questions: list[Question] = []
        wanted = [t for t in SUPPORTED_TYPES if t in types]
        if not wanted:
            return questions
        for page in range(MAX_PAGES):
            response = self.client.get(
                f"{self.base_url}/posts/",
                params={
                    "tournaments": tournament,
                    "statuses": "open",
                    "forecast_type": wanted,
                    "limit": PAGE_SIZE,
                    "offset": page * PAGE_SIZE,
                    "order_by": "-published_time",
                    "with_cp": "true",
                },
                headers=self._headers(),
            )
            response.raise_for_status()
            results = response.json().get("results") or []
            for post in results:
                question = self.parse_post(post, today, types, unsupported)
                if question is not None:
                    questions.append(question)
            if len(results) < PAGE_SIZE:
                break
        return questions

    @staticmethod
    def parse_post(  # noqa: C901
        post: dict[str, Any],
        today: datetime | None = None,
        types: Sequence[str] = SUPPORTED_TYPES,
        unsupported: dict[str, int] | None = None,
    ) -> Question | None:
        """Plain open questions of a supported type only. Groups, conditionals, notebooks and anything unclear are
        skipped, and counted by type string in ``unsupported`` so the run log shows if one ever appears."""

        def skip(kind: str) -> None:
            if unsupported is not None:
                unsupported[kind] = unsupported.get(kind, 0) + 1

        for kind in ("notebook", "group_of_questions", "conditional"):
            if post.get(kind):
                skip(kind)
                return None
        question_json = post.get("question")
        if not isinstance(question_json, dict):
            skip("no_question")
            return None
        if question_json.get("status") != "open":
            return None
        qtype = question_json.get("type")
        if qtype not in SUPPORTED_TYPES:
            skip(str(qtype))
            return None
        if qtype not in types:
            return None
        post_id, question_id = post.get("id"), question_json.get("id")
        options: list[str] = []
        bounds: NumericBounds | None = None
        valid = isinstance(post_id, int) and isinstance(question_id, int)
        if qtype == "multiple_choice":
            parsed_options = parse_options(question_json)
            valid = valid and parsed_options is not None
            options = parsed_options or []
        elif qtype in NUMERIC_TYPES:
            bounds = parse_numeric_bounds(question_json)
            valid = valid and bounds is not None
        mine = question_json.get("my_forecasts")
        if not isinstance(mine, dict):
            # Cannot tell whether this account already forecast it; fail closed rather than forecast twice.
            valid = False
        if not valid or not isinstance(post_id, int) or not isinstance(question_id, int) or not isinstance(mine, dict):
            skip(f"malformed:{qtype}")
            return None
        history = mine.get("history") or []
        times = [float(item["start_time"]) for item in history if isinstance(item, dict) and item.get("start_time")]
        view = build_question_view(question_json, today)
        return Question(
            post_id=post_id,
            question_id=question_id,
            url=f"https://www.metaculus.com/questions/{post_id}",
            view=view,
            already_forecasted=len(history) > 0,
            forecast_times=times,
            qtype=qtype,
            title=view.get("title", ""),
            options=options,
            bounds=bounds,
        )

    def post_forecast(self, question_id: int, forecast: float | dict[str, float] | list[float]) -> None:
        """float -> probability_yes, dict -> probability_yes_per_category, list -> continuous_cdf."""
        if isinstance(forecast, dict):
            body: dict[str, Any] = {"probability_yes_per_category": forecast}
        elif isinstance(forecast, list):
            body = {"continuous_cdf": forecast}
        else:
            body = {"probability_yes": forecast}
        self._post_with_retry(
            f"{self.base_url}/questions/forecast/", [{"question": question_id, "source": "api", **body}]
        )

    def post_private_comment(self, post_id: int, text: str) -> None:
        self._post_with_retry(
            f"{self.base_url}/comments/create/",
            {"on_post": post_id, "text": text, "is_private": True, "included_forecast": True},
        )


@dataclass
class Completion:
    text: str
    reasoning_fallback: bool = False


class OpenRouterChat:
    def __init__(
        self,
        api_key: str,
        client: httpx.Client,
        model: str,
        costs: CostTracker,
        also: CostTracker | None = None,
    ) -> None:
        self.api_key = api_key
        self.client = client
        self.model = model
        self.costs = costs
        self.also = also  # a per-question tracker that sees the same spend
        self.openai = is_openai_model(model)
        self.provider = "OpenAI" if self.openai else "OpenRouter"

    def note_search(self, depth: str) -> None:
        """Count one successful search's fee as spend, in the run total and the question's own total."""
        fee = SEARCH_FEE_USD.get(depth, SEARCH_FEE_USD["basic"])
        self.costs.add_search(fee)
        if self.also is not None:
            self.also.add_search(fee)

    def _check_response(self, response: httpx.Response) -> None:
        try:
            check_credit(response)
        except CreditUnavailable:
            self.costs.credit_pause.set()
            raise

    def check_available(self) -> None:
        if self.costs.credit_pause.is_set():
            raise CreditUnavailable("provider paused for this run")

    def _post(self, body: dict[str, Any]) -> httpx.Response:
        self.check_available()
        base = DEFAULT_OPENAI_BASE if self.openai else DEFAULT_OPENROUTER_BASE
        return self.client.post(
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json=body,
        )

    def complete(self, prompt: str, max_tokens: int, reasoning_effort: str | None = None) -> str:
        return self.complete_detailed(prompt, max_tokens, reasoning_effort).text

    def web_research(self, prompt: str, max_searches: int) -> tuple[str, int, list[str]]:
        """One OpenAI Responses call in which the model searches the web (forecasting and prediction-market sites
        blocked). Returns the notes, the number of search calls and the cited URLs; spend counts tokens at list
        price plus OPENAI_WEB_SEARCH_FEE_USD a search."""
        if not self.openai:
            raise MetaculusBotError(f"web research needs an OpenAI model, not {self.model}")
        body: dict[str, Any] = {
            "model": self.model,
            "input": prompt,
            "tools": [{"type": "web_search", "filters": {"blocked_domains": list(EXCLUDED_DOMAINS)}}],
            "max_tool_calls": max(1, max_searches),
            "reasoning": {"effort": OPENAI_LOW_EFFORT},
            "max_output_tokens": WEB_NOTES_MAX_OUTPUT_TOKENS + OPENAI_REASONING_HEADROOM_TOKENS,
        }
        self.check_available()
        response = self.client.post(
            f"{DEFAULT_OPENAI_BASE}/responses", headers={"Authorization": f"Bearer {self.api_key}"}, json=body
        )
        self._check_response(response)
        if response.status_code >= 400:
            raise MetaculusBotError(
                f"OpenAI web search HTTP {response.status_code}: {redact_secrets(response.text[:200])}"
            )
        data = response.json()
        items = [i for i in data.get("output") or [] if isinstance(i, dict)]
        searches = sum(1 for i in items if i.get("type") == "web_search_call")
        texts: list[str] = []
        urls: list[str] = []
        for item in items:
            if item.get("type") != "message":
                continue
            for part in item.get("content") or []:
                if not isinstance(part, dict) or part.get("type") != "output_text":
                    continue
                texts.append(str(part.get("text") or ""))
                urls.extend(
                    str(note.get("url"))
                    for note in part.get("annotations") or []
                    if isinstance(note, dict) and note.get("url")
                )
        usage = data.get("usage") or {}
        prompt_tokens = int(usage.get("input_tokens") or 0)
        completion_tokens = int(usage.get("output_tokens") or 0)
        rate_in, rate_out = OPENAI_RATES_PER_MTOK.get(self.model.strip().lower(), OPENAI_UNKNOWN_RATE_PER_MTOK)
        cost = (prompt_tokens * rate_in + completion_tokens * rate_out) / 1_000_000
        for tracker in (self.costs, self.also):
            if tracker is None:
                continue
            tracker.add(cost, prompt_tokens, completion_tokens)
            for _ in range(searches):
                tracker.add_search(OPENAI_WEB_SEARCH_FEE_USD)
        return "\n".join(t for t in texts if t).strip(), searches, urls

    def complete_detailed(self, prompt: str, max_tokens: int, reasoning_effort: str | None = None) -> Completion:
        """One chat call. OpenRouter: with ``reasoning_effort`` the request carries ``reasoning`` and no temperature;
        if that gets an HTTP 400 it is retried once without reasoning (temperature 0.3, at most 2500 tokens).
        OpenAI: ``reasoning_effort`` (low when none is asked) and ``max_completion_tokens`` with reasoning room, no
        temperature, and no retry."""
        if self.openai:
            body: dict[str, Any] = {
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "max_completion_tokens": max_tokens + OPENAI_REASONING_HEADROOM_TOKENS,
                "reasoning_effort": reasoning_effort or OPENAI_LOW_EFFORT,
            }
        else:
            body = {
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": max_tokens,
                "usage": {"include": True},
            }
            if reasoning_effort:
                body["reasoning"] = {"effort": reasoning_effort}
            else:
                body["temperature"] = 0.3
        response = self._post(body)
        fallback = False
        if reasoning_effort and response.status_code == 400 and not self.openai:
            fallback = True
            self.costs.note_reasoning_fallback()
            del body["reasoning"]
            body["temperature"] = 0.3
            body["max_tokens"] = min(max_tokens, REASONING_FALLBACK_MAX_TOKENS)
            response = self._post(body)
        self._check_response(response)
        if response.status_code >= 400:
            raise MetaculusBotError(
                f"{self.provider} HTTP {response.status_code}: {redact_secrets(response.text[:200])}"
            )
        data = response.json()
        usage = data.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
        cost = usage.get("cost")
        if not isinstance(cost, int | float):
            if self.openai:
                rate_in, rate_out = OPENAI_RATES_PER_MTOK.get(self.model.strip().lower(), OPENAI_UNKNOWN_RATE_PER_MTOK)
            else:
                rate_in, rate_out = FALLBACK_RATE_PER_MTOK
            cost = (prompt_tokens * rate_in + completion_tokens * rate_out) / 1_000_000
        self.costs.add(float(cost), prompt_tokens, completion_tokens)
        if self.also is not None:
            self.also.add(float(cost), prompt_tokens, completion_tokens)
            if fallback:
                self.also.note_reasoning_fallback()
        try:
            return Completion(str(data["choices"][0]["message"]["content"] or ""), fallback)
        except (KeyError, IndexError, TypeError) as exc:
            raise MetaculusBotError(f"{self.provider} reply had no message content") from exc


def is_openai_model(model: str) -> bool:
    """True for an OpenAI model id called directly (``gpt-6.3-astra``); an id with a vendor prefix uses OpenRouter."""
    name = model.strip().lower()
    return "/" not in name and (name.startswith("gpt-") or re.match(r"o\d", name) is not None)


def _is_excluded(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == domain or host.endswith("." + domain) for domain in EXCLUDED_DOMAINS)


def tavily_search(
    client: httpx.Client, api_key: str, query: str, max_results: int = 5, search_depth: str = "basic"
) -> list[dict[str, str]]:
    response = client.post(
        TAVILY_URL,
        json={
            "api_key": api_key,
            "query": query,
            "search_depth": search_depth,
            "max_results": max_results,
            "include_answer": False,
            "exclude_domains": EXCLUDED_DOMAINS,
        },
    )
    check_credit(response)
    if response.status_code >= 400:
        raise MetaculusBotError(f"Tavily HTTP {response.status_code}: {redact_secrets(response.text[:200])}")
    hits = []
    for item in response.json().get("results") or []:
        url = str(item.get("url") or "")
        if url and not _is_excluded(url):
            hits.append({"title": str(item.get("title") or url), "url": url, "content": str(item.get("content") or "")})
    return hits


def fetch_search_credits(client: httpx.Client, api_key: str) -> int | None:
    """Search credits left this month on the key: the plan's, plus pay-as-you-go when that is switched on.
    None when unknown (the request failed, or the reply names no plan limit)."""
    try:
        response = client.get(TAVILY_USAGE_URL, headers={"Authorization": f"Bearer {api_key}"})
        if response.status_code >= 400:
            return None
        data = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    account = data.get("account") if isinstance(data, dict) else None
    if not isinstance(account, dict) or not _is_number(account.get("plan_limit")):
        return None

    def left(limit: Any, used: Any) -> float:
        return max(0.0, limit - (used if _is_number(used) else 0)) if _is_number(limit) else 0.0

    credits = left(account["plan_limit"], account.get("plan_usage"))
    credits += left(account.get("paygo_limit"), account.get("paygo_usage"))
    key = data.get("key")
    if isinstance(key, dict) and _is_number(key.get("limit")):
        credits = min(credits, left(key["limit"], key.get("usage")))
    return int(credits)


def searches_per_question(credits_left: int | None, now: datetime, questions_per_day: float) -> int:
    """Search credits one question may use. The credits left this month are spread over the days left in it (the
    plan refills on the 1st) and the questions expected per day, so the bot slows its searching down instead of
    running dry before the month ends. Between MIN_SEARCHES and MAX_SEARCHES; unknown credits mean no limit."""
    if credits_left is None:
        return MAX_SEARCHES
    days_left = calendar.monthrange(now.year, now.month)[1] - now.day + 1
    per_question = credits_left / days_left / max(1.0, questions_per_day)
    return max(MIN_SEARCHES, min(MAX_SEARCHES, int(per_question)))


def format_search_results(results: list[dict[str, str]], per_hit_chars: int = 900) -> str:
    seen: set[str] = set()
    lines = []
    for hit in results:
        if hit["url"] in seen:
            continue
        seen.add(hit["url"])
        lines.append(f"- {hit['title']} ({hit['url']})\n  {hit['content'][:per_hit_chars]}")
    return "\n".join(lines) or "(no results)"


# ---------------------------------------------------------------- aggregation and validation


def aggregate_binary(probabilities: list[float]) -> float:
    return min(MAX_PROBABILITY, max(MIN_PROBABILITY, statistics.median(probabilities)))


def aggregate_multiple_choice(members: list[dict[str, float]], options: list[str]) -> dict[str, float]:
    """Mean per option, a floor of min(0.01, 0.5/n) per option, then sums to exactly 1.0 at 6 decimals."""
    n = len(options)
    if n < 2 or n > 500 or not members:
        raise MetaculusBotError("cannot aggregate this multiple choice question")
    floor = min(0.01, 0.5 / n)
    means = {option: sum(m[option] for m in members) / len(members) for option in options}
    values = dict(means)
    pinned: set[str] = set()
    while True:
        newly = {option for option, value in values.items() if value < floor and option not in pinned}
        if not newly:
            break
        pinned |= newly
        free_total = sum(value for option, value in means.items() if option not in pinned)
        mass = 1.0 - floor * len(pinned)
        values = {option: floor if option in pinned else means[option] * mass / free_total for option in options}
    micro = {option: round(value * 1_000_000) for option, value in values.items()}
    largest = max(options, key=lambda option: micro[option])
    micro[largest] += 1_000_000 - sum(micro.values())
    result = {option: micro[option] / 1_000_000 for option in options}
    validate_multiple_choice(result, options)
    return result


def validate_multiple_choice(probabilities: dict[str, float], options: list[str]) -> None:
    if set(probabilities) != set(options) or len(probabilities) != len(options):
        raise MetaculusBotError("multiple choice forecast does not cover exactly the question's options")
    for option, value in probabilities.items():
        if not _is_number(value) or not 0.001 <= value <= 0.999:
            raise MetaculusBotError(f"probability {value!r} for option {option!r} is outside [0.001, 0.999]")
    if round(sum(probabilities.values()), 6) != 1.0:
        raise MetaculusBotError("multiple choice probabilities do not sum to 1")


def validate_forecast(question: Question, forecast: Forecast) -> None:
    """Last check before anything is posted. Raises MetaculusBotError or CdfError."""
    if forecast.qtype == "binary":
        p = forecast.probability
        if p is None or not _is_number(p) or not MIN_PROBABILITY <= p <= MAX_PROBABILITY:
            raise MetaculusBotError("binary probability is missing or outside [0.01, 0.99]")
    elif forecast.qtype == "multiple_choice":
        if forecast.option_probs is None:
            raise MetaculusBotError("multiple choice forecast is missing")
        validate_multiple_choice(forecast.option_probs, question.options)
    else:
        if forecast.cdf is None or question.bounds is None:
            raise MetaculusBotError("numeric forecast is missing")
        validate_cdf(forecast.cdf, question.bounds)


def cdf_summary(cdf: list[float], bounds: NumericBounds) -> dict[str, float]:
    return {f"p{p}": float(format_value(cdf_percentile_value(cdf, bounds, p))) for p in SUMMARY_PERCENTILES}


def member_summary(member: Member, question: Question) -> dict[str, Any]:
    if not member.ok:
        summary: dict[str, Any] = {"error": member.error or "failed"}
    elif question.qtype == "binary":
        summary = {"probability": round(member.probability or 0.0, 4)}
    elif question.qtype == "multiple_choice":
        summary = {"probabilities": {o: round(v, 4) for o, v in (member.option_probs or {}).items()}}
    elif member.cdf is not None and question.bounds is not None:
        summary = {"percentiles": cdf_summary(member.cdf, question.bounds)}
    else:
        summary = {"error": "no distribution"}
    if member.reasoning_fallback:
        summary["reasoning_fallback"] = True
    return summary


def forecast_summary(question: Question, forecast: Forecast) -> Any:
    if forecast.qtype == "binary":
        return forecast.probability
    if forecast.qtype == "multiple_choice":
        return forecast.option_probs
    if forecast.cdf is not None and question.bounds is not None:
        return cdf_summary(forecast.cdf, question.bounds)
    return None


def _distance(question: Question, member: Member, forecast: Forecast) -> float:
    if question.qtype == "binary":
        return abs((member.probability or 0.0) - (forecast.probability or 0.0))
    if question.qtype == "multiple_choice":
        final = forecast.option_probs or {}
        return sum(abs(v - final.get(o, 0.0)) for o, v in (member.option_probs or {}).items())
    return sum(abs(a - b) for a, b in zip(member.cdf or [], forecast.cdf or [], strict=False))


def closest_member(question: Question, members: list[Member], forecast: Forecast) -> Member | None:
    usable = [m for m in members if m.ok]
    return min(usable, key=lambda m: _distance(question, m, forecast), default=None)


# ---------------------------------------------------------------- comment


def _how_it_was_made(forecast: Forecast) -> str:
    combine = {
        "binary": "taking the median",
        "multiple_choice": "averaging each option's probability",
    }.get(forecast.qtype, "averaging their cumulative distributions")
    searches = f"{forecast.searches} web search{'es' if forecast.searches != 1 else ''}"
    passes = f"{forecast.passes} pass{'es' if forecast.passes != 1 else ''}"
    if forecast.mode == MODE_LEAN:
        return f"Made from a single forecast (lean mode), after {searches} in {passes}."
    count = f"{forecast.used} independent forecasts"
    if forecast.used != forecast.asked:
        count = f"{forecast.used} of {forecast.asked} independent forecasts (the rest failed validation)"
    angles = ", each from a different angle (outside view, inside view, red team)" if forecast.lensed else ""
    if forecast.critic is not None:
        return (
            f"Made from {count}{angles}, combined by {combine} and then weighed equally with a lead forecaster who "
            f"reviewed them, after {searches} in {passes}."
        )
    return f"Made from {count}, combined by {combine}, after {searches} in {passes}."


def _forecast_lines(question: Question, forecast: Forecast) -> str:
    if forecast.qtype == "binary":
        return f"Forecast: {forecast.probability or 0.0:.1%} YES"
    if forecast.qtype == "multiple_choice":
        lines = [f"- {option}: {value:.1%}" for option, value in (forecast.option_probs or {}).items()]
        return "Forecast:\n" + "\n".join(lines)
    unit = f" {question.bounds.unit}" if question.bounds and question.bounds.unit else ""
    summary = cdf_summary(forecast.cdf or [], question.bounds) if question.bounds and forecast.cdf else {}
    names = {5: "5th", 25: "25th", 50: "50th (median)", 75: "75th", 95: "95th"}
    lines = [f"- {names[p]} percentile: {format_number(summary.get(f'p{p}', 0.0))}{unit}" for p in SUMMARY_PERCENTILES]
    return "Forecast:\n" + "\n".join(lines)


def build_comment(question: Question, forecast: Forecast, model: str) -> str:
    chosen = closest_member(question, forecast.members, forecast)
    reasoning = chosen.reasoning if chosen else ""
    return (
        f"{_forecast_lines(question, forecast)}\n\n"
        f"{_how_it_was_made(forecast)}\n\n"
        f"## Reasoning ({'the lead forecaster' if forecast.critic else 'the forecast closest to the final answer'})\n"
        f"{(forecast.critic.reasoning if forecast.critic else reasoning) or '(none)'}\n\n"
        f"## Research highlights\n{forecast.digest.strip() or '(none)'}\n\n"
        f"Automated forecast by an AI bot ({model}). The forecaster saw only the question text and web research "
        f"that excluded forecasting and prediction-market sites."
    )[:20000]


# ---------------------------------------------------------------- forecasting one question


def _search_all(  # noqa: PLR0913
    queries: list[str],
    http: httpx.Client,
    tavily_key: str,
    config: RunConfig,
    result: QuestionResult,
    depth: str,
    chat: OpenRouterChat,
) -> tuple[list[dict[str, str]], int]:
    hits: list[dict[str, str]] = []
    succeeded = 0
    for query in queries:
        chat.check_available()
        result.searches += 1
        try:
            hits.extend(tavily_search(http, tavily_key, query, config.search_results_per_query, depth))
            succeeded += 1
            chat.note_search(depth)
        except CreditUnavailable:
            chat.costs.credit_pause.set()
            raise
        except (MetaculusBotError, httpx.HTTPError) as exc:
            result.warnings.append(f"search failed: {type(exc).__name__}")
    return hits, succeeded


def _research_lean(
    question: Question,
    chat: OpenRouterChat,
    http: httpx.Client,
    tavily_key: str,
    config: RunConfig,
    result: QuestionResult,
) -> str:
    rendered, today = render_question_view(question.view), question.view["today"]
    focus = QUERY_FOCUS[question.qtype]
    queries = parse_queries(
        chat.complete(LEAN_QUERY_PROMPT.format(today=today, focus=focus, question=rendered), config.queries_max_tokens),
        limit=max(1, min(4, result.search_budget)),
    ) or [question.title]
    result.queries = list(queries)
    result.search_passes = 1
    hits, succeeded = _search_all(queries, http, tavily_key, config, result, "basic", chat)
    if succeeded == 0:
        raise MetaculusBotError("all searches failed")
    return chat.complete(
        DIGEST_PROMPT.format(
            today=today,
            evidence_name="search results",
            words=450,
            focus=DIGEST_FOCUS[question.qtype],
            question=rendered,
            evidence="SEARCH RESULTS\n" + format_search_results(hits),
        ),
        config.digest_max_tokens,
    ).strip()


def _research_full(
    question: Question,
    chat: OpenRouterChat,
    http: httpx.Client,
    tavily_key: str,
    config: RunConfig,
    result: QuestionResult,
) -> str:
    rendered, today = render_question_view(question.view), question.view["today"]
    queries = parse_queries(
        chat.complete(
            PLAN_PROMPT.format(today=today, focus=QUERY_FOCUS[question.qtype], question=rendered),
            config.queries_max_tokens,
        ),
        limit=max(1, min(5, result.search_budget)),
    ) or [question.title]
    result.queries = list(queries)
    result.search_passes = 1
    hits, succeeded = _search_all(queries, http, tavily_key, config, result, "basic", chat)
    if succeeded == 0:
        raise MetaculusBotError("all searches failed")
    notes, follow_ups = parse_notes(
        chat.complete(
            NOTES_PROMPT.format(today=today, question=rendered, results=format_search_results(hits)),
            config.notes_max_tokens,
        )
    )
    # Follow-ups only as far as the question's search credits reach (an advanced search costs two).
    per_follow_up = SEARCH_CREDITS.get(config.followup_search_depth, 1)
    follow_ups = follow_ups[: max(0, (result.search_budget - len(queries)) // per_follow_up)]
    follow_hits: list[dict[str, str]] = []
    if follow_ups:
        result.queries.extend(follow_ups)
        result.search_passes = 2
        follow_hits, _ = _search_all(follow_ups, http, tavily_key, config, result, config.followup_search_depth, chat)
    evidence = f"RESEARCH NOTES\n{notes or '(none)'}\n\nFOLLOW-UP SEARCH RESULTS\n{format_search_results(follow_hits)}"
    return chat.complete(
        DIGEST_PROMPT.format(
            today=today,
            evidence_name="research notes and follow-up search results",
            words=650,
            focus=DIGEST_FOCUS[question.qtype],
            question=rendered,
            evidence=evidence,
        ),
        config.digest_max_tokens,
    ).strip()


def _research_web(
    question: Question, chat: OpenRouterChat, config: RunConfig, result: QuestionResult, mode: str
) -> str:
    """openai-web backend: the research model searches the web itself and writes notes, then the digest is made from
    the notes as in the Tavily passes."""
    rendered, today = render_question_view(question.view), question.view["today"]
    full = mode == MODE_FULL
    notes, searches, urls = chat.web_research(
        WEB_RESEARCH_PROMPT.format(
            today=today,
            focus=QUERY_FOCUS[question.qtype],
            min_searches=5 if full else 2,
            words=700 if full else 400,
            question=rendered,
        ),
        config.web_searches_full if full else config.web_searches_lean,
    )
    result.searches += searches
    result.search_passes = 1
    result.queries = ["(web research by the research model)"]
    blocked = sorted({urlsplit(u).hostname or "" for u in urls if _is_excluded(u)})
    if blocked:
        result.warnings.append(f"web research cited blocked sites, left to the digest to drop: {blocked}"[:300])
    if not notes:
        raise MetaculusBotError("web research returned no notes")
    return chat.complete(
        DIGEST_PROMPT.format(
            today=today,
            evidence_name="research notes",
            words=650 if full else 450,
            focus=DIGEST_FOCUS[question.qtype],
            question=rendered,
            evidence="RESEARCH NOTES\n" + notes,
        ),
        config.digest_max_tokens,
    ).strip()


def run_member(
    question: Question,
    prompt: str,
    chat: OpenRouterChat,
    config: RunConfig,
    mode: str,
    effort_override: str | None = None,
) -> Member:
    """Only billing interruptions propagate. Other failures return a member with an error."""
    full = mode == MODE_FULL
    effort = (effort_override or config.forecast_reasoning_effort) if full else None
    max_tokens = config.forecast_max_tokens if full else config.lean_forecast_max_tokens
    fallback = False
    try:
        completion = chat.complete_detailed(prompt, max_tokens, effort)
        fallback = completion.reasoning_fallback
        text = completion.text
        if question.qtype == "binary":
            probability, reasoning = parse_forecast_json(text)
            return Member(ok=True, probability=probability, reasoning=reasoning, reasoning_fallback=fallback)
        if question.qtype == "multiple_choice":
            probs, reasoning = parse_multiple_choice_json(text, question.options)
            return Member(ok=True, option_probs=probs, reasoning=reasoning, reasoning_fallback=fallback)
        if question.bounds is None:
            raise MetaculusBotError("numeric question without bounds")
        points, reasoning = parse_percentiles_json(text)
        cdf = build_cdf(points, question.bounds)
        return Member(ok=True, percentiles=points, cdf=cdf, reasoning=reasoning, reasoning_fallback=fallback)
    except CreditUnavailable:
        raise
    except Exception as exc:  # a failed member is dropped, never fatal  # noqa: BLE001
        return Member(ok=False, error=redact_secrets(f"{type(exc).__name__}: {exc}")[:200], reasoning_fallback=fallback)


def combine_members(question: Question, members: list[Member], critic: Member | None = None) -> Forecast:
    """The panel's aggregate; with a valid ``critic`` the final answer gives the critic and the panel equal weight
    (binary: mean of the two probabilities; multiple choice: mean per option; numeric: mean of the two CDFs)."""
    usable = [m for m in members if m.ok]
    if not usable:
        errors = "; ".join(m.error or "failed" for m in members)
        raise MetaculusBotError(f"no valid forecast from {len(members)} attempt(s): {errors}"[:400])
    forecast = Forecast(qtype=question.qtype, members=members, used=len(usable), asked=len(members))
    if question.qtype == "binary":
        forecast.probability = aggregate_binary([m.probability for m in usable if m.probability is not None])
    elif question.qtype == "multiple_choice":
        forecast.option_probs = aggregate_multiple_choice(
            [m.option_probs for m in usable if m.option_probs is not None], question.options
        )
    else:
        if question.bounds is None:
            raise MetaculusBotError("numeric question without bounds")
        try:
            forecast.cdf = average_cdfs([m.cdf for m in usable if m.cdf is not None])
        except CdfError as exc:
            raise MetaculusBotError(f"could not combine distributions: {exc}") from exc
    validate_forecast(question, forecast)
    if critic is not None and critic.ok:
        forecast = _with_critic(question, forecast, critic)
    chosen = closest_member(question, members, forecast)
    forecast.reasoning = forecast.critic.reasoning if forecast.critic else (chosen.reasoning if chosen else "")
    return forecast


def _with_critic(question: Question, panel: Forecast, critic: Member) -> Forecast:
    """Panel aggregate and critic at equal weight; the panel's answer stands if the blend fails validation."""
    blended = Forecast(qtype=panel.qtype, members=panel.members, used=panel.used, asked=panel.asked, critic=critic)
    try:
        if question.qtype == "binary" and panel.probability is not None and critic.probability is not None:
            blended.probability = aggregate_binary([panel.probability, critic.probability])
        elif question.qtype == "multiple_choice" and panel.option_probs and critic.option_probs:
            blended.option_probs = aggregate_multiple_choice(
                [panel.option_probs, critic.option_probs], question.options
            )
        elif panel.cdf is not None and critic.cdf is not None:
            blended.cdf = average_cdfs([panel.cdf, critic.cdf])
        else:
            return panel
        validate_forecast(question, blended)
    except (CdfError, MetaculusBotError):
        return panel
    return blended


def forecast_question(  # noqa: PLR0913
    question: Question,
    chat: OpenRouterChat,
    http: httpx.Client,
    tavily_key: str,
    config: RunConfig,
    result: QuestionResult,
    mode: str = MODE_FULL,
    research_chat: OpenRouterChat | None = None,
) -> Forecast:
    """Research (with ``research_chat`` when given), then one forecast (lean) or a panel of independent forecasts
    (full) with ``chat``, aggregated and validated."""
    researcher = research_chat or chat
    digest = ""
    if config.research_backend == RESEARCH_OPENAI_WEB and researcher.openai:
        try:
            digest = _research_web(question, researcher, config, result, mode)
        except CreditUnavailable:
            raise
        except (MetaculusBotError, httpx.HTTPError) as exc:
            result.warnings.append(redact_secrets(f"web research failed, Tavily used: {exc}")[:300])
    if not digest:
        if mode == MODE_FULL:
            digest = _research_full(question, researcher, http, tavily_key, config, result)
        else:
            digest = _research_lean(question, researcher, http, tavily_key, config, result)
    # Blind forecasts: separate calls, allowlisted question view and the digest only.
    rendered = render_question_view(question.view)
    today = question.view["today"]
    size = max(1, config.panel_size) if mode == MODE_FULL else 1
    lensed = mode == MODE_FULL and config.panel_lenses and size > 1
    angles = [PANEL_LENSES[i % len(PANEL_LENSES)] if lensed else ("panel", "") for i in range(size)]
    prompts = [build_forecast_prompt(question.qtype, rendered, digest, today, lens or None) for _, lens in angles]
    if size == 1:
        members = [run_member(question, prompts[0], chat, config, mode)]
    else:
        with ThreadPoolExecutor(max_workers=size) as pool:
            members = list(pool.map(lambda p: run_member(question, p, chat, config, mode), prompts))
    result.members = [member_summary(m, question) for m in members]
    critic: Member | None = None
    panel = [
        (angles[i][0], json.dumps(member_summary(m, question)), m.reasoning) for i, m in enumerate(members) if m.ok
    ]
    if mode == MODE_FULL and config.critic and panel:
        critic_prompt = build_critic_prompt(question.qtype, rendered, digest, today, panel)
        critic = run_member(question, critic_prompt, chat, config, mode, config.critic_reasoning_effort)
        result.critic = member_summary(critic, question)
        if not critic.ok:
            result.warnings.append(f"critic failed, panel answer kept: {critic.error}"[:300])
    forecast = combine_members(question, members, critic)
    forecast.lensed = lensed
    forecast.digest = digest
    forecast.mode = mode
    forecast.searches = result.searches
    forecast.passes = result.search_passes
    return forecast


# ---------------------------------------------------------------- state and run


def load_state(path: str | None) -> dict[str, int]:
    """Failure count per question id. A missing or corrupt file is an empty state."""
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        failures = data.get("failures") if isinstance(data, dict) else None
        if not isinstance(failures, dict):
            return {}
        return {str(k): int(v) for k, v in failures.items() if isinstance(v, int) and not isinstance(v, bool) and v > 0}
    except (OSError, ValueError, TypeError):
        return {}


def load_spend(path: str | None) -> list[tuple[float, float, int]]:
    """(unix time, USD, questions) of earlier runs, from the state file. A missing or corrupt file means none;
    entries written before the question count existed count as 0 questions."""
    if not path:
        return []
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        raw = data.get("spend") if isinstance(data, dict) else None
        if not isinstance(raw, list):
            return []
        spend = []
        for item in raw:
            if isinstance(item, list) and len(item) in (2, 3) and all(_is_number(value) for value in item):
                if item[1] >= 0:
                    spend.append((float(item[0]), float(item[1]), max(0, int(item[2])) if len(item) == 3 else 0))
        return spend
    except (OSError, ValueError, TypeError):
        return []


def credit_retry_at(path: str | None) -> float:
    if path:
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict) and _is_number(data.get("credit_retry_at")):
                return float(data["credit_retry_at"])
        except (OSError, ValueError, TypeError):
            pass
    return 0.0


def save_state(
    path: str, failures: dict[str, int], spend: list[tuple[float, float, int]] | None = None,
    retry_at: float = 0.0,
) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    handle = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=directory, delete=False, suffix=".tmp")
    try:
        with handle:
            payload: dict[str, Any] = {"failures": failures, "spend": [list(item) for item in (spend or [])]}
            if retry_at:
                payload["credit_retry_at"] = retry_at
            json.dump(payload, handle, indent=2, sort_keys=True)
        os.replace(handle.name, path)
    except BaseException:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise


def question_info(question: Question) -> dict[str, Any]:
    """The type-specific facts of a question, for the run log (public question data only)."""
    if question.qtype == "multiple_choice":
        return {"options": list(question.options)}
    if question.bounds is not None:
        b = question.bounds
        return {
            "range_min": b.range_min,
            "range_max": b.range_max,
            "zero_point": b.zero_point,
            "open_lower": b.open_lower,
            "open_upper": b.open_upper,
            "cdf_size": b.cdf_size,
            "nominal_min": b.nominal_min,
            "nominal_max": b.nominal_max,
            "unit": b.unit,
        }
    return {}


def _sort_key(question: Question) -> tuple[bool, float, int]:
    closes = question.close_timestamp
    return (closes is None, closes or 0.0, question.post_id)


def run(  # noqa: C901, PLR0912, PLR0913, PLR0915
    config: RunConfig,
    *,
    metaculus_token: str,
    openrouter_key: str,
    tavily_key: str,
    openai_key: str = "",
    client: httpx.Client | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """One bot run. Returns the run log. Skips when no token is set (and, for a dry run, lists nothing)."""
    now = now or datetime.now(UTC)
    log: dict[str, Any] = {
        "started_at": now.isoformat(),
        "dry_run": config.dry_run,
        "tournaments": config.tournaments,
        "model": config.model,
        "research_model": config.research_model or config.model,
        "research_backend": config.research_backend,
        "lean_model": config.lean_model or config.model,
        "max_questions": config.max_questions,
        "max_per_24h": config.max_per_24h,
        "cost_ceiling_usd": config.cost_ceiling_usd,
        "strategy": "event_window_v1",
        "panel_size": config.panel_size,
        "full_per_24h": config.full_per_24h,
        "daily_full_budget_usd": config.daily_full_budget_usd,
        "types": list(config.types),
        "include_forecasted": config.include_forecasted,
        "results": [],
    }
    if not metaculus_token:
        log["skipped"] = "METACULUS_TOKEN not set"
        return log

    def key_for(model: str) -> str:
        return openai_key if is_openai_model(model) else openrouter_key

    models = {config.model, config.research_model or config.model, config.lean_model or config.model}
    model_keys = all(key_for(m) for m in models)
    if not (model_keys and tavily_key) and not config.dry_run:
        log["skipped"] = "model or search key missing"
        return log
    costs = CostTracker(ceiling_usd=config.cost_ceiling_usd)
    owns_client = client is None
    http = client or httpx.Client(timeout=180.0)
    try:
        metaculus = MetaculusClient(metaculus_token, http)
        candidates: dict[int, Question] = {}
        unsupported: dict[str, int] = {}
        try:
            for tournament in config.tournaments:
                for question in metaculus.list_open_questions(tournament, now, config.types, unsupported):
                    candidates.setdefault(question.post_id, question)
        except httpx.HTTPError as exc:
            log["error"] = f"listing questions failed: {type(exc).__name__}"
            # A rejected token (401/403) is fatal and fails the run; network trouble and 5xx just end it.
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else 0
            log["fatal"] = status in (401, 403)
            return log
        cutoff = (now - timedelta(hours=24)).timestamp()
        recent = sum(1 for q in candidates.values() for t in q.forecast_times if t >= cutoff)
        failures = load_state(config.state_path)
        spend = load_spend(config.state_path)
        spent_24h = sum(usd for stamp, usd, _ in spend if stamp >= cutoff)
        eligible = [q for q in candidates.values() if config.include_forecasted or not q.already_forecasted]
        eligible.sort(key=_sort_key)  # soonest closing first
        skipped_after_failures = [
            q.post_id for q in eligible if failures.get(str(q.question_id), 0) >= MAX_FAILURES_PER_QUESTION
        ]
        # The owner wants no research on crypto or on words people will say (question_interest); other subjects stay,
        # since the tournament ranks on coverage. An unanswered question scores zero.
        not_wanted = [q.post_id for q in eligible if unwanted(q.title) in ("crypto", "spoken_words")]
        todo = [q for q in eligible if q.post_id not in skipped_after_failures and q.post_id not in not_wanted]
        allowance = max(0, min(config.max_questions, config.max_per_24h - recent))
        open_by_type = {t: sum(1 for q in candidates.values() if q.qtype == t) for t in SUPPORTED_TYPES}
        log.update(
            open_questions={t: n for t, n in open_by_type.items() if n},
            unsupported=unsupported,
            open_binary_questions=open_by_type["binary"],
            already_forecasted=sum(1 for q in candidates.values() if q.already_forecasted),
            forecasts_last_24h=recent,
            spent_last_24h_usd=round(spent_24h, 4),
            allowance=allowance,
            skipped_after_failures=skipped_after_failures,
            skipped_not_wanted=not_wanted,
        )
        listing_only = config.dry_run and not (model_keys and tavily_key)
        if listing_only:
            log["note"] = "dry run without model or search keys: listed questions only"
        batch = [] if listing_only else todo[:allowance]
        retry_at = credit_retry_at(config.state_path) if not config.dry_run else 0.0
        if batch and retry_at > now.timestamp():
            log["stopped"] = "provider credit cooldown"
            batch = []

        # Pace the searches on the credits the search key has left this month (docs/metaculus-bot.md, Search credits).
        search_budget = MAX_SEARCHES
        if batch:
            credits_left = fetch_search_credits(http, tavily_key)
            two_days = (now - timedelta(hours=SPEND_HISTORY_HOURS)).timestamp()
            recent_per_day = sum(count for stamp, _, count in spend if stamp >= two_days) / (SPEND_HISTORY_HOURS / 24)
            search_budget = searches_per_question(credits_left, now, max(recent_per_day, len(batch)))
            log.update(search_credits_left=credits_left, searches_per_question=search_budget)
            web = config.research_backend == RESEARCH_OPENAI_WEB  # Tavily is then only the fallback
            if not web and credits_left is not None and credits_left // MIN_SEARCHES < len(batch):
                # Not enough credits to research every question: start only those that can be, spend nothing on
                # the rest and do not count them as failures.
                batch = batch[: credits_left // MIN_SEARCHES]
                log["stopped"] = "search credits exhausted"

        lock = threading.Lock()
        started = 0
        ceiling_hit = False
        # In practice runs (include_forecasted) earlier forecasts do not count toward the full/lean switch.
        mode_base = 0 if config.include_forecasted else recent

        def process(question: Question) -> QuestionResult | None:
            nonlocal started, ceiling_hit
            with lock:
                if costs.credit_pause.is_set():
                    return None
                if costs.exceeded:
                    ceiling_hit = True
                    return None
                # Full mode until either the count or the money spent in the last 24 hours says otherwise.
                over_budget = spent_24h + costs.spent_usd >= config.daily_full_budget_usd
                under_count = mode_base + started < config.full_per_24h
                mode = MODE_FULL if under_count and not over_budget else MODE_LEAN
                started += 1
            result = QuestionResult(
                post_id=question.post_id,
                question_id=question.question_id,
                title=question.title,
                qtype=question.qtype,
                mode=mode,
                dry_run=config.dry_run,
                info=question_info(question),
                search_budget=search_budget,
            )
            spent = CostTracker(ceiling_usd=float("inf"))
            forecast_model = config.model if mode == MODE_FULL else (config.lean_model or config.model)
            research_model = config.research_model or config.model
            chat = OpenRouterChat(key_for(forecast_model), http, forecast_model, costs, also=spent)
            research_chat = OpenRouterChat(key_for(research_model), http, research_model, costs, also=spent)
            try:
                forecast = forecast_question(question, chat, http, tavily_key, config, result, mode, research_chat)
                validate_forecast(question, forecast)  # never post anything that has not passed validation
                result.forecast = forecast_summary(question, forecast)
                if question.qtype == "binary":
                    result.probability = forecast.probability
                if not config.dry_run:
                    metaculus.post_forecast(question.question_id, forecast.payload())
                    result.posted = True
                    metaculus.post_private_comment(question.post_id, build_comment(question, forecast, forecast_model))
            except CreditUnavailable as exc:
                result.error = str(exc)
                result.deferred = True
            except Exception as exc:  # one question never stops the run  # noqa: BLE001
                result.error = redact_secrets(f"{type(exc).__name__}: {exc}")[:300]
            result.cost_usd = round(spent.spent_usd, 6)
            return result

        if batch:
            with ThreadPoolExecutor(max_workers=max(1, config.question_workers)) as pool:
                # After a billing interruption, test recovery with the next real question alone.
                # No synthetic probes or extra calls. Resume parallel work only after a successful post.
                if retry_at:
                    first = process(batch[0])
                    outcomes = [first]
                    if first and first.posted:
                        outcomes.extend(pool.map(process, batch[1:]))
                else:
                    outcomes = list(pool.map(process, batch))
            log["results"] = [asdict(r) for r in outcomes if r is not None]
            if costs.credit_pause.is_set():
                log["stopped"] = "provider credits unavailable; pending questions deferred"
            elif ceiling_hit:
                log["stopped"] = "cost ceiling reached"
            if config.state_path and not config.dry_run:
                done = sum(1 for r in outcomes if r is not None)
                for r in outcomes:
                    if r is None:
                        continue
                    key = str(r.question_id)
                    if r.error and not r.posted and not r.deferred:
                        failures[key] = failures.get(key, 0) + 1
                    elif r.posted:
                        failures.pop(key, None)
                # Keep failure counts only for questions that are still open, and two days of spend.
                open_ids = {str(q.question_id) for q in candidates.values()}
                failures = {key: count for key, count in failures.items() if key in open_ids}
                if costs.spent_usd > 0 or done:
                    spend.append((now.timestamp(), round(costs.spent_usd, 6), done))
                oldest = (now - timedelta(hours=SPEND_HISTORY_HOURS)).timestamp()
                # Don't keep buying the same research when a downstream model is out of credit.
                paused = costs.credit_pause.is_set()
                save_state(
                    config.state_path, failures, [item for item in spend if item[0] >= oldest],
                    retry_at=now.timestamp() + 1800 if paused else 0.0,
                )
    finally:
        if owns_client:
            http.close()
    results = log["results"]
    log["modes"] = {m: sum(1 for r in results if r["mode"] == m) for m in (MODE_FULL, MODE_LEAN)}
    log["usage"] = {
        "calls": costs.calls,
        "prompt_tokens": costs.prompt_tokens,
        "completion_tokens": costs.completion_tokens,
        "cost_usd": round(costs.spent_usd, 6),
        "searches": costs.searches,
        "search_usd": round(costs.search_usd, 6),
        "reasoning_fallbacks": costs.reasoning_fallbacks,
    }
    log["finished_at"] = datetime.now(UTC).isoformat()
    return log


def write_run_log(log: dict[str, Any], out_dir: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    path = os.path.join(out_dir, f"metaculus-bot-{stamp}.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(log, handle, indent=2, default=str)
    return path
