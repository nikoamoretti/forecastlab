"""Offline tests for FRED-sourced fast-resolving indicators (ICSA, DGS10). All HTTP is stubbed."""
from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from forecastlab.macro import (
    SERIES,
    MacroDataError,
    MacroSnapshot,
    MacroSpec,
    digest,
    fetch_macro,
    normalize_observations,
    parse_fred_csv,
)
from forecastlab_api.official_fred_outcomes import SafeResponse

NOW = datetime(2026, 10, 2, 23, 0, tzinfo=UTC)


def claims_spec(period: str = "2026-10-03", threshold: float = 197000, **kw) -> MacroSpec:
    return MacroSpec(indicator="jobless_claims", observation_period=period, threshold=threshold,
                     release_at=kw.pop("release_at", datetime(2026, 10, 8, 12, 30, tzinfo=UTC)), **kw)


def dgs10_spec(period: str = "2026-10-05", threshold: float = 5.24, **kw) -> MacroSpec:
    return MacroSpec(indicator="treasury_10y", observation_period=period, threshold=threshold,
                     release_at=kw.pop("release_at", datetime(2026, 10, 6, 21, tzinfo=UTC)), **kw)


# --- MacroSpec and series metadata -------------------------------------------------------------


@pytest.mark.parametrize("kwargs, error", [
    ({"indicator": "unemployment", "observation_period": "2026-09-01"}, "monthly_observation_period_must_be_year_month"),
    ({"indicator": "jobless_claims", "observation_period": "2026-10"}, "observation_period_must_be_iso_date"),
    ({"indicator": "jobless_claims", "observation_period": "2026-10-02"}, "weekly_observation_period_must_be_week_ending_saturday"),
    ({"indicator": "jobless_claims", "observation_period": "2026-10-03", "release_at": "2026-10-03T12:30:00Z"}, "observation_period_must_precede_release"),
    ({"indicator": "treasury_10y", "observation_period": "2026-10-03"}, "daily_observation_period_must_be_weekday"),
    ({"indicator": "treasury_10y", "observation_period": "2026-02-30"}, "observation_period_invalid_date"),
    ({"indicator": "treasury_10y", "observation_period": "2026-10-05", "release_at": "2026-10-05T23:00:00Z"}, "observation_period_must_precede_release"),
    # Friday's yield cannot be released on Saturday; the next business day is Monday.
    ({"indicator": "treasury_10y", "observation_period": "2026-10-02", "release_at": "2026-10-03T21:00:00Z"}, "observation_period_must_precede_release"),
])
def test_period_validation_by_cadence(kwargs, error):
    body = {"threshold": 1, "release_at": "2026-10-08T12:30:00Z", **kwargs}
    with pytest.raises(ValueError, match=error):
        MacroSpec.model_validate(body)


def test_valid_periods_by_cadence():
    assert claims_spec().observation_period == "2026-10-03"
    assert dgs10_spec("2026-10-02", release_at=datetime(2026, 10, 5, 21, tzinfo=UTC)).observation_period == "2026-10-02"
    assert MacroSpec(indicator="cpi", observation_period="2026-09", threshold=3,
                     release_at=datetime(2026, 10, 15, 12, 30, tzinfo=UTC)).observation_period == "2026-09"


def test_level_transform_passes_values_through_with_source_specific_ids():
    args = dict(available_at=NOW, vintage="v", source_url="https://fred.stlouisfed.org/series/ICSA", revision_basis="test")
    claims = normalize_observations("jobless_claims", {"2026-09-19": 198000.0, "2026-09-26": 197000.0}, **args)
    assert [(row.period, row.value, row.series_id, row.units) for row in claims] == [
        ("2026-09-19", 198000.0, "ICSA", "claims"), ("2026-09-26", 197000.0, "ICSA", "claims")]
    yields = normalize_observations("treasury_10y", {"2026-10-01": 5.24}, **args)
    assert (yields[0].value, yields[0].series_id, yields[0].units, yields[0].seasonal_adjustment) == (
        5.24, "DGS10", "percent", "not_seasonally_adjusted")
    assert normalize_observations("unemployment", {"2026-08": 4.3}, **args)[0].series_id == "LNS14000000"


# --- Live FRED adapter (stubbed) ---------------------------------------------------------------

