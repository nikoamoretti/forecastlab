"""Deterministic initial-release adjudication for FRED-sourced fast indicators.

Weekly initial jobless claims (ICSA) and the daily 10-year Treasury yield
(DGS10) resolve on their *initial release*: the value for the target
observation in the earliest ALFRED vintage that contains it. Later revisions
(ICSA's advance figure is revised the following week) are never substituted.

ALFRED serves keyless vintage CSVs at
``https://alfred.stlouisfed.org/graph/alfredgraph.csv?id=<ID>&cosd=<start>&coed=<end>&vintage_date=<YYYY-MM-DD>``.
The response is the series "as of" that date, with the value column named
``<ID>_<YYYYMMDD>`` for the requested vintage date. ALFRED silently clamps a
future vintage date to its current date (the header then names a different
date), and it returns the whole history when the requested range is empty, so
both the header and the exact observation row are checked.

The earliest vintage is established as the first date ``V`` whose vintage
contains the observation while the vintage of ``V - 1 day`` does not. Both CSVs
are returned to the caller.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from zoneinfo import ZoneInfo

import httpx

from forecastlab.macro import MacroDataError, parse_fred_csv

MAX_BYTES = 2_000_000
PUBLIC_DATA_USER_AGENT = "ForecastLab/1.0 (+https://forecastlab-web.vercel.app; contact: https://github.com/nikoamoretti)"


@dataclass
class SafeResponse:
    url: str
    final_url: str
    status_code: int
    content: bytes
    content_type: str
    truncated: bool = False
    bytes_read: int = 0


class OfficialMacroOutcomeError(ValueError):
    """A stable, auditable reason that no outcome was recorded."""

POLICY_VERSION = "official_fred_initial_release_v1"
PARSER_VERSION = "alfred_initial_vintage_csv_v1"
SYSTEM_ATTRIBUTION = f"system:{POLICY_VERSION}"
ALFRED_GRAPH_CSV = "https://alfred.stlouisfed.org/graph/alfredgraph.csv"
NOT_READY = "fred_initial_release_not_yet_published"
UNAVAILABLE = "official_fred_vintage_unavailable"
# A target still absent this long after its observation date is not "late",
# it is missing; stop retrying and leave the question for owner cancellation.
MAX_SEARCH_DAYS = 21
RANGE_DAYS = 14
EASTERN = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class VintageCheck:
    vintage_date: date
    url: str
    response: SafeResponse
    value: str | None  # None: observation row absent from this vintage.


def alfred_vintage_url(series: str, observation: date, vintage: date) -> str:
    # A non-empty range ending on the target avoids ALFRED's full-history fallback.
    start = observation - timedelta(days=RANGE_DAYS)
    return (f"{ALFRED_GRAPH_CSV}?id={series}&cosd={start.isoformat()}&coed={observation.isoformat()}"
            f"&vintage_date={vintage.isoformat()}")


def fetch_vintage_csv(url: str) -> SafeResponse:
    """Keyless GET with no redirects and a byte ceiling. Tests replace this."""
    with httpx.Client(timeout=8, follow_redirects=False, headers={"User-Agent": PUBLIC_DATA_USER_AGENT}) as client:
        with client.stream("GET", url) as response:
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_bytes():
                total += len(chunk)
                if total > MAX_BYTES:
                    raise OfficialMacroOutcomeError("official_fred_vintage_too_large")
                chunks.append(chunk)
            return SafeResponse(url=url, final_url=str(response.url), status_code=response.status_code,
                                content=b"".join(chunks), content_type=response.headers.get("content-type", ""),
                                bytes_read=total)


def _check_vintage(series: str, observation: date, vintage: date) -> VintageCheck | None:
    """Return the vintage's view of the observation, or None if ALFRED clamped the date."""
    url = alfred_vintage_url(series, observation, vintage)
    try:
        response = fetch_vintage_csv(url)
    except OfficialMacroOutcomeError:
        raise
    except Exception:  # noqa: BLE001
        raise OfficialMacroOutcomeError(UNAVAILABLE) from None
    kind = response.content_type.lower().split(";", 1)[0].strip()
    if response.status_code != 200 or response.final_url != url or kind not in {"application/csv", "text/csv", "text/plain"}:
        raise OfficialMacroOutcomeError(UNAVAILABLE)
    try:
        text = response.content.decode("utf-8")
        header = text.lstrip("\ufeff").split("\n", 1)[0].split(",")
    except UnicodeDecodeError:
        raise OfficialMacroOutcomeError("fred_vintage_csv_malformed") from None
    expected = f"{series}_{vintage.strftime('%Y%m%d')}"
    if len(header) == 2 and header[1].strip() != expected and header[1].strip().startswith(series + "_"):
        # Requested vintage is after ALFRED's current date: not published yet.
        return None
    try:
        rows = parse_fred_csv(text, expected)
    except MacroDataError:
        raise OfficialMacroOutcomeError("fred_vintage_csv_malformed") from None
    values = [value for day, value in rows if day == observation.isoformat()]
    if len(values) > 1:
        raise OfficialMacroOutcomeError("fred_vintage_csv_malformed")
    return VintageCheck(vintage_date=vintage, url=url, response=response, value=values[0] if values else None)


def find_initial_release(series: str, observation: date, *, today: date) -> tuple[VintageCheck, VintageCheck]:
    """Return (first vintage containing the observation, the preceding vintage without it).

    Raises the retryable ``NOT_READY`` code when no vintage yet contains it.
    """
    latest = min(today, observation + timedelta(days=MAX_SEARCH_DAYS))
    if latest <= observation:
        raise OfficialMacroOutcomeError(NOT_READY)
    newest = _check_vintage(series, observation, latest)
    if newest is None and latest - timedelta(days=1) > observation:
        # ALFRED's current date can trail UTC by a few hours.
        latest -= timedelta(days=1)
        newest = _check_vintage(series, observation, latest)
    if newest is None or newest.value is None:
        if newest is not None and latest >= observation + timedelta(days=MAX_SEARCH_DAYS):
            raise OfficialMacroOutcomeError("fred_initial_release_not_found_within_search_window")
        raise OfficialMacroOutcomeError(NOT_READY)
    first = newest
    day = latest - timedelta(days=1)
    while day >= observation:
        check = _check_vintage(series, observation, day)
        if check is None:
            raise OfficialMacroOutcomeError("fred_vintage_date_inconsistent")
        if check.value is None:
            return first, check
        first = check
        day -= timedelta(days=1)
    # A vintage dated on or before the observation date cannot contain it.
    raise OfficialMacroOutcomeError("fred_vintage_predates_observation")
