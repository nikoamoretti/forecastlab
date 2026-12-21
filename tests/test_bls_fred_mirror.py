"""Offline tests: keyless BLS quota fallback to the FRED mirror, and the live monthly cache. HTTP is stubbed."""
from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

import forecastlab.macro as macro
from forecastlab.macro import (
    FRED_MIRROR_REVISION_BASIS,
    SERIES,
    LiveMonthlyCache,
    MacroDataError,
    MacroSpec,
    fetch_macro,
)

NOW = datetime(2026, 10, 3, 10, 0, tzinfo=UTC)  # 06:00 New York, before the 08:30 release time
QUOTA = {"status": "REQUEST_NOT_PROCESSED", "responseTime": 12, "Results": {},
         "message": ["Request could not be serviced, as the daily threshold for total number of requests "
                     "allocated to the user has been reached."]}
SPECS = {
    "unemployment": MacroSpec(indicator="unemployment", observation_period="2026-10", threshold=4.3,
                              release_at=datetime(2026, 11, 6, 13, 30, tzinfo=UTC)),
    "payrolls": MacroSpec(indicator="payrolls", observation_period="2026-10", threshold=50000,
                          release_at=datetime(2026, 11, 6, 13, 30, tzinfo=UTC)),
    "cpi": MacroSpec(indicator="cpi", observation_period="2026-09", threshold=3.0,
                     release_at=datetime(2026, 10, 14, 12, 30, tzinfo=UTC)),
}


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch):
    clock = {"now": NOW}
    monkeypatch.setattr(macro, "utcnow", lambda: clock["now"])
    return clock


def _levels(indicator: str, *, start: tuple[int, int] = (2017, 1), end: tuple[int, int] = (2026, 9)) -> dict[str, str]:
    output = {}
    index = 0
    year, month = start
    while (year, month) <= end:
        if indicator == "unemployment":
            value = f"{4.0 + (index % 7) / 10:.1f}"
        elif indicator == "payrolls":
            value = str(150000 + 120 * index)
        else:
            value = f"{240 * 1.0025 ** index:.3f}"
        output[f"{year}-{month:02d}"] = value
        index += 1
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return output


def _bls(indicator: str, levels: dict[str, str]) -> dict:
    return {"status": "REQUEST_SUCCEEDED", "Results": {"series": [{"seriesID": SERIES[indicator]["bls"], "data": [
        {"year": period[:4], "period": "M" + period[5:], "value": value, "footnotes": [{}]}
        for period, value in sorted(levels.items(), reverse=True)]}]}}


def _csv(indicator: str, levels: dict[str, str]) -> bytes:
    fred_id = SERIES[indicator]["fred"]
    return ("observation_date," + fred_id + "\n" +
            "".join(f"{period}-01,{value}\n" for period, value in sorted(levels.items()))).encode()


