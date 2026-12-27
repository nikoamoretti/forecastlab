from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from forecastlab.metaculus_bot import (
    EXCLUDED_DOMAINS,
    PANEL_LENSES,
    SUPPORTED_TYPES,
    CostTracker,
    MetaculusBotError,
    MetaculusClient,
    OpenRouterChat,
    RunConfig,
    aggregate_binary,
    aggregate_multiple_choice,
    build_question_view,
    fetch_search_credits,
    is_openai_model,
    load_spend,
    load_state,
    parse_forecast_json,
    parse_multiple_choice_json,
    parse_notes,
    parse_percentiles_json,
    render_question_view,
    run,
    searches_per_question,
)
from forecastlab.metaculus_cdf import validate_cdf

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[1]

BINARY_REPLY = '{"reasoning": "base rates say so", "probability": 0.3}'
MC_REPLY = '{"reasoning": "status quo", "probabilities": {"Red": 0.5, "Green": 0.3, "Blue": 0.2}}'
NUMERIC_REPLY = json.dumps(
    {
        "reasoning": "trend continues",
        "percentiles": {
            "2.5": 5, "5": 10, "10": 20, "20": 30, "30": 40, "40": 48, "50": 55,
            "60": 62, "70": 70, "80": 80, "90": 90, "95": 95, "97.5": 98,
        },
    }
)  # fmt: skip
DEFAULT_REPLIES = {
    "binary": BINARY_REPLY,
    "multiple_choice": MC_REPLY,
    "numeric": NUMERIC_REPLY,
    "discrete": NUMERIC_REPLY,
}


def post(post_id: int, *, qtype: str = "binary", forecasts: list[float] | None = None, status: str = "open") -> dict:
    question: dict[str, Any] = {
        "id": post_id + 1000,
        "type": qtype,
        "status": status,
        "title": f"Will thing {post_id} happen?",
        "description": "Background text",
        "resolution_criteria": "Resolves YES if it happens",
        "fine_print": "Fine print",
        "open_time": "2026-11-01T00:00:00Z",
        "scheduled_close_time": "2026-12-31T00:00:00Z",
        "scheduled_resolve_time": "2027-01-10T00:00:00Z",
        "aggregations": {"recency_weighted": {"latest": {"centers": [0.7731]}}},
        "my_forecasts": {"history": [{"start_time": t} for t in (forecasts or [])], "latest": None},
    }
    if qtype == "multiple_choice":
        question["options"] = ["Red", "Green", "Blue"]
    if qtype in ("numeric", "discrete"):
        question.update(
            scaling={
                "range_min": 0,
                "range_max": 100,
                "zero_point": None,
                "inbound_outcome_count": 10 if qtype == "discrete" else None,
                "nominal_min": 0,
                "nominal_max": 100,
            },
            open_lower_bound=True,
            open_upper_bound=True,
            unit="widgets",
        )
    return {"id": post_id, "nr_forecasters": 4217, "question": question}


class Fake:
    """Mock transport for Metaculus, OpenRouter, OpenAI and Tavily."""

    def __init__(
        self,
        posts: list[dict],
        forecast_reply: str | list[str] | None = None,
        cost: float = 0.01,
        notes_reply: str | None = None,
        reject_reasoning: bool = False,
        forecast_post_statuses: list[int] | None = None,
        usage: dict | None = None,
        web_status: int = 200,
        web_urls: list[str] | None = None,
    ) -> None:
        self.web_status = web_status  # status of OpenAI's Responses endpoint (web research)
        self.web_urls = web_urls if web_urls is not None else ["https://example.org/cpi"]
        self.posts = posts
        self.usage = usage  # reply of the search key's usage endpoint; None = HTTP 404 (credits unknown)
        self.calls: list[tuple[str, str, Any]] = []
        self.forecast_reply = forecast_reply
        self.cost = cost
        self.notes_reply = (
            notes_reply or '{"notes": "Notes: facts https://example.org/a", "follow_up_queries": ["follow up"]}'
        )
        self.reject_reasoning = reject_reasoning
        self.forecast_post_statuses = list(forecast_post_statuses or [])
        self.lock = threading.Lock()
        self.forecast_calls = 0

    def reply_for(self, prompt: str) -> str:
        qtype = (
            "numeric"
            if '"percentiles": {' in prompt
            else "multiple_choice"
            if '"probabilities": {' in prompt
            else "binary"
        )
        replies = self.forecast_reply
        with self.lock:
            index = self.forecast_calls
            self.forecast_calls += 1
        if replies is None:
            return DEFAULT_REPLIES[qtype]
        if isinstance(replies, str):
            return replies
        return replies[min(index, len(replies) - 1)]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, url, body))
        if "metaculus.com/api/posts/" in url:
            return httpx.Response(200, json={"results": self.posts})
        if url.endswith("/questions/forecast/") and self.forecast_post_statuses:
            return httpx.Response(self.forecast_post_statuses.pop(0), json={})
        if url.endswith("/questions/forecast/") or url.endswith("/comments/create/"):
            return httpx.Response(201, json={})
        if "api.tavily.com" in url and url.endswith("/usage"):
            return httpx.Response(200, json=self.usage) if self.usage is not None else httpx.Response(404)
        if "api.tavily.com" in url:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"title": "News", "url": "https://example.org/a", "content": "facts"},
                        {"title": "Mkt", "url": "https://polymarket.com/x", "content": "odds 60%"},
                    ]
                },
            )
        if url.endswith("/v1/responses"):
            if self.web_status != 200:
                return httpx.Response(self.web_status, json={"error": {"message": "down"}})
            notes = {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": "Web notes: the index rose 0.3% (example.org/cpi, Dec 10).",
                        "annotations": [{"type": "url_citation", "url": u} for u in self.web_urls],
                    }
                ],
            }
            output = [{"type": "web_search_call"}, {"type": "web_search_call"}, notes]
            return httpx.Response(200, json={"output": output, "usage": {"input_tokens": 1000, "output_tokens": 200}})
        if "openrouter.ai" in url or "api.openai.com" in url:
            prompt = body["messages"][0]["content"]
            if "research notes for a forecaster" in prompt:
                text = self.notes_reply
            elif "research digest for a forecaster" in prompt:
                text = "Digest: facts https://example.org/a"
            elif "Write exactly 5 web search queries" in prompt:
                text = '{"queries": ["q1", "q2", "q3", "q4", "q5"]}'
            elif "search queries" in prompt:
                text = '{"queries": ["q one", "q two"]}'
            else:
                if self.reject_reasoning and "reasoning" in body:
                    return httpx.Response(400, json={"error": "reasoning not supported"})
                text = self.reply_for(prompt)
            usage = {"prompt_tokens": 100, "completion_tokens": 50, "cost": self.cost}
            return httpx.Response(200, json={"choices": [{"message": {"content": text}}], "usage": usage})
        return httpx.Response(404)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))

    def of(self, method: str, suffix: str) -> list[Any]:
        return [b for m, u, b in self.calls if m == method and suffix in u]

    def prompts(self) -> list[str]:
        return [b["messages"][0]["content"] for b in self.of("POST", "openrouter.ai")]

    def forecast_requests(self) -> list[dict]:
        return [b for b in self.of("POST", "openrouter.ai") if "superforecaster" in b["messages"][0]["content"]]


def go(fake: Fake, config: RunConfig | None = None, token: str = "tok") -> dict:
    return run(
        config or RunConfig(question_workers=1),
        metaculus_token=token,
        openrouter_key="or",
        tavily_key="tv",
        client=fake.client(),
        now=NOW,
    )


def test_no_token_skips_without_network(tmp_path: Path) -> None:
    fake = Fake([post(1)])
    log = go(fake, token="")
    assert log["skipped"] == "METACULUS_TOKEN not set"
    assert fake.calls == []
    env = {"PATH": "/usr/bin:/bin", "METACULUS_TOKEN": ""}
    out = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "metaculus_bot.py"), "--dry-run", "--out-dir", str(tmp_path)],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    assert out.stdout.strip() == "METACULUS_TOKEN not set; skipping"


# ---------------------------------------------------------------- parsing and the view


