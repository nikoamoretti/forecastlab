"""Offline tests for the deterministic statistical baseline (statistical_baseline_v1). No network."""
from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from forecastlab.macro import (
    MacroObservation,
    MacroSnapshot,
    MacroSpec,
    digest,
    fetch_macro,
    normalize_observations,
)
from forecastlab.statistical_baseline import (
    MIN_ERRORS,
    BaselineUnavailable,
    baseline_forecast,
    forecast_from_snapshot,
    fred_history_options,
    horizon,
    index_period,
    period_index,
    round_published,
)

RELEASE = datetime(2040, 2, 5, 13, 30, tzinfo=UTC)


def _month(start: str, offset: int) -> str:
    year, month = map(int, start.split("-"))
    index = year * 12 + month - 1 + offset
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def _observations(indicator: str, rows: list[tuple[str, float]]) -> list[MacroObservation]:
    return [MacroObservation(series_id="TEST", period=period, value=value, units="u", seasonal_adjustment="sa",
                             source_url="https://example.test/series", available_at=datetime(2039, 12, 1, tzinfo=UTC),
                             vintage="test", revision_basis="test") for period, value in rows]


def _levels(start_value: str, changes: list[str], *, first: str = "2030-01") -> list[tuple[str, float]]:
    """Monthly levels built with exact decimals, delivered as floats like the adapter's values."""
    level = Decimal(start_value)
    rows = [(first, float(level))]
    for offset, change in enumerate(changes, start=1):
        level += Decimal(change)
        rows.append((_month(first, offset), float(level)))
    return rows


# 119 one-month changes: 60 unchanged, 30 up 0.1, 29 down 0.1 (interleaved), ending at 4.2.
CHANGES = (["0", "0.1", "0", "-0.1"] * 30)[:119]
assert CHANGES.count("0") == 60 and CHANGES.count("0.1") == 30 and CHANGES.count("-0.1") == 29
UNRATE_ROWS = _levels(str(Decimal("4.2") - sum(Decimal(c) for c in CHANGES)), CHANGES)
assert UNRATE_ROWS[-1] == ("2039-12", 4.2)


def unrate_spec(threshold: float = 4.2, comparison: str = "gt", period: str = "2040-01") -> MacroSpec:
    year, month = map(int, _month(period, 1).split("-"))
    return MacroSpec(indicator="unemployment", observation_period=period, threshold=threshold,
                     comparison=comparison, release_at=datetime(year, month, 5, 13, 30, tzinfo=UTC))


# --- The rule ------------------------------------------------------------------------------------

def test_probability_is_monotone_non_increasing_in_the_threshold_for_gt():
    observations = _observations("unemployment", UNRATE_ROWS)
    thresholds = [3.5 + step / 20 for step in range(31)]  # 3.5 .. 5.0 in 0.05 steps
    gt = [baseline_forecast(unrate_spec(t), observations) for t in thresholds]
    probabilities = [item["probability"] for item in gt]
    assert all(a >= b for a, b in zip(probabilities, probabilities[1:], strict=False))
    assert probabilities[0] == 0.98 and probabilities[-1] == 0.02
    lt = [baseline_forecast(unrate_spec(t, "lt"), observations)["probability"] for t in thresholds]
    assert all(a <= b for a, b in zip(lt, lt[1:], strict=False))
    for threshold in thresholds:
        above = baseline_forecast(unrate_spec(threshold, "gt"), observations)
        at_most = baseline_forecast(unrate_spec(threshold, "le"), observations)
        # Complementary questions are coherent before the shared clipping bounds.
        assert above["raw_probability"] + at_most["raw_probability"] == pytest.approx(1.0)