def _client(calls: list[str], *, bls, fred=None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.host == "api.bls.gov":
            return bls(request) if callable(bls) else bls
        if request.url.host == "fred.stlouisfed.org" and fred is not None:
            return fred(request) if callable(fred) else fred
        raise AssertionError(f"unexpected request {request.url}")
    return httpx.Client(transport=httpx.MockTransport(handler))


def _fred_ok(levels_by_indicator: dict[str, dict[str, str]]):
    by_id = {SERIES[name]["fred"]: name for name in levels_by_indicator}

    def respond(request: httpx.Request) -> httpx.Response:
        indicator = by_id[request.url.params["id"]]
        return httpx.Response(200, content=_csv(indicator, levels_by_indicator[indicator]),
                              headers={"content-type": "text/csv"})
    return respond


def _identity(snapshot) -> list[tuple]:
    return [(row.period, row.value, row.series_id, row.units, row.seasonal_adjustment) for row in snapshot.observations]


def test_http_429_from_bls_also_falls_back():
    calls: list[str] = []
    levels = _levels("unemployment")
    with _client(calls, bls=httpx.Response(429), fred=_fred_ok({"unemployment": levels})) as http:
        snapshot = fetch_macro(SPECS["unemployment"], client=http)
    assert snapshot.raw_payload["bls_fallback_reason"] == "bls_http_429"
    assert snapshot.raw_payload["bls_response"] is None
    assert snapshot.observations[-1].revision_basis == FRED_MIRROR_REVISION_BASIS


def test_other_bls_failures_do_not_fall_back():
    calls: list[str] = []
    with _client(calls, bls=httpx.Response(500)) as http, pytest.raises(MacroDataError, match="^macro_request_failed:HTTPStatusError$"):
        fetch_macro(SPECS["unemployment"], client=http)
    assert len(calls) == 1


@pytest.mark.parametrize(("fred", "reason"), [
    (httpx.Response(503), "HTTPStatusError"),
    (httpx.Response(200, content=b"observation_date,WRONG\n2026-09-01,4.3\n"), "fred_csv_malformed"),
    (httpx.Response(200, content=b"observation_date,UNRATE\n2026-09-15,4.3\n"), "fred_csv_malformed"),
])
def test_mirror_failure_keeps_the_provider_failure_prefix(fred, reason):
    calls: list[str] = []
    with _client(calls, bls=httpx.Response(200, json=QUOTA), fred=fred) as http, pytest.raises(MacroDataError) as error:
        fetch_macro(SPECS["unemployment"], client=http)
    # Executors map this prefix to a provider failure, not to missing evidence.
    assert str(error.value) == f"bls_request_not_succeeded:fred_mirror_failed:{reason}"


def test_mirror_blank_month_is_skipped_and_never_bridged():
    levels = _levels("payrolls")
    levels["2025-10"] = "."  # FRED publishes the October 2025 shutdown gap as a blank.
    calls: list[str] = []
    with _client(calls, bls=httpx.Response(200, json=QUOTA), fred=_fred_ok({"payrolls": levels})) as http:
        snapshot = fetch_macro(SPECS["payrolls"], client=http)
    periods = {row.period for row in snapshot.observations}
    assert "2025-10" not in periods and "2025-11" not in periods and "2025-12" in periods


def test_mirror_keeps_target_and_staleness_checks():
    calls: list[str] = []
    stale = _levels("unemployment", end=(2026, 6))
    with _client(calls, bls=httpx.Response(200, json=QUOTA), fred=_fred_ok({"unemployment": stale})) as http, \
            pytest.raises(MacroDataError, match="macro_current_conditions_stale"):
        fetch_macro(SPECS["unemployment"], client=http)
    early = MacroSpec(indicator="unemployment", observation_period="2026-08", threshold=4.3,
                      release_at=datetime(2026, 9, 4, 12, 30, tzinfo=UTC))
    with _client(calls, bls=httpx.Response(200, json=QUOTA), fred=_fred_ok({"unemployment": _levels("unemployment")})) as http:
        snapshot = fetch_macro(early, client=http)
    assert snapshot.observations[-1].period == "2026-07"


# --- Live monthly cache ------------------------------------------------------------------------


def test_cache_stores_mirror_responses_but_never_failures(frozen_clock):
    cache = LiveMonthlyCache()
    calls: list[str] = []
    state = {"fred": httpx.Response(503)}
    levels = _levels("unemployment")
    with _client(calls, bls=httpx.Response(200, json=QUOTA), fred=lambda request: state["fred"]) as http:
        with pytest.raises(MacroDataError, match="fred_mirror_failed"):
            fetch_macro(SPECS["unemployment"], client=http, cache=cache)
        state["fred"] = httpx.Response(200, content=_csv("unemployment", levels))
        first = fetch_macro(SPECS["unemployment"], client=http, cache=cache)
        again = fetch_macro(SPECS["unemployment"], client=http, cache=cache)
    assert len(calls) == 4  # failed pair, successful pair, then a cache hit
    assert again.raw_hash == first.raw_hash and again.observations[-1].revision_basis == FRED_MIRROR_REVISION_BASIS


@pytest.mark.parametrize(("retrieved", "now", "reusable"), [
    (datetime(2026, 10, 3, 13, 0, tzinfo=UTC), datetime(2026, 10, 3, 13, 59, tzinfo=UTC), True),
    # 08:00 then 08:31 New York (EDT): a BLS release time lies in between.
    (datetime(2026, 10, 3, 12, 0, tzinfo=UTC), datetime(2026, 10, 3, 12, 31, tzinfo=UTC), False),
    # Standard time: 08:30 New York is 13:30 UTC.
    (datetime(2026, 12, 4, 13, 0, tzinfo=UTC), datetime(2026, 12, 4, 13, 31, tzinfo=UTC), False),
    (datetime(2026, 12, 4, 12, 31, tzinfo=UTC), datetime(2026, 12, 4, 13, 29, tzinfo=UTC), True),
    # Older than one hour.
    (datetime(2026, 10, 3, 14, 0, tzinfo=UTC), datetime(2026, 10, 3, 15, 1, tzinfo=UTC), False),
    # 23:50 and 00:10 New York are different days.
    (datetime(2026, 10, 3, 3, 50, tzinfo=UTC), datetime(2026, 10, 3, 4, 10, tzinfo=UTC), False),
    # A retrieval in the future of "now" is never reused.
    (datetime(2026, 10, 3, 14, 0, tzinfo=UTC), datetime(2026, 10, 3, 13, 59, tzinfo=UTC), False),
])
def test_cache_reuse_window(retrieved, now, reusable):
    assert LiveMonthlyCache.reusable(retrieved, now) is reusable


def test_cache_refetches_after_the_release_time(frozen_clock):
    cache = LiveMonthlyCache()
    calls: list[str] = []
    frozen_clock["now"] = datetime(2026, 10, 3, 12, 0, tzinfo=UTC)  # 08:00 New York
    with _client(calls, bls=httpx.Response(200, json=_bls("unemployment", _levels("unemployment")))) as http:
        fetch_macro(SPECS["unemployment"], client=http, cache=cache)
        frozen_clock["now"] = datetime(2026, 10, 3, 12, 31, tzinfo=UTC)
        later = fetch_macro(SPECS["unemployment"], client=http, cache=cache)
    assert len(calls) == 2 and later.retrieved_at == frozen_clock["now"]


def test_historical_requests_never_use_the_cache():
    cache = LiveMonthlyCache()
    cache.put(("unemployment", NOW.year - 9), macro.MonthlyFetch(values={"2026-09": 99.0}, notes={}, payload={},
              source_url="x", revision_basis="x", retrieved_at=NOW))
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={"observations": [{"date": "2026-08-01", "value": "4.2"}]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        snapshot = fetch_macro(SPECS["unemployment"], as_of=datetime(2026, 9, 30, tzinfo=UTC), fred_api_key="test",
                               client=http, cache=cache)
    assert len(seen) == 1 and snapshot.observations[-1].value == 4.2