def test_already_forecast_unsupported_and_unknown_are_skipped() -> None:
    odd = post(5)
    del odd["question"]["my_forecasts"]
    group = {"id": 6, "group_of_questions": {"questions": []}}
    conditional = {"id": 7, "conditional": {"condition": {}}}
    posts = [
        post(1, forecasts=[NOW.timestamp() - 10 * 86400]),
        post(2, qtype="date"),
        post(3, status="closed"),
        odd,
        group,
        conditional,
        post(4),
    ]
    fake = Fake(posts)
    log = go(fake, RunConfig(tournaments=["33121"], question_workers=1))
    assert [r["post_id"] for r in log["results"]] == [4]
    assert log["already_forecasted"] == 1
    assert log["unsupported"] == {"date": 1, "malformed:binary": 1, "group_of_questions": 1, "conditional": 1}
    assert log["open_questions"] == {"binary": 2}
    assert log["open_binary_questions"] == 2


def test_parse_post_each_type() -> None:
    binary = MetaculusClient.parse_post(post(1), NOW)
    assert binary and binary.qtype == "binary" and binary.options == [] and binary.bounds is None
    assert binary.question_id == 1001 and binary.title == "Will thing 1 happen?"

    mc = MetaculusClient.parse_post(post(2, qtype="multiple_choice"), NOW)
    assert mc and mc.qtype == "multiple_choice" and mc.options == ["Red", "Green", "Blue"]

    numeric = MetaculusClient.parse_post(post(3, qtype="numeric"), NOW)
    assert numeric and numeric.bounds is not None
    assert numeric.bounds.cdf_size == 201 and numeric.bounds.open_lower and numeric.bounds.open_upper
    assert numeric.bounds.unit == "widgets" and numeric.bounds.nominal_max == 100

    discrete = MetaculusClient.parse_post(post(4, qtype="discrete"), NOW)
    assert discrete and discrete.bounds is not None and discrete.bounds.cdf_size == 11


def test_parse_post_rejects_bad_shapes() -> None:
    counts: dict[str, int] = {}
    bad_mc = post(1, qtype="multiple_choice")
    bad_mc["question"]["options"] = ["Only one"]
    blank_mc = post(2, qtype="multiple_choice")
    blank_mc["question"]["options"] = ["A", " "]
    reversed_range = post(3, qtype="numeric")
    reversed_range["question"]["scaling"]["range_min"] = 500
    no_scaling = post(4, qtype="numeric")
    del no_scaling["question"]["scaling"]
    text_bound = post(5, qtype="numeric")
    text_bound["question"]["scaling"]["range_max"] = "100"
    for item in (bad_mc, blank_mc, reversed_range, no_scaling, text_bound):
        assert MetaculusClient.parse_post(item, NOW, SUPPORTED_TYPES, counts) is None
    assert counts == {"malformed:multiple_choice": 2, "malformed:numeric": 3}


def test_parse_post_missing_open_bounds_default_to_open_and_zero_point_is_kept() -> None:
    item = post(1, qtype="numeric")
    del item["question"]["open_lower_bound"]
    del item["question"]["open_upper_bound"]
    item["question"]["scaling"].update(range_min=1, range_max=1000, zero_point=0.5, inbound_outcome_count=None)
    question = MetaculusClient.parse_post(item, NOW)
    assert question and question.bounds
    assert question.bounds.open_lower and question.bounds.open_upper and question.bounds.zero_point == 0.5
    assert question.bounds.cdf_size == 201


def test_parse_post_types_filter_is_silent() -> None:
    counts: dict[str, int] = {}
    assert MetaculusClient.parse_post(post(1, qtype="numeric"), NOW, ("binary",), counts) is None
    assert counts == {}


@pytest.mark.parametrize("qtype", SUPPORTED_TYPES)
def test_allowlist_strips_aggregations(qtype: str) -> None:
    payload = post(9, qtype=qtype)["question"]
    payload["aggregations"] = {"x": 1}
    payload["nr_forecasters"] = 99
    payload["community_prediction"] = 0.8812
    view = build_question_view(payload, NOW)
    expected = {
        "today",
        "title",
        "description",
        "resolution_criteria",
        "fine_print",
        "open_time",
        "close_time",
        "scheduled_resolve_time",
        "question_type",
    }
    if qtype == "multiple_choice":
        expected |= {"options"}
    if qtype in ("numeric", "discrete"):
        expected |= {"unit", "upper_bound_message", "lower_bound_message"}
    assert set(view) == expected
    dumped = json.dumps(view) + render_question_view(view)
    assert "0.7731" not in dumped and "aggregations" not in dumped and "0.8812" not in dumped and "4217" not in dumped
    question = MetaculusClient.parse_post(post(9, qtype=qtype), NOW)
    assert question is not None and "0.7731" not in json.dumps(question.view)


def test_numeric_view_has_sdk_bound_sentences() -> None:
    payload = post(9, qtype="numeric")["question"]
    payload["open_upper_bound"] = False
    payload["scaling"].update(nominal_min=-5, nominal_max=120.5)
    view = build_question_view(payload, NOW)
    assert view["upper_bound_message"] == "The outcome can not be higher than 120.5 widgets."
    assert view["lower_bound_message"] == "The question creator thinks the number is likely not lower than -5 widgets."
    rendered = render_question_view(view)
    assert "widgets" in rendered and "The outcome can not be higher than 120.5 widgets." in rendered


def test_multiple_choice_view_lists_options() -> None:
    view = build_question_view(post(9, qtype="multiple_choice")["question"], NOW)
    assert view["options"] == ["Red", "Green", "Blue"]
    assert "- Green" in render_question_view(view)


def test_models_never_see_community_prediction() -> None:
    for qtype in SUPPORTED_TYPES:
        fake = Fake([post(1, qtype=qtype)])
        go(fake)
        prompts = json.dumps(fake.of("POST", "openrouter.ai"))
        assert prompts
        assert "0.7731" not in prompts and "4217" not in prompts and "aggregations" not in prompts


def test_probability_parsing_and_clipping() -> None:
    assert parse_forecast_json('{"probability": 0.42, "reasoning": "r"}') == (0.42, "r")
    assert parse_forecast_json('{"reasoning": "r first", "probability": 0.42}') == (0.42, "r first")
    assert parse_forecast_json('Here:\n```json\n{"probability": "35%", "reasoning": "r"}\n```')[0] == 0.35
    assert parse_forecast_json('{"probability": 0.0, "reasoning": ""}')[0] == 0.01
    assert parse_forecast_json('{"probability": 1, "reasoning": ""}')[0] == 0.99
    assert parse_forecast_json('{"probability": 72, "reasoning": ""}')[0] == 0.72
    with pytest.raises(MetaculusBotError):
        parse_forecast_json("no idea")


def test_multiple_choice_parsing() -> None:
    options = ["Red", "Green", "Blue"]
    probs, reasoning = parse_multiple_choice_json(
        json.dumps({"reasoning": "r", "probabilities": {" red ": 0.5, "GREEN": 0.3, "Mauve": 0.9, "Blue": 0.2}}),
        options,
    )
    assert probs == pytest.approx({"Red": 0.5, "Green": 0.3, "Blue": 0.2}) and reasoning == "r"
    # a missing option counts as 0; the raw sum is renormalised
    probs, _ = parse_multiple_choice_json('{"probabilities": {"Red": 0.55, "Green": 0.5}}', options)
    assert probs["Blue"] == 0.0 and sum(probs.values()) == pytest.approx(1.0)
    for bad in (
        '{"probabilities": {"Red": 0.5, "Green": 0.3}}',  # sums to 0.8
        '{"probabilities": {"Red": 0.9, "Green": 0.3, "Blue": 0.2}}',  # sums to 1.4
        '{"probabilities": {"Red": -0.1, "Green": 0.6, "Blue": 0.5}}',
        '{"probabilities": {"Red": "n/a", "Green": 0.6, "Blue": 0.4}}',
        '{"reasoning": "no numbers"}',
    ):
        with pytest.raises(MetaculusBotError):
            parse_multiple_choice_json(bad, options)