def test_equality_with_the_threshold_uses_the_published_precision():
    # Starting from 4.2: "above 4.2%" excludes the 60 unchanged outcomes, "at least 4.2%" includes them.
    observations = _observations("unemployment", UNRATE_ROWS)
    above = baseline_forecast(unrate_spec(4.2, "gt"), observations)
    assert (above["k"], above["n"]) == (30, 119)
    assert above["probability"] == pytest.approx(30.5 / 120)
    at_least = baseline_forecast(unrate_spec(4.2, "ge"), observations)
    assert at_least["k"] == 90 and at_least["probability"] == pytest.approx(90.5 / 120)
    # Floating-point sums such as 4.2 + (4.2 - 4.1) are 4.300000000000001; the rounded sample is exactly 4.3.
    assert 4.2 + (4.2 - 4.1) != 4.3
    assert baseline_forecast(unrate_spec(4.3, "gt"), observations)["k"] == 0
    assert baseline_forecast(unrate_spec(4.3, "ge"), observations)["k"] == 30
    assert above["mode"] == 4.2 and above["distribution"] == [
        {"value": 4.1, "count": 29, "share": 29 / 119}, {"value": 4.2, "count": 60, "share": 60 / 119},
        {"value": 4.3, "count": 30, "share": 30 / 119}]
    assert above["quantiles"] == {"5": 4.1, "10": 4.1, "25": 4.2, "50": 4.2, "75": 4.3, "90": 4.3, "95": 4.3}
    assert above["interval_80"] == [4.1, 4.3]
    assert above["rationale"] == (
        "Over the last 120 months of official data (2030-01 to 2039-12), the U.S. unemployment rate series has 119 "
        "changes over 1 month. Adding each of those changes to the latest value, 4.2% for December 2039, puts the January "
        "2040 figure above 4.2% in 30 of 119 cases. The (k + 0.5) / (n + 1) rule gives a probability of 25% that "
        "the January 2040 figure is above 4.2%. The most likely published value is 4.2%, and the 80% range is 4.1% "
        "to 4.3%.")


@pytest.mark.parametrize(("value", "expected"), [
    (1.25, "1.3"), (0.25, "0.3"), (0.35, "0.4"), (2.95, "3.0"), (2.85, "2.9"), (-1.25, "-1.3"), (3.04, "3.0"),
])
def test_cpi_rounds_half_up_like_bls(value, expected):
    assert round_published("cpi", value) == Decimal(expected)
    # Python's float rounding is not BLS rounding for these ties.
    if value in (1.25, 0.25, 0.35):
        assert f"{round(value, 1)}" != expected


def test_publication_precision_for_each_series():
    assert round_published("unemployment", 4.249999999999) == Decimal("4.2")
    assert round_published("treasury_10y", 4.125) == Decimal("4.13")
    assert round_published("jobless_claims", 218000.5) == Decimal("218001")
    assert round_published("payrolls", 142500) == Decimal("143000")
    assert round_published("payrolls", Decimal("142333.3333")) == Decimal("142000")
    assert round_published("payrolls", -50500) == Decimal("-51000")
    assert str(round_published("cpi", -0.04)) == "0.0"  # no negative zero


def test_horizon_for_monthly_weekly_and_daily_series():
    assert horizon("monthly", "2026-08", "2026-09") == 1
    assert horizon("monthly", "2025-11", "2026-02") == 3
    assert horizon("monthly", "2025-09", "2025-11") == 2  # a missing October stays a gap
    assert horizon("weekly", "2026-09-26", "2026-10-03") == 1
    assert horizon("weekly", "2026-09-26", "2026-10-10") == 2
    assert horizon("daily", "2026-10-01", "2026-10-02") == 1
    assert horizon("daily", "2026-10-02", "2026-10-05") == 1  # Friday to Monday is one weekday
    assert horizon("daily", "2026-10-01", "2026-10-05") == 2
    assert horizon("daily", "2026-12-31", "2027-01-04") == 2
    for cadence, period in (("monthly", "2026-08"), ("weekly", "2026-10-03"), ("daily", "2026-10-05")):
        assert index_period(cadence, period_index(cadence, period)) == period
    with pytest.raises(BaselineUnavailable, match="weekly_period_not_saturday"):
        horizon("weekly", "2026-09-25", "2026-10-03")
    with pytest.raises(BaselineUnavailable, match="daily_period_not_weekday"):
        horizon("daily", "2026-10-03", "2026-10-05")
    with pytest.raises(BaselineUnavailable, match="target_not_after_history"):
        horizon("monthly", "2026-09", "2026-09")