def _csv(series: str, rows: list[tuple[str, str]]) -> bytes:
    return ("observation_date," + series + "\n" + "".join(f"{day},{value}\n" for day, value in rows)).encode()


def _weekly(last: date, count: int, start_value: int = 200000) -> list[tuple[str, str]]:
    return [((last - timedelta(days=7 * (count - 1 - i))).isoformat(), str(start_value + i)) for i in range(count)]


def _weekdays(last: date, count: int) -> list[tuple[str, str]]:
    days: list[date] = []
    day = last
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    return [(day.isoformat(), f"{4 + i / 100:.2f}") for i, day in enumerate(reversed(days))]


def _client(content: bytes, seen: list | None = None, status: int = 200) -> httpx.Client:
    def handler(request):
        if seen is not None:
            seen.append(str(request.url))
        return httpx.Response(status, content=content, headers={"content-type": "application/csv"})
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_fred_csv_parsing_skips_missing_values_caps_history_and_excludes_target(monkeypatch):
    monkeypatch.setattr("forecastlab.macro.utcnow", lambda: NOW)
    rows = _weekly(date(2026, 9, 26), 200)
    rows[-3] = (rows[-3][0], ".")
    rows.append(("2026-10-03", "999999"))  # never supplied: on or after the target
    seen: list[str] = []
    with _client(_csv("ICSA", rows), seen) as http:
        snapshot = fetch_macro(claims_spec(), client=http)
    assert seen[0].startswith("https://fred.stlouisfed.org/graph/fredgraph.csv?id=ICSA&cosd=")
    assert len(snapshot.observations) == 104
    assert snapshot.observations[-1].period == "2026-09-26"
    assert rows[-4][0] not in {row.period for row in snapshot.observations}
    assert all(row.period < "2026-10-03" for row in snapshot.observations)
    assert snapshot.source_lineage == "agency:dol"
    assert snapshot.observations[-1].source_url == "https://fred.stlouisfed.org/series/ICSA"
    assert snapshot.raw_payload["csv"].startswith("observation_date,ICSA") and snapshot.raw_hash == digest(snapshot.raw_payload)

    daily = _weekdays(date(2026, 10, 1), 200)
    daily.insert(-5, ("2026-09-07", ""))  # FRED's newer blank holiday format
    with _client(_csv("DGS10", daily)) as http:
        yields = fetch_macro(dgs10_spec(), client=http)
    assert len(yields.observations) == 130 and yields.observations[-1].period == "2026-10-01"
    assert yields.source_lineage == "agency:frb"


@pytest.mark.parametrize("spec, rows, now", [
    (claims_spec(), _weekly(date(2026, 9, 26), 30), datetime(2026, 10, 11, tzinfo=UTC)),   # 15 days > 14
    (dgs10_spec("2026-10-12", release_at=datetime(2026, 10, 13, 21, tzinfo=UTC)), _weekdays(date(2026, 10, 1), 30),
     datetime(2026, 10, 9, tzinfo=UTC)),                                                      # 8 days > 7
])
def test_fred_staleness_limits(monkeypatch, spec, rows, now):
    monkeypatch.setattr("forecastlab.macro.utcnow", lambda: now)
    with _client(_csv(SERIES[spec.indicator]["fred"], rows)) as http, pytest.raises(MacroDataError, match="current_conditions_stale"):
        fetch_macro(spec, client=http)


def test_fred_staleness_boundary_is_inclusive(monkeypatch):
    monkeypatch.setattr("forecastlab.macro.utcnow", lambda: datetime(2026, 10, 10, tzinfo=UTC))
    with _client(_csv("ICSA", _weekly(date(2026, 9, 26), 30))) as http:
        assert fetch_macro(claims_spec(), client=http).observations[-1].period == "2026-09-26"


@pytest.mark.parametrize("content, error", [
    (b"observation_date,WRONG\n2026-09-26,1\n", "fred_csv_malformed"),
    (b"<html>blocked</html>", "fred_csv_malformed"),
    (b"observation_date,ICSA\n2026-09-26,abc\n", "fred_csv_malformed"),
    (b"observation_date,ICSA\n09/26/2026,1\n", "fred_csv_malformed"),
    (b"observation_date,ICSA\n2026-09-26,.\n", "macro_observations_missing"),
])
def test_malformed_or_empty_fred_csv_fails_closed(monkeypatch, content, error):
    monkeypatch.setattr("forecastlab.macro.utcnow", lambda: NOW)
    with _client(content) as http, pytest.raises(MacroDataError, match=error):
        fetch_macro(claims_spec(), client=http)