def test_percentile_parsing_accepts_key_and_value_forms() -> None:
    reply = json.dumps(
        {
            "reasoning": "r",
            "percentiles": {
                "p2.5": "1,000",
                5: 2000,
                "p10": 3000.0,
                20.0: "4000",
                "30": "oops",
                "150": 5,
                "40": 5000,
                "50": 6000,
            },
        }
    )
    points, reasoning = parse_percentiles_json(reply)
    assert points == {2.5: 1000.0, 5.0: 2000.0, 10.0: 3000.0, 20.0: 4000.0, 40.0: 5000.0, 50.0: 6000.0}
    assert reasoning == "r"
    with pytest.raises(MetaculusBotError):
        parse_percentiles_json('{"percentiles": {"10": 1, "50": 2, "90": 3}}')  # fewer than 5 valid points


def test_notes_parsing_falls_back_to_raw_text() -> None:
    assert parse_notes('{"notes": "n", "follow_up_queries": ["a", "b", "c", "d"]}') == ("n", ["a", "b", "c"])
    assert parse_notes("just some prose, no json") == ("just some prose, no json", [])


# ---------------------------------------------------------------- aggregation


def test_binary_aggregation_is_the_median_and_clipped() -> None:
    assert aggregate_binary([0.2, 0.9, 0.3]) == 0.3
    assert aggregate_binary([0.2, 0.4]) == pytest.approx(0.3)
    assert aggregate_binary([0.001, 0.002]) == 0.01


def test_multiple_choice_floor_and_exact_sum() -> None:
    options = ["A", "B", "C", "D"]
    result = aggregate_multiple_choice(
        [{"A": 0.97, "B": 0.03, "C": 0.0, "D": 0.0}, {"A": 1.0, "B": 0.0, "C": 0.0, "D": 0.0}], options
    )
    assert round(sum(result.values()), 6) == 1.0
    assert all(0.001 <= v <= 0.999 for v in result.values())
    assert result["C"] == pytest.approx(0.01) and result["D"] == pytest.approx(0.01)
    assert max(result, key=result.__getitem__) == "A"
    assert all(round(v, 6) == v for v in result.values())


def test_multiple_choice_floor_scales_with_option_count() -> None:
    options = [f"o{i}" for i in range(100)]
    one_hot = {o: 0.0 for o in options}
    one_hot["o0"] = 1.0
    result = aggregate_multiple_choice([one_hot], options)
    assert result["o5"] == pytest.approx(0.005)  # min(0.01, 0.5 / 100)
    assert round(sum(result.values()), 6) == 1.0 and result["o0"] <= 0.999


def test_multiple_choice_mean_across_members() -> None:
    options = ["A", "B"]
    result = aggregate_multiple_choice([{"A": 0.6, "B": 0.4}, {"A": 0.8, "B": 0.2}], options)
    assert result == {"A": 0.7, "B": 0.3}


# ---------------------------------------------------------------- full runs


def test_dry_run_makes_no_post() -> None:
    fake = Fake([post(1)])
    log = go(fake, RunConfig(dry_run=True, question_workers=1))
    assert log["results"][0]["probability"] == 0.3 and log["results"][0]["posted"] is False
    assert fake.of("POST", "/questions/forecast/") == []
    assert fake.of("POST", "/comments/create/") == []


def test_forecast_and_private_comment_payloads_binary() -> None:
    fake = Fake([post(1)], forecast_reply='{"reasoning": "sure", "probability": 0.999}')
    go(fake)
    assert fake.of("POST", "/questions/forecast/") == [[{"question": 1001, "source": "api", "probability_yes": 0.99}]]
    comment = fake.of("POST", "/comments/create/")[0]
    assert comment["on_post"] == 1 and comment["is_private"] is True and comment["included_forecast"] is True
    assert "sure" in comment["text"] and "Digest" in comment["text"]
    assert "99.0% YES" in comment["text"]


def test_payload_multiple_choice() -> None:
    fake = Fake([post(2, qtype="multiple_choice")])
    log = go(fake)
    sent = fake.of("POST", "/questions/forecast/")[0]
    assert len(sent) == 1 and sent[0]["question"] == 1002 and sent[0]["source"] == "api"
    assert set(sent[0]) == {"question", "source", "probability_yes_per_category"}
    assert set(sent[0]["probability_yes_per_category"]) == {"Red", "Green", "Blue"}
    assert round(sum(sent[0]["probability_yes_per_category"].values()), 6) == 1.0
    assert log["results"][0]["forecast"] == sent[0]["probability_yes_per_category"]
    text = fake.of("POST", "/comments/create/")[0]["text"]
    assert "- Red: 50.0%" in text and "combined by averaging each option" in text


@pytest.mark.parametrize(("qtype", "size"), [("numeric", 201), ("discrete", 11)])
def test_payload_numeric_and_discrete(qtype: str, size: int) -> None:
    fake = Fake([post(3, qtype=qtype)])
    log = go(fake)
    sent = fake.of("POST", "/questions/forecast/")[0]
    assert set(sent[0]) == {"question", "source", "continuous_cdf"}
    cdf = sent[0]["continuous_cdf"]
    question = MetaculusClient.parse_post(post(3, qtype=qtype), NOW)
    assert question and question.bounds and len(cdf) == size
    validate_cdf(cdf, question.bounds)
    assert set(log["results"][0]["forecast"]) == {"p5", "p25", "p50", "p75", "p95"}
    text = fake.of("POST", "/comments/create/")[0]["text"]
    assert (
        "50th (median) percentile" in text and "widgets" in text and "averaging their cumulative distributions" in text
    )


def test_auth_header_format() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json={})

    client = MetaculusClient("abc", httpx.Client(transport=httpx.MockTransport(handler)))
    client.post_forecast(1, 0.5)
    assert seen[0].headers["Authorization"] == "Token abc"


def test_listing_request_carries_the_four_types() -> None:
    fake = Fake([post(1)])
    go(fake, RunConfig(tournaments=["33121"], question_workers=1))
    listing = [u for m, u, _ in fake.calls if "/posts/" in u]
    assert len(listing) == 1
    query = parse_qs(urlsplit(listing[0]).query)
    assert query["forecast_type"] == ["binary", "multiple_choice", "numeric", "discrete"]
    assert query["tournaments"] == ["33121"] and query["statuses"] == ["open"]


def test_default_config_covers_both_tournaments_and_all_types() -> None:
    config = RunConfig()
    assert config.tournaments == ["33121", "minibench"]
    assert (config.max_questions, config.max_per_24h, config.cost_ceiling_usd) == (15, 60, 6.0)
    assert (config.panel_size, config.full_per_24h, config.question_workers) == (3, 30, 3)
    assert config.include_forecasted is False and config.state_path is None
    assert set(config.types) == set(SUPPORTED_TYPES)
    assert config.forecast_reasoning_effort == "medium" and config.forecast_max_tokens == 8000


def test_types_argument_keeps_binary_only_reachable() -> None:
    fake = Fake([post(1), post(2, qtype="numeric")])
    log = go(fake, RunConfig(types=("binary",), question_workers=1))
    listing = [u for m, u, _ in fake.calls if "/posts/" in u]
    assert parse_qs(urlsplit(listing[0]).query)["forecast_type"] == ["binary"]
    assert [r["post_id"] for r in log["results"]] == [1]
    assert log["unsupported"] == {}


def test_per_run_question_cap() -> None:
    fake = Fake([post(i) for i in range(1, 9)])
    log = go(fake, RunConfig(max_questions=3, question_workers=1))
    assert len(log["results"]) == 3


def test_soonest_closing_first() -> None:
    posts = [post(1), post(2), post(3)]
    posts[0]["question"]["scheduled_close_time"] = "2027-03-01T00:00:00Z"
    posts[1]["question"]["scheduled_close_time"] = "2026-12-01T00:00:00Z"
    posts[2]["question"]["scheduled_close_time"] = "2026-12-15T00:00:00Z"
    log = go(Fake(posts), RunConfig(question_workers=2))
    assert [r["post_id"] for r in log["results"]] == [2, 3, 1]


def test_rolling_24h_cap_uses_own_forecast_times() -> None:
    recent = NOW.timestamp() - 3600
    posts = [post(i, forecasts=[recent]) for i in range(1, 4)] + [post(i) for i in range(10, 15)]
    fake = Fake(posts)
    log = go(fake, RunConfig(max_questions=5, max_per_24h=5, question_workers=1))
    assert log["forecasts_last_24h"] == 3
    assert len(log["results"]) == 2