def test_horizon_and_window_drive_the_errors():
    observations = _observations("unemployment", UNRATE_ROWS)
    two_ahead = baseline_forecast(unrate_spec(4.2, "gt", period="2040-02"), observations)
    assert two_ahead["horizon"] == {"h": 2, "unit": "month", "from_period": "2039-12", "to_period": "2040-02"}
    assert two_ahead["n"] == 118
    longer = _observations("unemployment", _levels("4.2", ["0"] * 139, first="2028-05"))
    windowed = baseline_forecast(unrate_spec(), longer)
    assert windowed["window"] == {"max_periods": 120, "unit": "month", "span_periods": 120, "start": "2030-01",
                                  "end": "2039-12", "observations": 120}
    with pytest.raises(BaselineUnavailable, match="observation_not_before_target"):
        baseline_forecast(unrate_spec(period="2039-12"), observations)
    with pytest.raises(BaselineUnavailable, match="history_insufficient"):
        baseline_forecast(unrate_spec(), observations[-MIN_ERRORS:])


def test_missing_months_are_skipped_not_imputed():
    rows = [row for row in UNRATE_ROWS if row[0] != "2035-10"]
    result = baseline_forecast(unrate_spec(), _observations("unemployment", rows))
    assert result["n"] == 117  # both pairs touching the missing month are dropped
    assert result["window"]["observations"] == 119 and result["window"]["span_periods"] == 120


def test_payroll_point_is_the_trailing_three_month_mean_of_changes():
    changes = [100000, 200000, 150000] * 40  # 120 monthly changes in jobs, ending 2039-12
    rows = [(_month("2030-01", offset), float(value)) for offset, value in enumerate(changes)]
    spec = MacroSpec(indicator="payrolls", observation_period="2040-01", threshold=150000, release_at=RELEASE)
    result = baseline_forecast(spec, _observations("payrolls", rows))
    assert result["point_rule"] == "trailing_3_month_mean_of_monthly_changes"
    assert result["point_forecast"] == 150000.0
    # Every trailing mean is 150,000, so the errors are -50,000, +50,000 or 0 (118 origins).
    assert result["n"] == 117
    assert {item["value"] for item in result["distribution"]} == {100000, 150000, 200000}
    assert result["k"] == 39 and result["mode"] == 150000
    assert "the average of three monthly payroll changes" in result["rationale"]
    assert "+150,000 jobs (2039-10, 2039-11, 2039-12)" in result["rationale"]

    uneven = rows[:-3] + [("2039-10", 30000.0), ("2039-11", 0.0), ("2039-12", -10000.0)]
    point = baseline_forecast(spec.model_copy(update={"threshold": 0}), _observations("payrolls", uneven))
    assert point["point_forecast"] == pytest.approx(20000 / 3)
    assert all(item["value"] % 1000 == 0 for item in point["distribution"])
    with pytest.raises(BaselineUnavailable, match="point_inputs_missing"):
        baseline_forecast(spec, _observations("payrolls", [row for row in rows if row[0] != "2039-11"]))


def test_weekly_and_daily_series_use_their_own_grids():
    saturday = date(2026, 9, 26)
    weekly = [((saturday - timedelta(weeks=i)).isoformat(), 200000.0 + 1000 * (i % 3)) for i in range(156)]
    claims = MacroSpec(indicator="jobless_claims", observation_period="2026-10-10", threshold=200000,
                       release_at=datetime(2026, 10, 15, 12, 30, tzinfo=UTC))
    result = baseline_forecast(claims, _observations("jobless_claims", weekly))
    assert result["horizon"]["h"] == 2 and result["horizon"]["unit"] == "week" and result["n"] == 154
    assert "for the week ending 2026-10-10" in result["rationale"]
    days, day = [], date(2026, 10, 1)
    while len(days) < 520:
        if day.weekday() < 5:
            days.append((day.isoformat(), 4.0 + (0.01 if len(days) % 2 else 0.0)))
        day -= timedelta(days=1)
    days = [row for row in days if row[0] != "2026-09-07"]  # a market holiday has no value
    yields = MacroSpec(indicator="treasury_10y", observation_period="2026-10-05", threshold=4.0,
                       release_at=datetime(2026, 10, 6, 21, tzinfo=UTC))
    daily = baseline_forecast(yields, _observations("treasury_10y", days))
    assert daily["horizon"] == {"h": 2, "unit": "weekday", "from_period": "2026-10-01", "to_period": "2026-10-05"}
    assert daily["window"]["observations"] == 519
    assert all(round(item["value"], 2) == item["value"] for item in daily["distribution"])


