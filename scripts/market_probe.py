#!/usr/bin/env python3
"""Read-only check that the market APIs answer from wherever this runs (rule: forecastlab.market_questions).

  python scripts/market_probe.py

One small request per API and per set of request headers. For each it prints the HTTP status, the response's content
type and, for a refusal, the first characters of the error text. A response that came back fine is never printed, so no
market price reaches a log. Use it when ``prepare`` or ``resolve`` cannot reach a market. On 2026-11-13 it showed why
Polymarket answered HTTP 406 to the selection request: pages of more than 50 events are served gzip-compressed only,
and the request did not accept gzip. It always exits 0: it reports, it does not judge.
"""

from __future__ import annotations

import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "forecasting"))

from forecastlab.macro import FRED_GRAPH_CSV, SERIES  # noqa: E402
from forecastlab.market_questions import (  # noqa: E402
    GAMMA,
    KALSHI,
    MANIFOLD,
    MAX_DAYS,
    MIN_DAYS,
    REQUEST_HEADERS,
    USER_AGENT,
    refusal_text,
)
from forecastlab.timeutil import utcnow  # noqa: E402

# The first entry is what the pipeline sends; the others show which part of a request a refusal depends on.
HEADER_SETS: dict[str, dict[str, str]] = {
    "pipeline": REQUEST_HEADERS,
    "no gzip": {"User-Agent": USER_AGENT, "Accept": "application/json"},
    "accept anything": {"User-Agent": USER_AGENT, "Accept": "*/*"},
    "no accept header": {"User-Agent": USER_AGENT},
    "python default agent": {"Accept": "application/json"},
}


def targets() -> dict[str, str]:
    now = utcnow()
    window = {"closed": "false", "active": "true", "limit": "1", "order": "volume", "ascending": "false",
              "end_date_min": (now + timedelta(days=MIN_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "end_date_max": (now + timedelta(days=MAX_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ"), "tag_slug": "economy"}
    return {
        "polymarket events (selection, one event)": f"{GAMMA}/events?{urllib.parse.urlencode(window)}",
        "polymarket events (selection, as prepare asks)": f"{GAMMA}/events?{urllib.parse.urlencode(window | {'limit': '100'})}",
        "polymarket markets (results)": f"{GAMMA}/markets?limit=1&closed=true",
        "manifold search": f"{MANIFOLD}/search-markets?limit=1",
        "kalshi markets": f"{KALSHI}/markets?limit=1",
    }


def probe(url: str, headers: dict[str, str]) -> str:
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            size = len(response.read())
            encoding = response.headers.get("Content-Encoding", "not compressed")
            return f"HTTP {response.status}, {response.headers.get('Content-Type', 'no content type')}, {encoding}, {size} bytes"
    except urllib.error.HTTPError as exc:
        server = exc.headers.get("Server", "?")
        return f"HTTP {exc.code} {exc.reason}, {exc.headers.get('Content-Type', 'no content type')}, server {server}: {refusal_text(exc, 200)}"
    except Exception as exc:  # noqa: BLE001 - the point is to see what fails
        return f"{type(exc).__name__}: {exc}"


def fred_targets() -> dict[str, str]:
    start = (utcnow() - timedelta(days=60)).date().isoformat()
    found = {f"fred {name}": f"{FRED_GRAPH_CSV}?id={SERIES[name]['fred']}&cosd={start}" for name in ("jobless_claims", "treasury_10y")}
    # 2026-12-21: ICSA was refused (403 from FRED's CDN) while DGS10 came back. Other ways to the same series:
    return found | {
        "fred ICSA without a start date": f"{FRED_GRAPH_CSV}?id=ICSA",
        "fred IC4WSA (four-week average)": f"{FRED_GRAPH_CSV}?id=IC4WSA&cosd={start}",
        "fred ICNSA (not seasonally adjusted)": f"{FRED_GRAPH_CSV}?id=ICNSA&cosd={start}",
        "fred ICSA text file": "https://fred.stlouisfed.org/data/ICSA.txt",
        "fred ICSA download": "https://fred.stlouisfed.org/series/ICSA/downloaddata/ICSA.csv",
        "dol weekly claims (ar539)": "https://oui.doleta.gov/unemploy/csv/ar539.csv",
    }


# FRED (2026-12-21: the FRED prepare failed twice with HTTPStatusError). The pipeline reads it with httpx, its default
# agent and no redirects, so ask the way it does and say where a redirect points; a CSV that came back is not printed.
FRED_HEADER_SETS: dict[str, dict[str, str]] = {
    "pipeline (httpx default)": {},
    "named agent": {"User-Agent": USER_AGENT},
    "browser-like agent": {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)", "Accept": "text/csv,*/*"},
}


def probe_fred(url: str, headers: dict[str, str]) -> str:
    import httpx

    try:
        with httpx.Client(timeout=20, follow_redirects=False, headers=headers) as client:
            response = client.get(url)
    except Exception as exc:  # noqa: BLE001 - the point is to see what fails
        return f"{type(exc).__name__}: {exc}"
    kind = response.headers.get("content-type", "no content type")
    if response.is_redirect:
        return f"HTTP {response.status_code}, redirect to {response.headers.get('location', '?')}"
    if response.is_success:
        return f"HTTP {response.status_code}, {kind}, {len(response.content)} bytes"
    server = response.headers.get("server", "?")
    return f"HTTP {response.status_code}, {kind}, server {server}: {response.text[:200]!r}"


def main() -> int:
    for name, url in targets().items():
        print(f"{name}: {url.split('?')[0]}")
        for label, headers in HEADER_SETS.items():
            print(f"    {label:22} {probe(url, headers)}")
    for name, url in fred_targets().items():
        print(f"{name}: {url}")
        for label, headers in FRED_HEADER_SETS.items():
            print(f"    {label:26} {probe_fred(url, headers)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