def test_cost_ceiling_stops_processing() -> None:
    # lean: 3 model calls x $0.4 plus 2 searches x $0.008 = $1.216 per question
    fake = Fake([post(i) for i in range(1, 6)], cost=0.4)
    log = go(fake, RunConfig(cost_ceiling_usd=1.0, full_per_24h=0, question_workers=1))
    assert len(log["results"]) == 1
    assert log["stopped"] == "cost ceiling reached"
    assert log["usage"]["cost_usd"] == pytest.approx(1.216)
    assert log["results"][0]["cost_usd"] == pytest.approx(1.216)


def test_search_fees_count_as_spend() -> None:
    # full: 6 model calls x $0.01, 5 basic searches and 1 advanced follow-up
    fake = Fake([post(1)])
    log = go(fake, RunConfig(question_workers=1, followup_search_depth="advanced"))
    usage = log["usage"]
    assert (usage["calls"], usage["searches"]) == (6, 6)
    assert usage["search_usd"] == pytest.approx(5 * 0.008 + 0.016)
    assert usage["cost_usd"] == pytest.approx(0.06 + 0.056)
    assert log["results"][0]["cost_usd"] == pytest.approx(0.116)


def test_failed_searches_are_not_billed() -> None:
    class SearchDown(Fake):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if "api.tavily.com" in str(request.url):
                self.calls.append((request.method, str(request.url), None))
                return httpx.Response(432, json={"detail": "usage limit exceeded"})
            return super().__call__(request)

    log = go(SearchDown([post(1)]), RunConfig(question_workers=1))
    assert log["results"][0]["error"].startswith("MetaculusBotError: all searches failed")
    assert log["results"][0]["posted"] is False
    assert (log["usage"]["searches"], log["usage"]["search_usd"]) == (0, 0)


def plan(used: int, limit: int = 1000, **more: Any) -> dict:
    return {"key": {"usage": used, "limit": None}, "account": {"plan_usage": used, "plan_limit": limit, **more}}


def test_search_credits_left_on_the_key() -> None:
    def credits(usage: dict | None) -> int | None:
        return fetch_search_credits(Fake([], usage=usage).client(), "tv")

    assert credits(plan(24)) == 976
    assert credits(plan(1200)) == 0  # never negative
    assert credits(plan(1000, paygo_usage=30, paygo_limit=100)) == 70  # pay-as-you-go counts when it is on
    assert credits(plan(1000, paygo_usage=0, paygo_limit=None)) == 0
    assert credits({"key": {"usage": 90, "limit": 100}, "account": {"plan_usage": 0, "plan_limit": 1000}}) == 10
    # Unknown: no plan limit in the reply, a reply that is not an object, an error status.
    assert credits({"account": {"plan_usage": 5, "plan_limit": None}}) is None
    assert credits({"results": []}) is None
    assert credits(None) is None


def test_searches_per_question_spread_the_credits_over_the_month() -> None:
    day = datetime(2026, 12, 8, 16, 0, tzinfo=UTC)  # 24 days left, the 8th included
    assert searches_per_question(888, day, 1) == 8  # 37 a day for one question: the full 5 + 3
    assert searches_per_question(888, day, 7) == 5
    assert searches_per_question(888, day, 15) == 3  # never under 3 while credits remain
    assert searches_per_question(40, datetime(2026, 12, 31, 9, 0, tzinfo=UTC), 6) == 6  # last day: use what is left
    assert searches_per_question(None, day, 50) == 8  # unknown credits: no limit


def test_low_search_credits_shorten_the_research() -> None:
    # NOW is Nov 28: 3 days left. 45 credits for one question a day is 15 each, so the full plan runs.
    rich = go(Fake([post(1)], usage=plan(955)))
    assert (rich["search_credits_left"], rich["searches_per_question"]) == (45, 8)
    assert (rich["results"][0]["searches"], rich["results"][0]["search_passes"]) == (6, 2)
    # 30 credits for two questions is 5 each: five planned searches and no follow-up.
    tight = go(Fake([post(1), post(2)], usage=plan(970)))
    assert tight["searches_per_question"] == 5
    assert [(r["searches"], r["search_passes"]) for r in tight["results"]] == [(5, 1), (5, 1)]
    assert all(r["posted"] and r["mode"] == "full" for r in tight["results"])
    # 12 credits for two questions is 2 each, raised to the floor of 3.
    scarce = go(Fake([post(1), post(2)], usage=plan(988)))
    assert scarce["searches_per_question"] == 3
    assert [r["searches"] for r in scarce["results"]] == [3, 3]