# --- Data path -------------------------------------------------------------------------------------

def _weekly_csv(end: date, count: int) -> bytes:
    rows = [f"{(end - timedelta(weeks=i)).isoformat()},{200000 + i}" for i in reversed(range(count))]
    return ("observation_date,ICSA\n" + "\n".join(rows) + "\n").encode()


def test_fred_history_options_only_widen_the_baseline_fetch(monkeypatch):
    monkeypatch.setattr("forecastlab.macro.utcnow", lambda: datetime(2026, 10, 2, 23, tzinfo=UTC))
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, content=_weekly_csv(date(2026, 9, 26), 300),
                              headers={"content-type": "application/csv"})
    spec = MacroSpec(indicator="jobless_claims", observation_period="2026-10-03", threshold=200000,
                     release_at=datetime(2026, 10, 8, 12, 30, tzinfo=UTC))
    options = fred_history_options("jobless_claims")
    assert options == {"fred_history_limit": 156, "fred_lookback_days": 7 * 156 + 21}
    assert fred_history_options("treasury_10y") == {"fred_history_limit": 520, "fred_lookback_days": 749}
    assert fred_history_options("unemployment") == {}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        default = fetch_macro(spec, client=client)
        widened = fetch_macro(spec, client=client, **options)
    assert len(default.observations) == 104 and len(widened.observations) == 156
    assert f"cosd={(date(2026, 10, 2) - timedelta(days=770)).isoformat()}" in seen[0]
    assert f"cosd={(date(2026, 10, 2) - timedelta(days=7 * 156 + 21)).isoformat()}" in seen[1]
    result = forecast_from_snapshot(spec, widened)
    assert result["window"]["observations"] == 156 and result["snapshot"]["raw_hash"] == widened.raw_hash
    assert result["snapshot"]["request_url"] == seen[1]


# --- Execution through execute_run -------------------------------------------------------------------

LIVE_SETTINGS = {"model_provider": "openai", "model_name": "gpt-5-mini", "model_api_key": "test-not-real",
                 "search_provider": "tavily", "search_api_key": "test-not-real", "max_cost_usd": 5}


class _ForbiddenProvider:
    name = "forbidden"
    model = "forbidden"

    def __getattr__(self, item):
        raise AssertionError(f"statistical baseline must not call a provider ({item})")


def _no_providers_or_network(monkeypatch):
    from forecastlab_api import pipeline
    monkeypatch.setattr(pipeline, "build_model_provider", lambda **_: _ForbiddenProvider())
    monkeypatch.setattr(pipeline, "build_search_provider", lambda *_a, **_k: _ForbiddenProvider())

    def offline(*_args, **_kwargs):
        raise AssertionError("network access is not allowed in this test")
    # Real sockets only: the in-process TestClient uses its own transport.
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)


def _scripted_snapshot(rows=UNRATE_ROWS, *, indicator="unemployment") -> MacroSnapshot:
    retrieved = datetime.now(UTC) - timedelta(minutes=5)
    payload = {"scripted": True, "rows": rows}
    observations = normalize_observations(indicator, dict(rows), available_at=retrieved, vintage=retrieved.isoformat(),
        source_url="https://data.bls.gov/timeseries/LNS14000000",
        revision_basis="latest_observed_revisions_not_first_release")
    return MacroSnapshot(indicator=indicator, retrieved_at=retrieved, observations=observations,
                         raw_payload=payload, raw_hash=digest(payload))


def _live_resolve(monkeypatch):
    from forecastlab.execution import resolve_execution_context

    from forecastlab_api import prospective

    def resolve(question, *, profile_id, mode):
        return resolve_execution_context(requested_mode="live", profile_id=profile_id, settings=LIVE_SETTINGS)
    monkeypatch.setattr(prospective, "resolve_for_question", resolve)


def _freeze_cohort(client, macro: MacroSpec, *, budget_usd: float = 1) -> dict:
    cutoff = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    cohort = client.post("/api/prospective/cohorts", json={"name": "Baseline", "budget_usd": budget_usd,
        "questions": [{"macro": macro.model_dump(mode="json"), "cutoff": cutoff, "release_event": "release"}]})
    assert cohort.status_code == 201, cohort.text
    frozen = client.post(f"/api/prospective/cohorts/{cohort.json()['id']}/freeze", json={"reviewed_by": "Test reviewer"})
    assert frozen.status_code == 200, frozen.text
    return frozen.json()