def test_fred_http_errors_and_backtests_fail_closed(monkeypatch):
    monkeypatch.setattr("forecastlab.macro.utcnow", lambda: NOW)
    pauses: list[float] = []
    monkeypatch.setattr("forecastlab.macro._sleep", pauses.append)
    seen: list[str] = []
    with _client(b"", seen, status=503) as http, pytest.raises(MacroDataError, match="macro_request_failed:HTTPStatusError:503"):
        fetch_macro(claims_spec(), client=http)
    assert len(seen) == 6 and pauses == [3.0, 8.0]  # the dated and the whole file, three times
    with _client(b"", status=404) as http, pytest.raises(MacroDataError, match="macro_request_failed:HTTPStatusError:404"):
        fetch_macro(claims_spec(), client=http)
    with pytest.raises(MacroDataError, match="historical_fred_series_not_supported"):
        fetch_macro(claims_spec(), as_of=datetime(2026, 10, 1, tzinfo=UTC), fred_api_key="test")


def test_refused_fred_request_falls_back_to_the_whole_file_cut_to_the_start(monkeypatch):
    # 2026-12-21: FRED's CDN answered 403 to the dated ICSA request while the whole file came back.
    monkeypatch.setattr("forecastlab.macro.utcnow", lambda: NOW)
    monkeypatch.setattr("forecastlab.macro._sleep", lambda _: None)
    old_rows = [("1999-01-02", "300000"), ("2001-01-06", "310000")]
    content = _csv("ICSA", old_rows + _weekly(date(2026, 9, 26), 200))
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        if "cosd=" in str(request.url):
            return httpx.Response(403, content=b"<HTML>Access Denied</HTML>", headers={"content-type": "text/html"})
        return httpx.Response(200, content=content, headers={"content-type": "application/csv"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        snapshot = fetch_macro(claims_spec(), client=http)
    assert seen == [seen[0], "https://fred.stlouisfed.org/graph/fredgraph.csv?id=ICSA"] and "cosd=" in seen[0]
    assert len(snapshot.observations) == 104 and snapshot.observations[-1].period == "2026-09-26"
    assert snapshot.raw_payload["source_url"] == seen[1]
    assert "1999-01-02" not in snapshot.raw_payload["csv"] and snapshot.raw_payload["csv"].startswith("observation_date,ICSA")


def test_parse_fred_csv_keeps_missing_values_raw():
    assert parse_fred_csv("observation_date,DGS10\n2026-09-04,4.78\n2026-09-07,\n2026-09-08,.\n", "DGS10") == [
        ("2026-09-04", "4.78"), ("2026-09-07", ""), ("2026-09-08", ".")]


# --- Contract templates ------------------------------------------------------------------------

def _bls_template_matrix() -> str:
    out = {}
    for indicator, release in [("unemployment", datetime(2026, 10, 2, 12, 30, tzinfo=UTC)),
                               ("payrolls", datetime(2026, 10, 2, 12, 30, tzinfo=UTC)),
                               ("cpi", datetime(2026, 10, 15, 12, 30, tzinfo=UTC))]:
        for comparison in ("gt", "ge", "lt", "le"):
            for policy in ("first_release", "as_of_resolution"):
                spec = MacroSpec(indicator=indicator, observation_period="2026-09", comparison=comparison,
                                 threshold=4.3 if indicator != "payrolls" else 22000, release_at=release, revision_policy=policy)
                out[f"{indicator}:{comparison}:{policy}"] = spec.template("q", "c").model_dump(mode="json", exclude={"created_at"})
    return json.dumps(out, sort_keys=True)


# --- Evidence packet ---------------------------------------------------------------------------

def _snapshot(indicator: str, rows: dict[str, float], *, retrieved: datetime = NOW) -> MacroSnapshot:
    meta = SERIES[indicator]
    observations = normalize_observations(indicator, rows, available_at=retrieved, vintage=retrieved.isoformat(),
        source_url=f"https://fred.stlouisfed.org/series/{meta['fred']}",
        revision_basis="latest_observed_revisions_not_first_release")
    payload = {"csv": "x"}
    return MacroSnapshot(indicator=indicator, retrieved_at=retrieved, observations=observations,
                         raw_hash=digest(payload), raw_payload=payload, source_lineage=meta["lineage"])


# --- ALFRED initial-release adjudication -------------------------------------------------------

class FakeAlfred:
    """ALFRED semantics observed live: as-of vintages, clamped future dates, dated value header."""

    def __init__(self, series: str, vintages: dict[date, dict[str, str]], today: date):
        self.series, self.vintages, self.today, self.seen = series, vintages, today, []
        self.content_type, self.body = "application/csv", None

    def __call__(self, url: str) -> SafeResponse:
        self.seen.append(url)
        query = {key: values[0] for key, values in parse_qs(urlsplit(url).query, keep_blank_values=True).items()}
        assert urlsplit(url)._replace(query="").geturl() == "https://alfred.stlouisfed.org/graph/alfredgraph.csv"
        assert query["id"] == self.series
        vintage = min(date.fromisoformat(query["vintage_date"]), self.today)
        values: dict[str, str] = {}
        for effective in sorted(day for day in self.vintages if day <= vintage):
            values.update(self.vintages[effective])
        rows = [(day, value) for day, value in sorted(values.items()) if query["cosd"] <= day <= query["coed"]]
        body = self.body or _csv(f"{self.series}_{vintage.strftime('%Y%m%d')}", rows)
        return SafeResponse(url=url, final_url=url, status_code=200, content=body, content_type=self.content_type,
                            bytes_read=len(body))


def _install(monkeypatch, fake: FakeAlfred, now: datetime, safe_get=None):
    from forecastlab_api import official_fred_outcomes, official_macro_outcomes

    clock = [now]
    monkeypatch.setattr(official_macro_outcomes, "utcnow", lambda: clock[0])
    monkeypatch.setattr(official_fred_outcomes, "utcnow", lambda: clock[0])
    monkeypatch.setattr(official_fred_outcomes, "fetch_vintage_csv", fake)
    monkeypatch.setattr(official_macro_outcomes, "safe_get", safe_get or (lambda *a, **k: pytest.fail("BLS fetch for a FRED entry")))
    return clock


def _fred_entry(session, *, entry_id: str, spec: MacroSpec, cohort_id: str = "cohort"):
    from forecastlab_api.models import ProspectiveEntry, Question

    question_id = "question-" + entry_id
    contract = spec.template(question_id, "contract-" + entry_id).model_copy(update={"status": "approved"})
    session.add(Question(id=question_id, original_text=contract.original_question, normalized_text=contract.normalized_question,
                         requested_mode="live", requested_profile_id="root_event_ensemble_v1"))
    session.flush()
    entry = ProspectiveEntry(id=entry_id, cohort_id=cohort_id, question_id=question_id, contract_json=contract.model_dump_json(),
        macro_json=spec.model_dump_json(), release_event=f"{spec.indicator}-{spec.observation_period}",
        cutoff=as_cutoff(spec))
    session.add(entry)
    return entry, contract


def as_cutoff(spec: MacroSpec) -> datetime:
    return spec.release_at - timedelta(days=2)


CLAIMS_VINTAGES = {
    date(2026, 10, 1): {"2026-09-26": "197000"},
    date(2026, 10, 8): {"2026-09-26": "198000", "2026-10-03": "205000"},   # advance figure
    date(2026, 10, 15): {"2026-10-03": "190000", "2026-10-10": "201000"},  # revision: never used
}


# --- Fast question generator -------------------------------------------------------------------

def _fast_snapshots(retrieved: datetime = NOW) -> dict[str, MacroSnapshot]:
    return {"jobless_claims": _snapshot("jobless_claims", {"2026-09-19": 198000.0, "2026-09-26": 197000.0}, retrieved=retrieved),
            "treasury_10y": _snapshot("treasury_10y", {"2026-09-30": 5.29, "2026-10-01": 5.24}, retrieved=retrieved)}


def test_fast_questions_skip_indicators_with_an_open_question():
    from forecastlab.fast_questions import propose_fast_questions

    now = datetime(2026, 10, 2, 23, 29, 41, tzinfo=UTC)
    only_claims = propose_fast_questions(now, _fast_snapshots(), open_indicators={"treasury_10y"})
    assert [q["macro"]["indicator"] for q in only_claims] == ["jobless_claims"]
    assert propose_fast_questions(now, _fast_snapshots(), open_indicators={"treasury_10y", "jobless_claims"}) == []


@pytest.mark.parametrize(("today", "target"), [
    (date(2026, 10, 5), date(2026, 10, 9)),    # Monday: this Friday
    (date(2026, 10, 6), date(2026, 10, 9)),    # Tuesday: exactly 3 days ahead
    (date(2026, 10, 7), date(2026, 10, 16)),   # Wednesday: next Friday
    (date(2026, 3, 30), date(2026, 4, 2)),     # Good Friday Apr 3: the Thursday before
    (date(2026, 11, 23), date(2026, 11, 27)),  # Thanksgiving week: Friday is open
])
def test_dgs10_target_is_the_week_ahead_close(today, target):
    from forecastlab.fast_questions import dgs10_target

    assert dgs10_target(today) == target


def test_fast_questions_use_eastern_standard_time_after_dst_ends():
    from forecastlab.fast_questions import claims_release_at, propose_fast_questions

    assert claims_release_at(date(2026, 10, 24)) == datetime(2026, 10, 29, 12, 30, tzinfo=UTC)  # EDT
    assert claims_release_at(date(2026, 10, 31)) == datetime(2026, 11, 5, 13, 30, tzinfo=UTC)   # EST
    assert claims_release_at(date(2027, 3, 13)) == datetime(2027, 3, 18, 12, 30, tzinfo=UTC)    # EDT again
    with pytest.raises(ValueError):
        claims_release_at(date(2026, 10, 30))
    now = datetime(2026, 10, 29, 14, tzinfo=UTC)  # Thursday after the 8:30 release
    snapshots = {"jobless_claims": _snapshot("jobless_claims", {"2026-10-24": 210000.0}, retrieved=now)}
    claims = propose_fast_questions(now, snapshots)
    assert [(q["macro"]["observation_period"], q["macro"]["release_at"], q["release_event"]) for q in claims] == [
        ("2026-10-31", "2026-11-05T13:30:00Z", "claims-2026-11-05")]
    assert all(q["macro"]["threshold"] == 210000.0 for q in claims)


def test_fast_questions_drop_questions_without_a_valid_cutoff():
    from forecastlab.fast_questions import _cutoff, propose_fast_questions

    # Thursday 12:10 UTC: the week ending Oct 3 is still unreleased (12:30) but
    # the safety margin leaves no cutoff, so the following week is proposed.
    now = datetime(2026, 10, 8, 12, 10, tzinfo=UTC)
    questions = propose_fast_questions(now, _fast_snapshots(now))
    assert [(q["macro"]["indicator"], q["macro"]["observation_period"]) for q in questions] == [
        ("jobless_claims", "2026-10-10"), ("treasury_10y", "2026-10-16")]
    open_ = datetime(2026, 10, 5, 13, 30, tzinfo=UTC)
    release = datetime(2026, 10, 6, 21, tzinfo=UTC)
    assert _cutoff(datetime(2026, 10, 5, 10, tzinfo=UTC), release, market_open=open_) == datetime(2026, 10, 5, 13, tzinfo=UTC)
    assert _cutoff(datetime(2026, 10, 5, 4, tzinfo=UTC), release, market_open=open_) == datetime(2026, 10, 5, 10, tzinfo=UTC)
    assert _cutoff(datetime(2026, 10, 5, 13, 5, tzinfo=UTC), release, market_open=open_) is None
    # Missing or post-target observations yield no question rather than a guessed threshold.
    assert propose_fast_questions(now, {}) == []


def test_dgs10_selection_skips_bond_market_holidays() -> None:
    from forecastlab.fast_questions import FAST_SELECTION_VERSION, bond_market_holidays

    holidays_2026 = bond_market_holidays(2026)
    assert date(2026, 10, 12) in holidays_2026  # Columbus Day
    assert date(2026, 4, 3) in holidays_2026  # Good Friday
    assert date(2026, 11, 26) in holidays_2026  # Thanksgiving
    assert date(2026, 7, 3) in holidays_2026  # Independence Day observed (July 4 is a Saturday)
    assert date(2026, 10, 13) not in holidays_2026
    assert FAST_SELECTION_VERSION == "fast_fred_question_selection_v3"