def test_no_search_credits_means_no_spend_and_no_failure(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    # 4 credits: enough to research one question, not two.
    fake = Fake([post(1), post(2)], usage=plan(996))
    log = go(fake, RunConfig(state_path=str(state), question_workers=1))
    assert log["stopped"] == "search credits exhausted"
    assert [r["post_id"] for r in log["results"]] == [1]
    assert load_state(str(state)) == {}  # the question that was not started is not a failure
    # None left: nothing is started and no model call is made.
    fake = Fake([post(1), post(2)], usage=plan(1000))
    log = go(fake, RunConfig(state_path=str(state), question_workers=1))
    assert log["stopped"] == "search credits exhausted" and log["results"] == []
    assert fake.of("POST", "openrouter.ai") == [] and log["usage"]["cost_usd"] == 0


def test_recent_questions_slow_the_searching(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    now = NOW.timestamp()
    # 20 questions in the last 48 hours is 10 a day; 90 credits over 3 days is 30 a day: 3 searches per question.
    state.write_text(json.dumps({"failures": {}, "spend": [[now - 3600, 1.0, 12], [now - 40 * 3600, 1.0, 8]]}))
    log = go(Fake([post(1)], usage=plan(910)), RunConfig(state_path=str(state), question_workers=1))
    assert log["searches_per_question"] == 3
    assert load_spend(str(state))[-1][2] == 1  # this run's question count is saved for the next run
    # An entry from before the count existed still loads, as 0 questions.
    state.write_text(json.dumps({"failures": {}, "spend": [[now - 3600, 1.0]]}))
    assert load_spend(str(state)) == [(now - 3600, 1.0, 0)]


def test_tavily_excludes_forecasting_sites_and_drops_their_hits() -> None:
    fake = Fake([post(1)])
    go(fake)
    searches = fake.of("POST", "api.tavily.com")
    assert searches and all(s["exclude_domains"] == EXCLUDED_DOMAINS for s in searches)
    for domain in ("metaculus.com", "polymarket.com", "manifold.markets", "kalshi.com", "predictit.org"):
        assert domain in searches[0]["exclude_domains"]
    later = [
        p for p in fake.prompts() if "research digest for a forecaster" in p or "research notes for a forecaster" in p
    ]
    assert later and "polymarket" not in json.dumps(later)


def test_error_in_one_question_does_not_stop_run() -> None:
    fake = Fake([post(1), post(2)], forecast_reply="garbage")
    log = go(fake)
    assert len(log["results"]) == 2 and all(r["error"] for r in log["results"])
    assert fake.of("POST", "/questions/forecast/") == []


def test_listing_failure_is_logged_not_raised() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={})

    log = run(
        RunConfig(),
        metaculus_token="bad",
        openrouter_key="or",
        tavily_key="tv",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        now=NOW,
    )
    assert log["fatal"] is True and "listing questions failed" in log["error"]


# ---------------------------------------------------------------- full mode, panel, lean mode


def test_full_mode_runs_two_research_passes_and_a_panel() -> None:
    fake = Fake([post(1)])
    log = go(fake, RunConfig(followup_search_depth="advanced", question_workers=1))
    result = log["results"][0]
    assert result["mode"] == "full" and result["searches"] == 6 and result["search_passes"] == 2
    assert result["queries"] == ["q1", "q2", "q3", "q4", "q5", "follow up"]
    depths = [s["search_depth"] for s in fake.of("POST", "api.tavily.com")]
    assert depths == ["basic"] * 5 + ["advanced"]
    assert len(fake.forecast_requests()) == 3 and len(result["members"]) == 3
    assert log["usage"]["calls"] == 1 + 1 + 1 + 3 and log["modes"] == {"full": 1, "lean": 0}
    for body in fake.forecast_requests():
        assert body["reasoning"] == {"effort": "medium"} and "temperature" not in body and body["max_tokens"] == 8000
    other = [b for b in fake.of("POST", "openrouter.ai") if "superforecaster" not in b["messages"][0]["content"]]
    assert other and all("reasoning" not in b and b["temperature"] == 0.3 for b in other)
    text = fake.of("POST", "/comments/create/")[0]["text"]
    assert "Made from 3 independent forecasts, combined by taking the median, after 6 web searches in 2 passes." in text


def test_full_mode_without_follow_ups_is_one_pass() -> None:
    fake = Fake([post(1)], notes_reply="plain notes, no json at all")
    log = go(fake)
    result = log["results"][0]
    assert result["searches"] == 5 and result["search_passes"] == 1
    assert "in 1 pass." in fake.of("POST", "/comments/create/")[0]["text"]
    digest = [p for p in fake.prompts() if "research digest for a forecaster" in p][0]
    assert "plain notes, no json at all" in digest


def test_binary_panel_takes_the_median() -> None:
    fake = Fake(
        [post(1)],
        forecast_reply=[
            '{"reasoning": "a", "probability": 0.2}',
            '{"reasoning": "b", "probability": 0.6}',
            '{"reasoning": "c", "probability": 0.3}',
        ],
    )
    log = go(fake)
    assert log["results"][0]["probability"] == 0.3
    sent = fake.of("POST", "/questions/forecast/")[0][0]["probability_yes"]
    assert sent == 0.3


def test_dropped_member_does_not_abort_the_question() -> None:
    replies = ["total garbage", '{"reasoning": "b", "probability": 0.6}', '{"reasoning": "c", "probability": 0.4}']
    fake = Fake([post(1)], forecast_reply=replies)
    log = go(fake)
    result = log["results"][0]
    assert result["error"] is None and result["posted"] is True
    assert sum(1 for m in result["members"] if "error" in m) == 1
    assert result["probability"] == pytest.approx(0.5)
    assert "2 of 3 independent forecasts" in fake.of("POST", "/comments/create/")[0]["text"]


def test_bad_numeric_member_is_dropped_by_cdf_validation() -> None:
    far = json.dumps(
        {"reasoning": "x", "percentiles": {k: 10_000_000 + i for i, k in enumerate(["2.5", "5", "10", "20", "30"])}}
    )
    decreasing = json.dumps({"reasoning": "x", "percentiles": {"2.5": 90, "5": 80, "10": 70, "20": 60, "30": 50}})
    fake = Fake([post(3, qtype="numeric")], forecast_reply=[far, decreasing, NUMERIC_REPLY])
    log = go(fake)
    result = log["results"][0]
    assert result["posted"] is True and sum(1 for m in result["members"] if "error" in m) == 2


@pytest.mark.parametrize("qtype", SUPPORTED_TYPES)
def test_all_members_failing_posts_nothing(qtype: str) -> None:
    fake = Fake([post(1, qtype=qtype)], forecast_reply="I cannot say")
    log = go(fake)
    result = log["results"][0]
    assert result["error"] and "no valid forecast" in result["error"] and result["posted"] is False
    assert fake.of("POST", "/questions/forecast/") == [] and fake.of("POST", "/comments/create/") == []
    assert len(result["members"]) == 3


def test_all_searches_failing_posts_nothing() -> None:
    def failing(request: httpx.Request) -> httpx.Response:
        if "tavily" in str(request.url):
            return httpx.Response(500, json={})
        return fake(request)

    fake = Fake([post(1)])
    log = run(
        RunConfig(question_workers=1),
        metaculus_token="tok",
        openrouter_key="or",
        tavily_key="tv",
        client=httpx.Client(transport=httpx.MockTransport(failing)),
        now=NOW,
    )
    assert "all searches failed" in log["results"][0]["error"]
    assert fake.of("POST", "/questions/forecast/") == []


def test_lean_switch_at_full_per_24h() -> None:
    fake = Fake([post(i) for i in range(1, 5)])
    log = go(fake, RunConfig(full_per_24h=2, question_workers=1))
    assert [r["mode"] for r in log["results"]] == ["full", "full", "lean", "lean"]
    assert log["modes"] == {"full": 2, "lean": 2}
    lean = log["results"][3]
    assert lean["searches"] == 2 and lean["search_passes"] == 1 and len(lean["members"]) == 1
    assert len(fake.forecast_requests()) == 3 + 3 + 1 + 1
    assert all(b["max_tokens"] == 1800 and "reasoning" not in b for b in fake.forecast_requests()[6:])
    assert "lean mode" in fake.of("POST", "/comments/create/")[3]["text"]


def test_lean_switch_counts_forecasts_from_the_last_24_hours() -> None:
    recent = NOW.timestamp() - 3600
    posts = [post(i, forecasts=[recent]) for i in range(1, 3)] + [post(10), post(11)]
    log = go(Fake(posts), RunConfig(full_per_24h=3, question_workers=1))
    assert [r["mode"] for r in log["results"]] == ["full", "lean"]


def test_include_forecasted_forecasts_again_and_resets_the_mode_counter() -> None:
    recent = NOW.timestamp() - 3600
    posts = [post(1, forecasts=[recent]), post(2, forecasts=[recent])]
    fake = Fake(posts)
    assert go(fake, RunConfig(question_workers=1))["results"] == []
    log = go(fake, RunConfig(include_forecasted=True, full_per_24h=1, question_workers=1))
    assert [r["mode"] for r in log["results"]] == ["full", "lean"]
    assert all(r["posted"] for r in log["results"]) and len(fake.of("POST", "/questions/forecast/")) == 2


def test_state_file_skips_after_three_failures(tmp_path: Path) -> None:
    state = tmp_path / "sub" / "state.json"
    config = RunConfig(state_path=str(state), question_workers=1, panel_size=1, full_per_24h=0)
    fake = Fake([post(1), post(2)], forecast_reply="garbage")
    first = go(fake, config)
    assert len(first["results"]) == 2 and json.loads(state.read_text())["failures"] == {"1001": 1, "1002": 1}
    go(fake, config)
    go(fake, config)
    assert json.loads(state.read_text())["failures"] == {"1001": 3, "1002": 3}
    fourth = go(fake, config)
    assert fourth["results"] == [] and fourth["skipped_after_failures"] == [1, 2]
    # a skipped question no longer uses the allowance, so others still run
    fake.posts.append(post(3))
    fifth = go(fake, config)
    assert [r["post_id"] for r in fifth["results"]] == [3] and fifth["skipped_after_failures"] == [1, 2]
    assert not list(state.parent.glob("*.tmp"))


def test_crypto_and_spoken_word_questions_are_never_researched() -> None:
    crypto, speech, wanted = post(1), post(2), post(3)
    crypto["question"]["title"] = "What will the price of Bitcoin be on December 31?"
    speech["question"]["title"] = 'Will Trump say "tariff" in his address?'
    fake = Fake([crypto, speech, wanted])
    log = go(fake, RunConfig(question_workers=1))
    assert [r["post_id"] for r in log["results"]] == [3] and log["skipped_not_wanted"] == [1, 2]


def test_state_file_forgets_failures_of_questions_that_are_no_longer_open(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"failures": {"1001": 2, "999999": 3}, "spend": []}))
    go(Fake([post(1), post(2)], forecast_reply="garbage"), RunConfig(state_path=str(state), question_workers=1))
    assert json.loads(state.read_text())["failures"] == {"1001": 3, "1002": 1}