def _personal_run(client, *, mode: str, macro: MacroSpec | None, question: str = "", as_of=None):
    """Prepare a personal draft (root method), then create a baseline run with the same contract and macro."""
    import uuid

    from forecastlab.execution import resolve_execution_context
    from forecastlab.schemas import ForecastContract
    from forecastlab_api.models import Question
    from forecastlab_api.personal_forecasts import envelope
    from forecastlab_api.pipeline import create_run_record

    from forecastlab_api.db import SessionLocal
    body = {"mode": "demo", "request_key": f"baseline-{uuid.uuid4()}", "question": question}
    if macro is not None:
        body["macro"] = macro.model_dump(mode="json")
    draft = client.post("/api/forecast-drafts", json=body).json()
    reviewed = client.post(f"/api/forecast-drafts/{draft['run_id']}/launch", json={"review": {}}).json()
    contract = ForecastContract.model_validate(reviewed["result"]["contract"])
    with SessionLocal() as session:
        item = session.get(Question, draft["question_id"])
        context = resolve_execution_context(requested_mode=mode, profile_id="statistical_baseline_v1",
                                            settings=LIVE_SETTINGS, as_of=as_of)
        run = create_run_record(session, question=item, context=context, as_of=as_of, enqueue=False)
        envelope(session, run, request_key=f"baseline-run-{run.id}", request_hash="baseline", contract=contract,
                 macro=macro)
        session.commit()
        return run.id


def _execute(run_id: str):
    from forecastlab_api.models import ForecastRun, ForecastVersion, PersonalForecast
    from forecastlab_api.pipeline import execute_run
    from sqlalchemy import select

    from forecastlab_api.db import SessionLocal
    with SessionLocal() as session:
        execute_run(session, session.get(ForecastRun, run_id))
    with SessionLocal() as session:
        version = session.scalar(select(ForecastVersion).where(ForecastVersion.run_id == run_id))
        personal = session.get(PersonalForecast, run_id)
        return version, personal.outcome_status, json.loads(personal.result_json)


def _forbid_fetch(monkeypatch):
    from forecastlab_api import baseline_executor

    def forbidden(*_args, **_kwargs):
        raise AssertionError("no official-data request expected")
    monkeypatch.setattr(baseline_executor, "fetch_macro", forbidden)


# --- Prospective cohorts -----------------------------------------------------------------------------


# --- Backtest script (offline, against a small ALFRED simulator) -------------------------------------

def _fake_alfred(backtest, *, last_target: str, requests: list[int]):
    from urllib.parse import parse_qs, urlsplit

    def level(period: str) -> str:
        return f"{4 + ((backtest.month_index(period) * 7) % 5 - 2) / 10:.1f}"

    def release(period: str) -> date:  # each month is first printed on the 5th of the next month
        return backtest.month_start(backtest.shift_month(period, 1)) + timedelta(days=4)

    first, last = backtest.month_index(backtest.START_MONTH), backtest.month_index(last_target)
    vintages = [release(backtest.month_period(index)) for index in range(first, last + 1)]

    def download(self, url):
        if "downloaddata" in url:
            options = "".join(f'<option value="{v}">{v}</option>' for v in vintages)
            return f'<select id="form_selected_vintage_dates" multiple="multiple">{options}</select>'.encode(), "text/html"
        query = parse_qs(urlsplit(url).query)
        ids, starts, ends, days = (query[key][0].split(",") for key in ("id", "cosd", "coed", "vintage_date"))
        requests.append(len(ids))
        months = sorted({backtest.month_period(index) for start, end in zip(starts, ends, strict=True)
                         for index in range(backtest.month_index(start), backtest.month_index(end) + 1)})
        header = "observation_date," + ",".join(f"{ids[0]}_{day.replace('-', '')}" for day in days)
        rows = [f"{month}-01," + ",".join(level(month) if start[:7] <= month <= end[:7] and release(month) <=
                                          date.fromisoformat(day) else "" for start, end, day in zip(starts, ends, days, strict=True))
                for month in months]
        return ("\n".join([header, *rows]) + "\n").encode(), "application/csv"
    return download, level, release