def test_spend_of_the_last_24_hours_switches_to_lean_mode(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    now = NOW.timestamp()
    # $3.99 spent an hour ago counts; $50 spent 30 hours ago does not; the 60-hour-old entry is dropped on save.
    state.write_text(
        json.dumps({"failures": {}, "spend": [[now - 3600, 3.99], [now - 30 * 3600, 50.0], [now - 60 * 3600, 1.0]]})
    )
    fake = Fake([post(1), post(2)], cost=0.01)
    log = go(fake, RunConfig(state_path=str(state), question_workers=1, daily_full_budget_usd=4.0))
    # The first question starts under the budget (full: 6 model calls, $0.06); the second starts over it (lean).
    assert [r["mode"] for r in log["results"]] == ["full", "lean"]
    assert log["spent_last_24h_usd"] == 3.99
    saved = json.loads(state.read_text())["spend"]
    assert [round(item[0] - now) for item in saved] == [-3600, -30 * 3600, 0]
    assert saved[-1][1] == pytest.approx(log["usage"]["cost_usd"])


def test_spend_guard_needs_no_state_file() -> None:
    log = go(Fake([post(1), post(2)], cost=0.7), RunConfig(question_workers=1, daily_full_budget_usd=4.0))
    # Without a state file only this run's own spend counts: $4.20 after the first question (six model calls),
    # which is over the $4 budget and under the $6 ceiling of one run, so the second question is lean.
    assert [r["mode"] for r in log["results"]] == ["full", "lean"]


def test_forecast_post_is_retried_on_a_server_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("forecastlab.metaculus_bot.time.sleep", lambda seconds: None)
    fake = Fake([post(1)], forecast_post_statuses=[503, 429])
    log = go(fake)
    assert log["results"][0]["posted"] is True and log["results"][0]["error"] is None
    assert len(fake.of("POST", "/questions/forecast/")) == 3 and len(fake.of("POST", "/comments/create/")) == 1


def test_rejected_forecast_is_not_resent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("forecastlab.metaculus_bot.time.sleep", lambda seconds: None)
    fake = Fake([post(1)], forecast_post_statuses=[400])
    log = go(fake)
    assert log["results"][0]["posted"] is False and "HTTPStatusError" in log["results"][0]["error"]
    assert len(fake.of("POST", "/questions/forecast/")) == 1 and fake.of("POST", "/comments/create/") == []


def test_forecast_post_gives_up_after_three_server_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("forecastlab.metaculus_bot.time.sleep", lambda seconds: None)
    fake = Fake([post(1)], forecast_post_statuses=[500, 502, 503])
    log = go(fake)
    assert log["results"][0]["posted"] is False and log["results"][0]["error"]
    assert len(fake.of("POST", "/questions/forecast/")) == 3


def test_multiple_choice_reply_in_percentages_is_accepted() -> None:
    reply = '{"reasoning": "r", "probabilities": {"Red": 50, "Green": 30, "Blue": 20}}'
    log = go(Fake([post(1, qtype="multiple_choice")], forecast_reply=reply))
    assert log["results"][0]["forecast"] == {"Red": 0.5, "Green": 0.3, "Blue": 0.2}


def test_outcome_count_given_as_a_whole_float_is_accepted() -> None:
    item = post(1, qtype="discrete")
    item["question"]["scaling"]["inbound_outcome_count"] = 10.0
    question = MetaculusClient.parse_post(item)
    assert question is not None and question.bounds is not None and question.bounds.cdf_size == 11


def test_results_carry_the_question_facts() -> None:
    log = go(Fake([post(1, qtype="multiple_choice"), post(2, qtype="discrete"), post(3)]))
    by_id = {r["post_id"]: r["info"] for r in log["results"]}
    assert by_id[1] == {"options": ["Red", "Green", "Blue"]}
    assert by_id[2]["cdf_size"] == 11 and by_id[2]["range_max"] == 100.0 and by_id[2]["unit"] == "widgets"
    assert by_id[3] == {}


def test_state_file_missing_or_corrupt_is_empty(tmp_path: Path) -> None:
    assert load_state(None) == {} and load_state(str(tmp_path / "none.json")) == {}
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert load_state(str(bad)) == {}
    bad.write_text('{"failures": ["x"]}')
    assert load_state(str(bad)) == {}
    config = RunConfig(state_path=str(bad), question_workers=1)
    assert len(go(Fake([post(1)]), config)["results"]) == 1


def test_dry_run_does_not_write_state(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    go(Fake([post(1)], forecast_reply="garbage"), RunConfig(dry_run=True, state_path=str(state), question_workers=1))
    assert not state.exists()


def test_reasoning_fallback_on_http_400() -> None:
    fake = Fake([post(1)], reject_reasoning=True)
    log = go(fake)
    result = log["results"][0]
    assert result["posted"] is True and all(m.get("reasoning_fallback") for m in result["members"])
    requests = fake.forecast_requests()
    with_reasoning = [b for b in requests if "reasoning" in b]
    retried = [b for b in requests if "reasoning" not in b]
    assert len(with_reasoning) == 3 and len(retried) == 3
    assert all(b["temperature"] == 0.3 and b["max_tokens"] == 2500 for b in retried)
    assert log["usage"]["reasoning_fallbacks"] == 3


def test_reasoning_fallback_direct() -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if "reasoning" in body:
            return httpx.Response(400, json={"error": "nope"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {"cost": 0.5}})

    chat = OpenRouterChat("k", httpx.Client(transport=httpx.MockTransport(handler)), "m", CostTracker(ceiling_usd=9))
    done = chat.complete_detailed("hi", 8000, "medium")
    assert done.text == "ok" and done.reasoning_fallback is True
    assert (
        seen[0]["reasoning"] == {"effort": "medium"} and "temperature" not in seen[0] and seen[0]["max_tokens"] == 8000
    )
    assert seen[1]["temperature"] == 0.3 and seen[1]["max_tokens"] == 2500 and "reasoning" not in seen[1]
    # without reasoning a 400 is an error, and nothing is retried
    seen.clear()
    plain = OpenRouterChat(
        "k", httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(400, text="bad"))), "m", CostTracker(9)
    )
    with pytest.raises(MetaculusBotError):
        plain.complete("hi", 100)


def test_cost_tracker_is_thread_safe() -> None:
    tracker = CostTracker(ceiling_usd=1e9)

    def worker() -> None:
        for _ in range(2000):
            tracker.add(0.001, 3, 2)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert tracker.calls == 16000 and tracker.prompt_tokens == 48000 and tracker.completion_tokens == 32000
    assert tracker.spent_usd == pytest.approx(16.0)


def test_questions_run_in_parallel_with_stable_order() -> None:
    fake = Fake([post(i) for i in range(1, 7)])
    log = go(fake, RunConfig(question_workers=3, full_per_24h=0))
    assert [r["post_id"] for r in log["results"]] == [1, 2, 3, 4, 5, 6]
    assert all(r["posted"] for r in log["results"])


# ---------------------------------------------------------------- script


def load_script():
    spec = importlib.util.spec_from_file_location("metaculus_bot_script", ROOT / "scripts" / "metaculus_bot.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_script_flags_summary_and_details(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    script = load_script()
    captured: dict[str, RunConfig] = {}

    def fake_run(config: RunConfig, **_: Any) -> dict:
        captured["config"] = config
        return {
            "results": [
                {
                    "post_id": 7, "question_id": 1007, "title": "A title", "qtype": "numeric", "mode": "lean",
                    "forecast": {"p5": 1, "p25": 2, "p50": 3, "p75": 4, "p95": 5}, "posted": False, "error": None,
                    "members": [{"percentiles": {"p50": 3}}], "searches": 4, "search_passes": 1, "cost_usd": 0.05, "warnings": [],
                },
                {
                    "post_id": 8, "question_id": 1008, "title": "B", "qtype": "binary", "mode": "full", "forecast": None,
                    "posted": False, "error": "boom", "members": [{"error": "x"}], "searches": 6, "search_passes": 2,
                    "cost_usd": 0.3, "warnings": [],
                },
            ],
            "open_questions": {"binary": 3, "numeric": 2},
            "open_binary_questions": 3,
            "search_credits_left": 640,
            "searches_per_question": 5,
            "usage": {"cost_usd": 0.35},
        }  # fmt: skip

    monkeypatch.setattr(script, "run", fake_run)
    monkeypatch.setenv("METACULUS_TOKEN", "secret-token-value")
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret-or-key")
    args = [
        "--dry-run", "--include-forecasted", "--panel-size", "2", "--full-per-24h", "5", "--question-workers", "4",
        "--types", "binary,numeric", "--state-file", str(tmp_path / "s.json"), "--reasoning-effort", "none",
        "--followup-search-depth", "advanced", "--print-details", "--out-dir", str(tmp_path),
    ]  # fmt: skip
    assert script.main(args) == 0
    config = captured["config"]
    assert (
        config.tournaments == ["33121", "minibench"] and config.max_questions == 15 and config.cost_ceiling_usd == 6.0
    )
    assert (config.panel_size, config.full_per_24h, config.question_workers) == (2, 5, 4)
    assert (
        config.include_forecasted
        and config.types == ("binary", "numeric")
        and config.state_path == str(tmp_path / "s.json")
    )
    assert config.forecast_reasoning_effort is None and config.followup_search_depth == "advanced" and config.dry_run
    assert config.panel_lenses and config.critic and config.critic_reasoning_effort == "high"
    out = capsys.readouterr().out
    assert "dry run: open binary=3 forecast=1 posted=0 errors=1 cost=$0.3500 stopped=no" in out
    assert "open=5 lean=1" in out
    assert "search credits left=640 searches per question=5" in out
    assert "failed: [binary] post 8 mode=full error=boom" in out
    assert "[numeric] post 7 'A title'" in out and "mode=lean" in out and "error: boom" in out and "member 1:" in out
    assert "secret" not in out


def test_script_prints_warnings_in_the_job_log(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    script = load_script()

    def fake_run(config: RunConfig, **_: Any) -> dict:
        return {
            "results": [
                {
                    "post_id": 9, "question_id": 1009, "title": "C", "qtype": "binary", "mode": "full",
                    "forecast": 0.4, "posted": True, "error": None, "members": [], "searches": 3, "search_passes": 1,
                    "cost_usd": 0.2, "warnings": ["web research failed, Tavily used: HTTP 500", "critic failed, panel answer kept: x"],
                },
            ],
            "open_questions": {"binary": 1},
            "open_binary_questions": 1,
            "usage": {"cost_usd": 0.2},
        }  # fmt: skip

    monkeypatch.setattr(script, "run", fake_run)
    monkeypatch.setenv("METACULUS_TOKEN", "secret-token-value")
    assert script.main(["--state-file", str(tmp_path / "s.json"), "--out-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "warning: [binary] post 9 web research failed, Tavily used: HTTP 500" in out
    assert "warning: [binary] post 9 critic failed, panel answer kept: x" in out
    assert "forecast: " not in out and "secret" not in out


def test_openai_model_ids_route_to_openai() -> None:
    assert is_openai_model("gpt-6.3-astra") and is_openai_model("GPT-6.2-sol") and is_openai_model("o3")
    assert not is_openai_model("anthropic/claude-sonnet-5.5") and not is_openai_model("openai/gpt-6.3-astra")
    assert not is_openai_model("m")


def test_openai_chat_request_shape_and_cost_from_list_price() -> None:
    seen: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("Authorization", ""), json.loads(request.content)))
        usage = {"prompt_tokens": 1_000_000, "completion_tokens": 100_000}  # no "cost": OpenAI sends none
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": usage})

    costs = CostTracker(ceiling_usd=99)
    chat = OpenRouterChat("sk-test", httpx.Client(transport=httpx.MockTransport(handler)), "gpt-6.3-astra", costs)
    assert chat.complete_detailed("hi", 8000, "medium").text == "ok"
    url, auth, body = seen[0]
    assert url == "https://api.openai.com/v1/chat/completions" and auth == "Bearer sk-test"
    assert body["reasoning_effort"] == "medium" and body["max_completion_tokens"] == 12000
    assert "temperature" not in body and "max_tokens" not in body and "reasoning" not in body and "usage" not in body
    assert costs.spent_usd == pytest.approx(8.0 + 4.0)  # $8 per M in, $40 per M out
    # no reasoning asked: low effort, never a temperature
    chat.complete("hi", 400)
    assert seen[1][2]["reasoning_effort"] == "low" and "temperature" not in seen[1][2]
    # an OpenAI model with no listed price counts at the dearest rate
    other = OpenRouterChat("k", httpx.Client(transport=httpx.MockTransport(handler)), "gpt-9-new", CostTracker(99))
    other.complete("hi", 10)
    assert other.costs.spent_usd == pytest.approx(10.0 + 5.0)


def test_openai_error_is_named_and_not_retried() -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(400, json={"error": {"message": "bad"}})

    chat = OpenRouterChat("k", httpx.Client(transport=httpx.MockTransport(handler)), "gpt-6.2-sol", CostTracker(9))
    with pytest.raises(MetaculusBotError, match="OpenAI HTTP 400"):
        chat.complete_detailed("hi", 8000, "medium")
    assert len(seen) == 1


def test_full_run_on_openai_uses_research_and_lean_models() -> None:
    fake = Fake([post(1), post(2)])
    config = RunConfig(
        question_workers=1,
        model="gpt-6.3-astra",
        research_model="gpt-6.2-sol",
        lean_model="gpt-6.2-sol",
        full_per_24h=1,
    )
    log = run(config, metaculus_token="tok", openrouter_key="", openai_key="oa", tavily_key="tv", client=fake.client())
    assert [r["posted"] for r in log["results"]] == [True, True] and not any(r["error"] for r in log["results"])
    assert [r["mode"] for r in log["results"]] == ["full", "lean"]
    assert fake.of("POST", "openrouter.ai") == []
    model_calls = fake.of("POST", "api.openai.com")
    forecasts = [b for b in model_calls if "superforecaster" in b["messages"][0]["content"]]
    research = [b for b in model_calls if "superforecaster" not in b["messages"][0]["content"]]
    assert [b["model"] for b in forecasts] == ["gpt-6.3-astra"] * 3 + ["gpt-6.2-sol"]
    assert research and {b["model"] for b in research} == {"gpt-6.2-sol"}
    assert log["model"] == "gpt-6.3-astra" and log["research_model"] == "gpt-6.2-sol"
    comments = fake.of("POST", "/comments/create/")
    assert "gpt-6.3-astra" in json.dumps(comments[0]) and "gpt-6.2-sol" in json.dumps(comments[1])


def test_openai_model_without_its_key_skips() -> None:
    fake = Fake([post(1)])
    log = run(
        RunConfig(model="gpt-6.3-astra"),
        metaculus_token="tok",
        openrouter_key="or",
        tavily_key="tv",
        client=fake.client(),
    )
    assert log["skipped"] == "model or search key missing" and fake.calls == []


def _binary(p: float) -> str:
    return json.dumps({"reasoning": f"r{p}", "probability": p})


def test_panel_members_each_get_one_angle() -> None:
    fake = Fake([post(1)])
    go(fake, RunConfig(question_workers=1, panel_lenses=True))
    prompts = [b["messages"][0]["content"] for b in fake.forecast_requests()]
    assert len(prompts) == 3
    for _, lens in PANEL_LENSES:
        assert sum(lens in p for p in prompts) == 1
    plain = Fake([post(1)])
    go(plain, RunConfig(question_workers=1))
    assert not any(lens in b["messages"][0]["content"] for _, lens in PANEL_LENSES for b in plain.forecast_requests())


def test_critic_reviews_the_panel_and_gets_equal_weight() -> None:
    fake = Fake([post(1)], forecast_reply=[_binary(0.3), _binary(0.3), _binary(0.3), _binary(0.7)])
    log = go(fake, RunConfig(question_workers=1, panel_lenses=True, critic=True))
    model_calls = fake.of("POST", "openrouter.ai")
    reviews = [b for b in model_calls if "lead forecaster reviewing a panel" in b["messages"][0]["content"]]
    assert len(reviews) == 1 and reviews[0]["reasoning"] == {"effort": "high"}
    review = reviews[0]["messages"][0]["content"]
    assert "Forecaster 1 (outside view)" in review and "Forecaster 3 (red team)" in review and "r0.3" in review
    assert "0.7731" not in review and "4217" not in review  # still blind to the community prediction
    sent = fake.of("POST", "/questions/forecast/")
    assert sent == [[{"question": 1001, "source": "api", "probability_yes": 0.5}]]
    result = log["results"][0]
    assert result["critic"] == {"probability": 0.7} and result["probability"] == 0.5
    comment = json.dumps(fake.of("POST", "/comments/create/"))
    assert "lead forecaster" in comment and "r0.7" in comment and "different angle" in comment


def test_failed_critic_keeps_the_panel_answer() -> None:
    fake = Fake([post(1)], forecast_reply=[_binary(0.3), _binary(0.3), _binary(0.3), "no idea"])
    log = go(fake, RunConfig(question_workers=1, critic=True))
    result = log["results"][0]
    assert result["probability"] == 0.3 and result["posted"] and not result["error"]
    assert "error" in result["critic"] and any("critic failed" in w for w in result["warnings"])


def test_no_critic_in_lean_mode() -> None:
    fake = Fake([post(1)])
    log = go(fake, RunConfig(question_workers=1, critic=True, full_per_24h=0))
    assert log["results"][0]["mode"] == "lean" and log["results"][0]["critic"] is None
    assert not any("lead forecaster" in b["messages"][0]["content"] for b in fake.of("POST", "openrouter.ai"))


def test_script_can_switch_off_angles_and_critic(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = load_script()
    captured: dict[str, RunConfig] = {}

    def fake_run(config: RunConfig, **_: Any) -> dict:
        captured["config"] = config
        return {"results": [], "usage": {}}

    monkeypatch.setattr(script, "run", fake_run)
    monkeypatch.setenv("METACULUS_TOKEN", "t")
    args = ["--dry-run", "--no-lenses", "--no-critic", "--critic-reasoning-effort", "none", "--out-dir", str(tmp_path)]
    assert script.main(args) == 0
    config = captured["config"]
    assert not config.panel_lenses and not config.critic and config.critic_reasoning_effort is None


WEB_CONFIG = {"model": "gpt-6.3-astra", "research_model": "gpt-6.2-sol", "lean_model": "gpt-6.2-sol"}


def go_web(fake: Fake, **overrides: Any) -> dict:
    config = RunConfig(question_workers=1, research_backend="openai-web", **{**WEB_CONFIG, **overrides})
    return run(config, metaculus_token="tok", openrouter_key="", openai_key="oa", tavily_key="tv", client=fake.client())


def test_web_research_replaces_tavily_searches() -> None:
    fake = Fake([post(1)])
    log = go_web(fake)
    web = fake.of("POST", "/v1/responses")
    assert len(web) == 1
    body = web[0]
    assert body["model"] == "gpt-6.2-sol" and body["max_tool_calls"] == 6
    assert body["tools"] == [{"type": "web_search", "filters": {"blocked_domains": list(EXCLUDED_DOMAINS)}}]
    assert "0.7731" not in body["input"] and "4217" not in body["input"]  # blind to the community prediction
    assert "Run at least 5 separate searches" in body["input"]
    assert [c for c in fake.calls if "api.tavily.com/search" in c[1]] == []
    result = log["results"][0]
    assert result["posted"] and not result["error"] and result["searches"] == 2 and result["warnings"] == []
    digests = [
        b
        for b in fake.of("POST", "api.openai.com/v1/chat")
        if "You write the research digest" in b["messages"][0]["content"]
    ]
    assert len(digests) == 1 and "Web notes: the index rose 0.3%" in digests[0]["messages"][0]["content"]
    assert log["usage"]["searches"] == 2 and log["usage"]["search_usd"] == pytest.approx(0.05)
    assert log["research_backend"] == "openai-web"


def test_web_research_lean_uses_fewer_searches() -> None:
    fake = Fake([post(1)])
    log = go_web(fake, full_per_24h=0)
    assert log["results"][0]["mode"] == "lean" and fake.of("POST", "/v1/responses")[0]["max_tool_calls"] == 4


def test_failed_web_research_falls_back_to_tavily() -> None:
    fake = Fake([post(1)], web_status=500)
    log = go_web(fake)
    result = log["results"][0]
    assert result["posted"] and not result["error"]
    assert any("web research failed, Tavily used" in w for w in result["warnings"])
    assert [c for c in fake.calls if "api.tavily.com/search" in c[1]]


def test_web_research_flags_cited_blocked_sites() -> None:
    fake = Fake([post(1)], web_urls=["https://example.org/a", "https://www.polymarket.com/event/x"])
    result = go_web(fake)["results"][0]
    assert any("cited blocked sites" in w and "www.polymarket.com" in w for w in result["warnings"])


def test_web_research_needs_an_openai_research_model() -> None:
    fake = Fake([post(1)])
    config = RunConfig(question_workers=1, research_backend="openai-web")  # an OpenRouter model: Tavily as before
    log = run(config, metaculus_token="tok", openrouter_key="or", tavily_key="tv", client=fake.client())
    assert fake.of("POST", "/v1/responses") == [] and log["results"][0]["posted"]


def test_web_billing_pause_preserves_question_retries(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"failures": {"1001": 2}}))
    fake = Fake([post(1), post(2)], web_status=402)
    for hour in range(12, 16):
        log = run(
            RunConfig(question_workers=1, research_backend="openai-web", state_path=str(state), **WEB_CONFIG),
            metaculus_token="tok", openrouter_key="", openai_key="oa", tavily_key="tv",
            client=fake.client(), now=NOW.replace(hour=hour),
        )
        assert log["results"][0]["deferred"] and len(log["results"]) == 1
        assert "credits unavailable" in log["stopped"]
        assert log["usage"]["cost_usd"] == 0
        assert load_state(str(state)) == {"1001": 2}
    assert not fake.of("POST", "tavily.com/search")
    assert not fake.of("POST", "/questions/forecast/")
    fake.web_status = 200
    recovered = run(
        RunConfig(question_workers=1, research_backend="openai-web", state_path=str(state), **WEB_CONFIG),
        metaculus_token="tok", openrouter_key="", openai_key="oa", tavily_key="tv",
        client=fake.client(), now=NOW.replace(hour=16),
    )
    assert [r["posted"] for r in recovered["results"]] == [True, True]
    assert load_state(str(state)) == {}


@pytest.mark.parametrize("status", [402, 429])
def test_panel_credit_failure_defers_without_losing_spend(tmp_path: Path, status: int) -> None:
    class Depleted(Fake):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if "openrouter.ai" in str(request.url) and b"superforecaster" in request.content:
                return httpx.Response(status, json={"error": {"code": "insufficient_quota"}})
            return super().__call__(request)

    state = str(tmp_path / "state.json")
    fake = Depleted([post(1), post(2)])
    log = go(fake, RunConfig(question_workers=1, state_path=state))
    assert len(log["results"]) == 1 and log["results"][0]["deferred"]
    assert not fake.of("POST", "/questions/forecast/")
    assert not load_state(state)
    assert load_spend(state)[0][1] == log["usage"]["cost_usd"] > 0
    # No repeated research charges on the next timer tick.
    fresh = Fake([post(1), post(2)])
    assert go(fresh, RunConfig(state_path=state))["stopped"] == "provider credit cooldown"
    assert not fresh.prompts()
    recovered = run(
        RunConfig(state_path=state), metaculus_token="tok", openrouter_key="or", tavily_key="tv",
        client=fresh.client(), now=NOW.replace(hour=13),
    )
    assert len(recovered["results"]) == 2 and all(r["posted"] for r in recovered["results"])
    assert "credit_retry_at" not in json.loads(Path(state).read_text())


def test_partial_panel_with_billing_failure_cannot_post() -> None:
    class Partial(Fake):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            if "openrouter.ai" in str(request.url) and b"superforecaster" in request.content:
                with self.lock:
                    self.count = getattr(self, "count", 0) + 1
                    if self.count == 2:
                        return httpx.Response(402, json={})
            return super().__call__(request)

    fake = Partial([post(1)])
    result = go(fake, RunConfig(panel_size=3, critic=True))["results"][0]
    assert result["deferred"] and not result["posted"]
    assert not fake.of("POST", "/questions/forecast/")


def test_submission_deadline_is_separate_from_event_window() -> None:
    fake = Fake([post(1)])
    log = go(fake, RunConfig(panel_size=3, critic=True))
    assert log["strategy"] == "event_window_v1"
    prompts = [p for p in fake.prompts() if "superforecaster" in p or "lead forecaster" in p]
    assert len(prompts) == 4
    for prompt in prompts:
        assert "event window in the resolution criteria" in prompt
        assert "FORECAST SUBMISSION CLOSES" in prompt
        assert "official claim" in prompt
