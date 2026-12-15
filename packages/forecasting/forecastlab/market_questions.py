"""Questions borrowed from Polymarket, Manifold and Kalshi, resolved by the market they come from.

Selection is a fixed rule (``SELECTION_VERSION``): yes/no markets on economics, finance,
politics, geopolitics, world affairs, technology, science and health (no crypto, since v11); closing in 2 to 10 days
(Tech: 2 to 30, since v10; World, Politics and Science too, since v11); at
least ``MIN_VOLUME`` ($2,500, since v7; $1,000 for Tech, since v8) traded; a price between 5% and 95% (near-certain questions say nothing
about skill); one market per Polymarket event, so siblings such as "who will be prime
minister" do not crowd the sample; topics taken in turn, at most ``TOPIC_LIMIT`` per topic
(Tech: 12, since v10) and ``DAILY_LIMIT`` in all a day.

v2 (2026-10-07) also skips "who will be the next prime minister/president" markets. Their
trading closes on election day, but they settle only when someone takes office, often
months later, so they would sit unresolved long past their listed date.

v3 (2026-10-25, owner's call) takes more questions that settle sooner, so results build up
faster: up to 18 a day (was 8), up to 4 per topic (was 2), closing within 10 days (was 21).

v4 (2026-10-27) also skips markets whose rules allow settling much later than trading
closes: if the rules name a deadline more than ``LATE_SETTLING`` after the listed end
date ("the result isn't known by December 31, 2027"), the market can sit unsettled for
months, like the Bulgarian presidential election market that closed on election day but
waits for any runoff.

v5 (2026-11-04) caps clusters. The US midterms put about 34 questions (one per race, each its
own Polymarket event) into one resolution window, and one national swing decided them all, so
a single surprise wrecked the record. A question is now skipped when ``CLUSTER_LIMIT`` (5)
questions in the same topic are still pending with a resolution date within ``CLUSTER_DAYS``
(1) day of its own, counting those chosen earlier in the same run. On top of that, at most
``ASSET_LIMIT`` (2) pending questions may be about the same asset (Bitcoin, Ethereum, gold,
the S&P 500 ..., named in the title, see ``asset_of``) with resolution dates within a day of
each other: several price thresholds on one asset are one bet. Both caps look at the pending
questions committed under ``artifacts/prospective_markets_*``.

v6 (2026-11-09) takes no market from an event that already has a pending question (same ``market_url``) from an earlier
day: sibling markets of one event, selected on different days, counted its single outcome many times.

v7 (2026-11-09) lowers the traded-volume floor from $10,000 to $2,500. The 2026-11-09 pool run showed the fetch was
already limited to the closing window (1,902 of 1,904 fetched markets end inside it), so the floor was the only rule
thinning the pool. Of the markets passing every other rule, 17 traded $10,000 or more (8 events), 13 traded $5,000 to
$10,000 (11 events), 42 traded $2,500 to $5,000 (28 events) and 945 traded under $1,000. A $5,000 floor left 13
candidates, short of the 15 a day needed; $2,500 left 31. Thinner markets are a weaker benchmark: a price on a market
with few traders moves on one order and says less about what a well-informed crowd thinks, so beating it is a lower
bar. Each recorded question therefore keeps the floor it was chosen under (``volume_floor``), so scores can be read
with that in mind.

v8 (2026-11-10) lowers the floor for Tech alone to $1,000 (``TOPIC_MIN_VOLUME``); every other topic stays at
$2,500. On 2026-11-10 Polymarket had 17 tech events closing in the window: one had a market passing every rule at
$2,500, five at $1,000 and seven at $500 (the weekly App Store rank events and OpenRouter usage). Tech is the one topic
with edges under test, and its results arrive at about 6 a week, too few to test them. Thin markets are a weaker
benchmark, which is why each recorded question keeps the floor it was chosen under (``volume_floor``) and scores are
split by volume. The floor is the one of the topic the event is taken under.

v9 (2026-11-18) takes no market on how many posts someone makes in a window ("Will Elon Musk post 320-339 tweets from
November 13 to November 20?", ``is_post_count``). Since 2026-11-09 a count question is forecast only when the research
reads the running count, and for these it almost never does: of the 24 chosen from 2026-11-10 to 2026-11-18, 23 lost
their research and were never forecast, and that research still cost $2.74 of the $14.53 spent on market questions in
those seven runs (list prices). All 24 were filed under Politics and took 24 of its 27 places (the topic cap is 4 a
day). The rule adds no forecasts by itself: the 2026-11-18 pool run with it dropped 29 such markets and chose three
questions, as many as were forecast that day without it, because Politics had no other new candidate. What it does is
stop paying for research that does not succeed and keep Politics' places free for the days the pool has other events.

v10 (2026-12-07, owner's call) takes every Tech question. Tech is the one topic where Claude's own forecast beats the
market's price: on the 38 decided Tech questions from real-money markets (Polymarket and Kalshi) Claude's Brier score is
0.117 against the market's 0.165 and it called the right side 35 times against the market's 30 (a bootstrap by result day
puts 91% of resamples below zero: promising, not yet proven). On Crypto, Economy, Politics and World the market is ahead,
by 0.037 to 0.059. But the 2 to 10 day window let in only 1 or 2 Tech questions a day. A read-only supply run on
2026-12-06 with a 2 to 30 day window found 53 new Polymarket Tech candidates (one per event) and 31 Kalshi Tech
candidates, against 1 and 2 in the 2 to 10 day window; most close on December 31. So Tech now has its own limits: a
closing window of 2 to 30 days (``TOPIC_MAX_DAYS``, ``max_days``), up to 12 questions a day (``TOPIC_LIMITS``,
``topic_limit``) and a cluster cap of 100 (``TOPIC_CLUSTER_LIMITS``, ``cluster_limit``); ``DAILY_LIMIT`` rises from 18 to
28 (12 Tech plus up to 4 for each of the other four topics). The events fetch follows full pages (``offset``, at most
``MAX_EVENT_PAGES`` per tag) so a tag with more than 100 events in the window is read in full. Every other topic is
unchanged: 2 to 10 days, 4 a day, clusters of 5. Most of these Tech questions settle on one day, December 31, so their
results arrive together and a bootstrap by result day will stay wide; the aim is about 130 Tech results by early
January instead of 38.

v11 (2026-12-14, owner's call) drops what the owner has no interest in and makes room for bigger questions. Crypto is no
longer a topic, and a market on crypto or on which words someone will say is never selected under any topic, nor is
celebrity gossip or a market about prediction markets (``question_interest.unwanted``, read from the title and the
event's tags). From 2026-11-16 to 2026-12-14 crypto took 52 of 238 places and World only 6. World was starved by the
10 day window: on 2026-12-14 the most traded world events (a US strike on Cuba, Maduro still in power, the
Israel-Iran ceasefire) all closed on December 31. So World, Politics and the new Science topic (science, health,
climate) now take markets closing in 2 to 30 days; World may take 8 a day and Politics 6, with clusters of 15 and 10
because independent events share that year-end date. Tags are read geopolitics and world before politics, so a question on
another country is filed under World. ``DAILY_LIMIT`` stays at 28, so research costs do not rise: Tech, taken in turn
with the rest, gets fewer places on days the other topics have enough.

v12 (2026-12-15, owner's call: "cut down the best AI model tech questions") treats every AI leaderboard question as one
bet: which lab or model ranks first, second or third, a score on an arena or benchmark leaderboard (Chatbot Arena,
Humanity's Last Exam, LiveBench, intelligence indexes), or which AI is most used this week (``is_ai_leaderboard``).
At most ``LEADERBOARD_LIMIT`` (3) may be pending at once, whatever their dates. They had taken 27 of the 86 Tech
places from 2026-12-02 to 2026-12-14, and they rise and fall together on the next model release. Release, launch,
company and science questions under Tech are unchanged.

Manifold (``MANIFOLD_SELECTION_VERSION``, added 2026-10-07; v2 on 2026-10-25 raised the limit
from 4 to 10 under the v3 window and topic cap; v3 on 2026-11-04 adds the v5 cluster and asset caps; v4 on 2026-11-18 adds the v9 post-count rule) adds up to ``MANIFOLD_DAILY_LIMIT``
more questions a day from Manifold's economics, politics, technology and world topics, under
the same window, price band and topic cap. Manifold trades play money, so it needs at least
``MANIFOLD_MIN_BETTORS`` traders and ``MANIFOLD_MIN_VOLUME`` mana traded, and skips personal
markets ("Will I ...") whose creator decides the answer about themselves. Its price is a
separate benchmark (``MANIFOLD_METHOD``). A Manifold question resolves when the market
resolves YES or NO; MKT or CANCEL counts as cancelled.

v5 on 2026-12-05 sets ``MANIFOLD_DAILY_LIMIT`` to 0: no new Manifold questions. Manifold was the source where Claude
did worst against the price: on the 57 decided Manifold questions Claude scored a Brier of 0.201 against Manifold's
0.137 (a gap of 0.064, twice the 0.032 on the 254 decided Polymarket questions) and called the side 34 times out of
57 against the price's 44. Its markets are thin play-money markets that their creator settles, often on judgment
("large amounts of time-off requests reported"), which once-a-day research cannot pin down. Questions already
selected still resolve and count; ``pool`` still reports Manifold's funnel.

Kalshi (``KALSHI_SELECTION_VERSION``, added 2026-11-10; v2 on 2026-12-07 widens the window to Tech's 30 days and raises
the limit from 4 to 8) adds up to ``KALSHI_DAILY_LIMIT`` Tech questions a day from its
Science and Technology series (weekly "Best AI" leaderboards, release-date markets), under the same window, price band
and one-per-event rule. It leaves out binary markets that are a threshold on a live number (``strike_type`` other than
custom), because once-a-day research cannot judge them, and markets whose best bid and ask are more than
``KALSHI_MAX_SPREAD`` (10 cents) apart or that lack either side, because their price says little. The price is the
midpoint of the best bid and ask, a separate benchmark (``KALSHI_METHOD``). Volume is counted in contracts, not dollars
(``volume_unit``), and needs at least ``KALSHI_MIN_VOLUME``. A Kalshi question resolves when the market is finalized
with a yes or no result.

The market price at selection time is kept as a benchmark forecaster. It is never part of
our call. A question resolves only when Polymarket's resolution is final: the market is
closed, one outcome pays 1, and the last UMA resolution status is "resolved".
"""

from __future__ import annotations

import gzip
import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from forecastlab import live_counts
from forecastlab.question_interest import unwanted

SELECTION_VERSION = "polymarket_selection_v12"
MARKET_METHOD = "market_price_v1"
GAMMA = "https://gamma-api.polymarket.com"
USER_AGENT = "ForecastLab/0.3 (+https://github.com/nikoamoretti/forecastlab)"
# Sent with every request. Polymarket serves pages of more than 50 events gzip-compressed only (since 2026-11-13;
# without the header it answers HTTP 406 "gzip_required"), so every request accepts gzip and fetch_json undoes it.
REQUEST_HEADERS = {"User-Agent": USER_AGENT, "Accept": "application/json", "Accept-Encoding": "gzip"}
FETCH_TRIES = 3  # a request that times out, cannot connect or gets one of RETRY_STATUSES is sent again
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
# Read in this order; an event belongs to the first tag that has an eligible market for it.
TOPICS = {"economy": "Economy", "finance": "Economy", "geopolitics": "World", "world": "World", "politics": "Politics",
          "tech": "Tech", "science": "Science", "health": "Science", "climate": "Science"}
MIN_DAYS, MAX_DAYS = 2, 10
# Topics whose markets may close further out than MAX_DAYS (v10 for Tech, v11 for the others): 2 to 30 days.
TOPIC_MAX_DAYS: dict[str, int] = {"Tech": 30, "World": 30, "Politics": 30, "Science": 30}
MIN_VOLUME = 2_500
# Topics that take their markets at a lower traded-volume floor (v8): Tech has the edges under test and too few results.
TOPIC_MIN_VOLUME: dict[str, int] = {"Tech": 1_000}
MIN_PRICE, MAX_PRICE = 0.05, 0.95
DAILY_LIMIT = 28  # unchanged in v11 although the topic limits add up to more: it caps what a day's research costs
EVENT_PAGE_SIZE = 100  # events asked for per request
MAX_EVENT_PAGES = 5  # pages per tag (v10): a full page is followed by the next one, up to this many
# Markets that settle when someone takes office, not when trading closes.
SLOW_SETTLING = re.compile(r"\bnext (prime minister|president|chancellor|premier|pm|leader|speaker)\b", re.IGNORECASE)
# Rules that allow settling this long after the listed end date mark a slow-settling market.
LATE_SETTLING = timedelta(days=30)
RULES_DATE = re.compile(r"\b(January|February|March|April|May|June|July|August|September|October|November|December)"
                        r" (\d{1,2}),? (\d{4})\b")
TOPIC_LIMIT = 4
# Topics that take more questions a day than TOPIC_LIMIT (v10, v11).
TOPIC_LIMITS: dict[str, int] = {"Tech": 12, "World": 8, "Politics": 6}
# Pending questions in one topic resolving within CLUSTER_DAYS of each other hinge on much the same news.
CLUSTER_LIMIT = 5
# Year-end questions settle together on one day (December 31) without being one bet, so these may hold more (v10, v11).
TOPIC_CLUSTER_LIMITS: dict[str, int] = {"Tech": 100, "World": 15, "Politics": 10, "Science": 10}
CLUSTER_DAYS = 1
# Several price thresholds or windows on one asset are one bet.
ASSET_LIMIT = 2
ASSETS = {
    "bitcoin": r"bitcoin|\bbtc\b", "ethereum": r"ethereum|\beth\b|\bether\b", "solana": r"solana|\bsol\b",
    "xrp": r"\bxrp\b|ripple", "dogecoin": r"dogecoin|\bdoge\b", "gold": r"\bgold\b|\bxau\b",
    "silver": r"\bsilver\b", "oil": r"\boil\b|\bwti\b|\bbrent\b|crude",
    "s&p 500": r"s&p|\bspx\b|\bsp500\b", "nasdaq": r"nasdaq|\bndx\b", "dow": r"\bdow jones\b|\bdjia\b",
}
ASSET_PATTERNS = {name: re.compile(pattern, re.IGNORECASE) for name, pattern in ASSETS.items()}
# AI leaderboard questions (v12): rankings of labs and models, arena and benchmark scores, weekly usage rankings.
AI_LEADERBOARD = re.compile(
    r"best ai\b(?!\s+(startups?|founders?|investors?|companies|company\b(?! (on|at|this))))|#\d+ ai|top.ranked ai|best-ranked|\bai (lab|model|company)\b.*\b(best|top|#\d|second|third)\b|"
    r"\b(best|second-best|third-best|top|#\d) .*\bai (labs?|models?|agents?|company|companies)\b|arena score|chatbot arena|"
    r"(text|code|math|webdev|vision) arena|humanity.s last exam|livebench|pareto efficient|intelligence index|lmarena|"
    r"best (coding|math|text-to-image|text-to-video|ai agent|agent)|top (\d )?chinese ai|top \d ai|best chinese ai|"
    # a ranking only: "Top coding AI this month (Arena.ai): Claude?", not "a top AI startup launch"
    r"\b(top|best|most popular)\b[\w\s-]{0,30}?\bai\b(?=\s+(this|on|at the end|by the end)\b|\s*[:(])|"
    r"openrouter market share", re.IGNORECASE)
LEADERBOARD_LIMIT = 3  # pending at once, whatever their dates
# Fallback: a ticker written as "(NVDA)" or "$NVDA".
TICKER = re.compile(r"\(([A-Z]{1,5})\)|\$([A-Z]{1,5})\b")

MANIFOLD_SELECTION_VERSION = "manifold_selection_v6"  # v6: no crypto, spoken-word, gossip or market-meta questions
MANIFOLD_METHOD = "manifold_price_v1"
MANIFOLD = "https://api.manifold.markets/v0"
MANIFOLD_TOPICS = {"economics-default": "Economy", "politics-default": "Politics", "technology-default": "Tech",
                   "world-default": "World"}
MANIFOLD_MIN_BETTORS = 15
MANIFOLD_MIN_VOLUME = 1_000
# 0 since manifold_selection_v5 (2026-12-05): no new Manifold questions; see the module docstring.
MANIFOLD_DAILY_LIMIT = 0
# Markets about the creator themselves ("Will I get the job?"), which the creator resolves.
PERSONAL = re.compile(r"\b(I|I'm|I'll|me|my)\b")

Fetch = Callable[[str], Any]
# Optional funnel counter: the selection functions add 1 under a key such as "drop:volume" or "select:chosen".
Stats = dict[str, int]


def _count(stats: Stats | None, key: str, amount: int = 1) -> None:
    if stats is not None and amount:
        stats[key] = stats.get(key, 0) + amount


def response_body(raw: bytes, encoding: str | None) -> bytes:
    """The body as it was before the server compressed it (urllib does not undo ``Content-Encoding`` itself)."""
    return gzip.decompress(raw) if (encoding or "").strip().lower() in ("gzip", "x-gzip") else raw


def refusal_text(error: urllib.error.HTTPError, limit: int = 300) -> str:
    """What the server said when it refused, on one line. The status alone hides the cause: on 2026-11-13 the
    body of Polymarket's HTTP 406 read "gzip_required" and named the header to send."""
    try:
        raw = response_body(error.read(), error.headers.get("Content-Encoding") if error.headers else None)
    except Exception:  # noqa: BLE001 - the refusal is being reported; failing to read its text must not replace it
        return ""
    return " ".join(raw.decode("utf-8", "replace").split())[:limit]


def fetch_json(url: str, *, opener: Callable[..., Any] = urllib.request.urlopen,
               sleep: Callable[[float], None] = time.sleep) -> Any:
    """GET ``url`` and parse the JSON. A timeout, a failed connection or a ``RETRY_STATUSES`` answer is tried again
    (``FETCH_TRIES`` in all, a few seconds apart); any other refusal is raised at once with the server's own text."""
    request = urllib.request.Request(url, headers=REQUEST_HEADERS)
    for attempt in range(1, FETCH_TRIES + 1):
        try:
            with opener(request, timeout=30) as response:
                return json.loads(response_body(response.read(), response.headers.get("Content-Encoding")))
        except urllib.error.HTTPError as exc:
            if exc.code in RETRY_STATUSES and attempt < FETCH_TRIES:
                sleep(3 * attempt)
                continue
            said = refusal_text(exc)
            raise urllib.error.HTTPError(exc.url or url, exc.code, f"{exc.reason}: {said}" if said else str(exc.reason),
                                         exc.headers, None) from exc
        except (OSError, http.client.HTTPException):  # no connection, a timeout, a body cut short
            if attempt == FETCH_TRIES:
                raise
            sleep(3 * attempt)
    raise AssertionError("unreachable")  # the loop returns or raises on its last attempt


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def settles_late(rules: str, closes: datetime) -> bool:
    """Whether the rules name a deadline well after the listed end date."""
    dates = [datetime.strptime(" ".join(m), "%B %d %Y").replace(tzinfo=UTC) for m in RULES_DATE.findall(rules)]
    return any(date > closes + LATE_SETTLING for date in dates)


def _yes_price(market: dict[str, Any]) -> float | None:
    outcomes, prices = json.loads(market.get("outcomes") or "[]"), json.loads(market.get("outcomePrices") or "[]")
    if outcomes != ["Yes", "No"] or len(prices) != 2:
        return None
    return float(prices[0])


def volume_floor(topic: str) -> int:
    """The traded-volume floor (USD) for a Polymarket event taken under ``topic``."""
    return TOPIC_MIN_VOLUME.get(topic, MIN_VOLUME)


def max_days(topic: str) -> int:
    """How many days ahead a market of ``topic`` may close (``TOPIC_MAX_DAYS``, else ``MAX_DAYS``)."""
    return TOPIC_MAX_DAYS.get(topic, MAX_DAYS)


def topic_limit(topic: str) -> int:
    """The most questions of ``topic`` one ``select`` call takes (``TOPIC_LIMITS``, else ``TOPIC_LIMIT``)."""
    return TOPIC_LIMITS.get(topic, TOPIC_LIMIT)


def cluster_limit(topic: str) -> int:
    """The most pending questions of ``topic`` that may resolve within ``CLUSTER_DAYS`` of one another."""
    return TOPIC_CLUSTER_LIMITS.get(topic, CLUSTER_LIMIT)


# A market on how many posts someone makes in a window names what is counted in its title, mostly with the number:
# "post 320-339 tweets", "200+ Truth Social posts", "fewer than 100 posts".
POST_NOUN = re.compile(r"\b(?:posts?|tweets?|retweets?)\b", re.IGNORECASE)
POST_NUMBER = re.compile(r"\b\d[\d,]*\s*(?:\+|(?:-|–|to)\s*\d[\d,]*)?\s+(?:[\w.]+\s+){0,2}(?:posts?|tweets?|retweets?)\b",
                         re.IGNORECASE)


def is_post_count(question: str, rules: str, now: datetime) -> bool:
    """Whether a market asks how many posts someone makes in a window (v9: never selected).

    Either the title puts a number on the posts, or it names posts and the research's own test calls it a count
    question (``live_counts.is_count_question``, which also reads the rules: "How many tweets will ... post?").
    Other counts and totals stay selectable: this is the one kind the research has shown it cannot read (see v9 above).
    """
    if POST_NUMBER.search(question):
        return True
    return bool(POST_NOUN.search(question)) and live_counts.is_count_question(
        {"question": question, "criteria": rules}, now.date().isoformat())


def _polymarket_reject(market: dict[str, Any], price: float | None, volume: float, now: datetime,
                       floor: int = MIN_VOLUME, days: int = MAX_DAYS,
                       tags: tuple[str, ...] = ()) -> str | None:
    """The first rule a market fails (None if it passes), in the order the rule has always been applied."""
    closes = market.get("endDate")
    if market.get("closed"):
        return "closed"
    if price is None:
        return "not_yes_no"
    if not closes:
        return "no_end_date"
    if volume < floor:
        return "volume"
    if not MIN_PRICE <= price <= MAX_PRICE:
        return "price_band"
    if SLOW_SETTLING.search(market.get("question") or ""):
        return "next_leader"
    if not now + timedelta(days=MIN_DAYS) <= _parse_time(closes) <= now + timedelta(days=days):
        return "window"
    if settles_late(market.get("description") or "", _parse_time(closes)):
        return "settles_late"
    if is_post_count(market.get("question") or "", market.get("description") or "", now):
        return "post_count"
    return unwanted(market.get("question") or "", tags)


# Traded-volume bands (USD) for the pool funnel: how many markets that pass every rule except the volume floor sit in each.
VOLUME_BANDS = (("under_1k", 0, 1_000), ("1k_2.5k", 1_000, 2_500), ("2.5k_5k", 2_500, 5_000),
                ("5k_10k", 5_000, 10_000), ("10k_up", 10_000, float("inf")))


def _volume_band(volume: float) -> str:
    return next(name for name, low, high in VOLUME_BANDS if low <= volume < high)


def _window_side(closes: Any, now: datetime, days: int = MAX_DAYS) -> str:
    """Where a market's end date sits against the closing window, for the funnel only."""
    try:
        moment = _parse_time(str(closes))
    except ValueError:
        return "no_end_date"
    if moment.tzinfo is None:
        return "no_end_date"
    if moment < now + timedelta(days=MIN_DAYS):
        return "ends_too_soon"
    return "ends_in_window" if moment <= now + timedelta(days=days) else "ends_too_late"


def candidates(now: datetime, fetch: Fetch = fetch_json, stats: Stats | None = None) -> list[dict[str, Any]]:
    """Every market that passes the rule, one per event, with its topic and event link.

    ``stats``, if given, counts the funnel (events and markets fetched per tag, markets dropped per rule)
    without changing what is returned.
    """
    window = {"closed": "false", "active": "true", "limit": str(EVENT_PAGE_SIZE), "order": "volume", "ascending": "false",
              "end_date_min": _iso(now + timedelta(days=MIN_DAYS))}
    found: dict[str, dict[str, Any]] = {}
    band_events: dict[str, set[str]] = {}  # funnel only: events with a market passing every rule but the volume floor
    for tag, topic in TOPICS.items():
        floor, days = volume_floor(topic), max_days(topic)
        query = window | {"tag_slug": tag, "end_date_max": _iso(now + timedelta(days=days))}
        events: list[dict[str, Any]] = []
        for page in range(MAX_EVENT_PAGES):  # a full page may have more behind it; a short one is the last
            batch = fetch(f"{GAMMA}/events?{urllib.parse.urlencode(query | ({'offset': str(page * EVENT_PAGE_SIZE)} if page else {}))}")
            events += batch
            if len(batch) < EVENT_PAGE_SIZE:
                break
        _count(stats, f"events:{tag}", len(events))
        for event in events:
            if event["id"] in found:
                _count(stats, "drop:event_already_taken_from_other_tag")
                continue
            eligible = []
            labels = tuple(str(label.get("slug")) for label in event.get("tags") or [])
            for market in event.get("markets", []):
                _count(stats, f"markets:{tag}")
                _count(stats, f"fetched:{_window_side(market.get('endDate'), now, days)}")
                price = _yes_price(market)
                volume = float(market.get("volumeNum") or 0)
                if stats is not None and _polymarket_reject(market, price, float("inf"), now, days=days, tags=labels) is None:
                    band = _volume_band(volume)
                    _count(stats, f"volume_band:markets:{band}")
                    band_events.setdefault(band, set()).add(str(event["id"]))
                reason = _polymarket_reject(market, price, volume, now, floor, days, labels)
                if reason:
                    _count(stats, f"drop:{reason}")
                    continue
                assert price is not None
                eligible.append((volume, market, price))
            if eligible:
                _count(stats, "drop:sibling_in_same_event", len(eligible) - 1)
                volume, market, price = max(eligible, key=lambda item: item[0])
                _count(stats, f"candidates:{tag}")
                found[event["id"]] = {
                    "id": f"polymarket-{market['id']}", "market_id": str(market["id"]), "topic": topic, "tag": tag,
                    "question": market["question"].strip(), "resolution_criteria": (market.get("description") or "").strip(),
                    "closes_at": market["endDate"], "volume": volume, "volume_floor": floor, "market_price": price,
                    "market_url": f"https://polymarket.com/event/{event['slug']}"}
            else:
                _count(stats, "drop:events_with_no_eligible_market")
    for band, event_ids in band_events.items():
        _count(stats, f"volume_band:events:{band}", len(event_ids))
    return list(found.values())


def asset_of(title: str) -> str | None:
    """The asset a price question is about (Bitcoin, gold, ...), named in its title, else None."""
    for name, pattern in ASSET_PATTERNS.items():
        if pattern.search(title):
            return name
    match = TICKER.search(title)
    return (match.group(1) or match.group(2)).lower() if match else None


def _day(item: dict[str, Any]) -> date | None:
    value = item.get("closes_at") or item.get("resolution_date")
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _near(a: dict[str, Any], b: dict[str, Any]) -> bool:
    first, second = _day(a), _day(b)
    return first is not None and second is not None and abs((first - second).days) <= CLUSTER_DAYS


def is_ai_leaderboard(title: str) -> bool:
    """Whether a question is about an AI leaderboard: who ranks where, a score on one, or the week's most used AI (v12)."""
    return bool(AI_LEADERBOARD.search(title))


def _crowd(item: dict[str, Any], held: list[dict[str, Any]]) -> str | None:
    """Which cap ("leaderboard", "cluster" or "asset") the pending questions in ``held`` already fill, else None."""
    if is_ai_leaderboard(item.get("question") or "") and sum(
            is_ai_leaderboard(other.get("question") or "") for other in held) >= LEADERBOARD_LIMIT:
        return "leaderboard"
    near = [other for other in held if _near(item, other)]
    if sum(other.get("topic") == item["topic"] for other in near) >= cluster_limit(item["topic"]):
        return "cluster"
    asset = asset_of(item.get("question") or "")
    if asset is not None and sum(asset_of(other.get("question") or "") == asset for other in near) >= ASSET_LIMIT:
        return "asset"
    return None


def _crowded(item: dict[str, Any], held: list[dict[str, Any]]) -> bool:
    """Whether the pending questions in ``held`` already fill the cluster or asset cap around ``item``."""
    return _crowd(item, held) is not None


def _event_key(item: dict[str, Any]) -> str:
    """The event a question belongs to: its market page (a Polymarket event URL), also kept on recorded questions."""
    return str(item.get("market_url") or item.get("resolution_source") or "")


def select(pool: list[dict[str, Any]], seen: set[str], limit: int = DAILY_LIMIT,
           pending: list[dict[str, Any]] | None = None, stats: Stats | None = None) -> list[dict[str, Any]]:
    """Take topics in turn, the most traded market first within each topic, skipping known ones.

    ``pending`` holds the questions not yet resolved (each with topic, question and closes_at or
    resolution_date); a candidate that would overfill a cluster around them is skipped (see
    ``_crowded``), and so is one that would overfill it together with questions chosen earlier.
    A candidate whose event (``market_url``) already has a pending question, from an earlier day or chosen
    earlier in this run, is skipped too: one event's outcome counts once.
    ``stats``, if given, counts the pool, the questions already seen, those left over at the topic and daily
    limits, those skipped by the event, cluster and asset caps, and those chosen.
    """
    by_topic: dict[str, list[dict[str, Any]]] = {}
    _count(stats, "select:pool", len(pool))
    for item in sorted(pool, key=lambda c: -c["volume"]):
        if item["id"] not in seen:
            by_topic.setdefault(item["topic"], []).append(item)
        else:
            _count(stats, "select:already_seen")
    held = list(pending or [])
    open_events = {_event_key(other) for other in held} - {""}  # events that already have an open question
    taken = dict.fromkeys(by_topic, 0)
    chosen: list[dict[str, Any]] = []
    while len(chosen) < limit and any(by_topic.values()):
        for topic in sorted(by_topic):
            while by_topic[topic] and taken[topic] < topic_limit(topic) and len(chosen) < limit:
                item = by_topic[topic].pop(0)
                if _event_key(item) and _event_key(item) in open_events:
                    _count(stats, f"select:event_already_open:{topic}")
                    continue
                crowd = _crowd(item, held)
                if crowd:
                    _count(stats, f"select:{crowd}_cap:{topic}")
                    continue
                chosen.append(item)
                held.append(item)
                open_events.add(_event_key(item))  # "" (no event known) never matches: it is checked above
                taken[topic] += 1
                _count(stats, f"select:chosen:{topic}")
                break
            else:
                # topic exhausted, at its topic limit, or the daily limit reached: what is left is never reached
                _count(stats, "select:left_at_daily_limit" if len(chosen) >= limit else f"select:left_at_topic_limit:{topic}",
                       len(by_topic[topic]))
                by_topic[topic] = []
    return chosen


# UMA's challenge window is two hours; six hours after the end with no dispute, the proposal stands.
PROPOSAL_SETTLED = timedelta(hours=6)


def _ended_before(end: Any, moment: datetime) -> bool:
    try:
        ended = _parse_time(str(end))
        return ended.tzinfo is not None and ended <= moment
    except ValueError:
        return False


def resolution(market_id: str, fetch: Fetch = fetch_json, now: datetime | None = None) -> dict[str, Any]:
    """{"status": "resolved", "outcome": 1|0} once final; "cancelled" for a 50/50 settlement; else pending.

    A closed market is final once its last UMA status is "resolved", or once it pays exactly 1 and 0 and
    either carries no UMA statuses (settled automatically) or has had an undisputed proposal for more
    than PROPOSAL_SETTLED after it ended: Gamma often leaves the status at "proposed" after UMA's two-hour
    challenge window passes, and a dispute would add "disputed". A pending result says why, without
    any price, for the run log.
    """
    market = fetch(f"{GAMMA}/markets/{market_id}")
    raw = market.get("umaResolutionStatuses") or "[]"
    statuses = (json.loads(raw) if isinstance(raw, str) else raw) or []
    prices = [float(p) for p in json.loads(market.get("outcomePrices") or "[]")]
    settled = prices in ([1.0, 0.0], [0.0, 1.0])
    long_proposed = (statuses[-1:] == ["proposed"] and "disputed" not in statuses
                     and _ended_before(market.get("endDate"), (now or datetime.now(UTC)) - PROPOSAL_SETTLED))
    final = statuses[-1:] == ["resolved"] or (settled and (not statuses or long_proposed))
    if not (market.get("closed") and final and len(prices) == 2):
        return {"status": "pending", "closed": bool(market.get("closed")), "uma": statuses[-1] if statuses else "",
                "settled_prices": settled}
    if prices == [1.0, 0.0]:
        return {"status": "resolved", "outcome": 1}
    if prices == [0.0, 1.0]:
        return {"status": "resolved", "outcome": 0}
    return {"status": "cancelled"}


def _manifold_reach(stats: Stats | None, slug: str, markets: list[dict[str, Any]], now: datetime) -> None:
    """Funnel only: where the fetched markets close (already past, before, inside, after the window) and whether the
    list comes back in ascending close order, to show whether the fetch can reach the window at all."""
    if stats is None:
        return
    times = [m["closeTime"] for m in markets if isinstance(m.get("closeTime"), int | float)]
    _count(stats, f"reach:{slug}:sorted_ascending", int(times == sorted(times)))
    for closes in times:
        days = (datetime.fromtimestamp(closes / 1000, tz=UTC) - now).total_seconds() / 86400
        bucket = ("already_past" if days < 0 else "0_to_2_days" if days < MIN_DAYS else "in_window" if days <= MAX_DAYS
                  else "after_window")
        _count(stats, f"reach:{slug}:{bucket}")


def manifold_candidates(now: datetime, fetch: Fetch = fetch_json, stats: Stats | None = None) -> list[dict[str, Any]]:
    """Manifold yes/no markets that pass the rule, in the same shape as Polymarket candidates.

    ``stats``, if given, counts markets fetched per topic and dropped per rule without changing the result.
    """
    start, end = now + timedelta(days=MIN_DAYS), now + timedelta(days=MAX_DAYS)
    found: dict[str, dict[str, Any]] = {}
    for slug, topic in MANIFOLD_TOPICS.items():
        query = {"term": "", "filter": "open", "contractType": "BINARY", "sort": "close-date", "topicSlug": slug,
                 "limit": "500"}
        markets = fetch(f"{MANIFOLD}/search-markets?{urllib.parse.urlencode(query)}")
        _count(stats, f"markets:{slug}", len(markets))
        _manifold_reach(stats, slug, markets, now)
        for market in markets:
            if market["id"] in found:
                _count(stats, "drop:already_taken_from_other_topic")
                continue
            if market.get("isResolved") or market.get("outcomeType") != "BINARY":
                _count(stats, "drop:resolved_or_not_binary")
                continue
            closes, price = market.get("closeTime"), market.get("probability")
            question = (market.get("question") or "").strip()
            if not isinstance(closes, int | float) or not isinstance(price, int | float):
                _count(stats, "drop:no_close_time_or_probability")
                continue
            closes_at = datetime.fromtimestamp(closes / 1000, tz=now.tzinfo)
            if not start <= closes_at <= end:
                # which side of the window tells whether the 500 fetched per topic reach it at all
                _count(stats, "drop:window_closes_too_soon" if closes_at < start else "drop:window_closes_too_late")
            elif not MIN_PRICE <= price <= MAX_PRICE:
                _count(stats, "drop:price_band")
            elif int(market.get("uniqueBettorCount") or 0) < MANIFOLD_MIN_BETTORS:
                _count(stats, "drop:bettors")
            elif float(market.get("volume") or 0) < MANIFOLD_MIN_VOLUME:
                _count(stats, "drop:volume")
            elif PERSONAL.search(question):
                _count(stats, "drop:personal")
            elif SLOW_SETTLING.search(question):
                _count(stats, "drop:next_leader")
            elif is_post_count(question, "", now):
                _count(stats, "drop:post_count")
            elif why := unwanted(question):
                _count(stats, f"drop:{why}")
            else:
                _count(stats, f"candidates:{slug}")
                found[market["id"]] = {
                    "id": f"manifold-{market['id']}", "market_id": str(market["id"]), "topic": topic, "tag": slug,
                    "question": question, "closes_at": _iso(closes_at), "volume": float(market["volume"]), "volume_floor": MANIFOLD_MIN_VOLUME,
                    "volume_unit": "mana",
                    "market_price": round(float(price), 4), "market_url": market["url"], "method": MANIFOLD_METHOD}
    return list(found.values())


def manifold_rules(item: dict[str, Any], fetch: Fetch = fetch_json) -> dict[str, Any]:
    """Search results carry no resolution rules; the market itself does. Fetched for chosen questions only."""
    detail = fetch(f"{MANIFOLD}/market/{item['market_id']}")
    rules = (detail.get("textDescription") or "").strip()
    return item | {"resolution_criteria": rules or f"Resolves as the Manifold market resolves: {item['market_url']}"}


def manifold_resolution(market_id: str, fetch: Fetch = fetch_json) -> dict[str, Any]:
    """{"status": "resolved", "outcome": 1|0} for YES/NO; "cancelled" for MKT or CANCEL; else pending."""
    market = fetch(f"{MANIFOLD}/market/{market_id}")
    if not market.get("isResolved"):
        return {"status": "pending"}
    resolved = market.get("resolution")
    if resolved == "YES":
        return {"status": "resolved", "outcome": 1}
    if resolved == "NO":
        return {"status": "resolved", "outcome": 0}
    return {"status": "cancelled"}


KALSHI_SELECTION_VERSION = "kalshi_selection_v4"  # v3: no crypto, spoken-word, gossip or market-meta questions; v4: the leaderboard cap
KALSHI_METHOD = "kalshi_price_v1"
KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
KALSHI_CATEGORY = "Science and Technology"
KALSHI_TOPIC = "Tech"
KALSHI_MIN_VOLUME = 1_000  # contracts
KALSHI_MAX_SPREAD = 0.10
KALSHI_DAILY_LIMIT = 8  # kalshi_selection_v2 (was 4); select applies the Tech topic limit (12) per call
KALSHI_MAX_PAGES = 100  # about 29 pages exist; a cursor that never ends must not hang the run


def _kalshi_number(value: Any) -> float | None:
    """A Kalshi number sent as a string such as "0.5600"; None when missing or empty."""
    try:
        return None if value in (None, "") else float(value)
    except (TypeError, ValueError):
        return None


def _kalshi_series_of(event_ticker: str, series: list[str]) -> str | None:
    """The longest series ticker equal to the event ticker or a prefix of it followed by "-"."""
    matches = [s for s in series if event_ticker == s or event_ticker.startswith(s + "-")]
    return max(matches, key=len) if matches else None


def kalshi_question(market: dict[str, Any]) -> str:
    """The market's title, plus the yes side when the title does not already say it ("Best AI this week: Claude?")."""
    title, side = (market.get("title") or "").strip(), (market.get("yes_sub_title") or "").strip()
    if not side or side.lower() in title.lower():
        return title
    return f"{title.rstrip(' ?')}: {side}?"


def _kalshi_reject(market: dict[str, Any], now: datetime) -> tuple[str, float | None] | None:
    """(the first rule a market fails, price or None) or None if it passes; the price is the bid/ask midpoint."""
    if market.get("market_type") != "binary":
        return "not_binary", None
    try:
        closes = _parse_time(str(market.get("close_time")))
    except ValueError:
        return "window", None
    if closes.tzinfo is None or not now + timedelta(days=MIN_DAYS) <= closes <= now + timedelta(days=max_days(KALSHI_TOPIC)):
        return "window", None
    if market.get("strike_type") not in (None, "", "custom"):
        return "numeric_strike", None
    bid, ask = _kalshi_number(market.get("yes_bid_dollars")), _kalshi_number(market.get("yes_ask_dollars"))
    if bid is None or ask is None or bid <= 0 or ask <= 0:
        return "one_sided", None
    if ask - bid > KALSHI_MAX_SPREAD + 1e-9:
        return "wide_spread", None
    price = round((bid + ask) / 2, 4)
    if not MIN_PRICE <= price <= MAX_PRICE:
        return "price_band", price
    if (_kalshi_number(market.get("volume_fp")) or 0) < KALSHI_MIN_VOLUME:
        return "volume", price
    if SLOW_SETTLING.search(market.get("title") or ""):
        return "next_leader", price
    if why := unwanted(kalshi_question(market)):
        return why, price
    return None


def kalshi_candidates(now: datetime, fetch: Fetch = fetch_json, stats: Stats | None = None) -> list[dict[str, Any]]:
    """Kalshi Science and Technology binary markets that pass the rule, one per event, in the candidate shape.

    ``stats``, if given, counts markets fetched and dropped per rule without changing the result.
    """
    rows = fetch(f"{KALSHI}/series?{urllib.parse.urlencode({'category': KALSHI_CATEGORY})}").get("series", [])
    series = [row["ticker"] for row in rows if row.get("category") == KALSHI_CATEGORY]
    query = {"status": "open", "min_close_ts": str(int((now + timedelta(days=MIN_DAYS)).timestamp())),
             "max_close_ts": str(int((now + timedelta(days=max_days(KALSHI_TOPIC))).timestamp())), "mve_filter": "exclude", "limit": "1000"}
    by_event: dict[str, list[tuple[float, dict[str, Any], float, str]]] = {}
    cursor = ""
    for _ in range(KALSHI_MAX_PAGES + 1):
        page = fetch(f"{KALSHI}/markets?{urllib.parse.urlencode(query | ({'cursor': cursor} if cursor else {}))}")
        for market in page.get("markets", []):
            _count(stats, "markets:fetched")
            event = str(market.get("event_ticker") or "")
            tag = _kalshi_series_of(event, series)
            if tag is None:
                _count(stats, "markets:other_category")
                continue
            _count(stats, "markets:science_and_technology")
            rejected = _kalshi_reject(market, now)
            if rejected:
                _count(stats, f"drop:{rejected[0]}")
                continue
            price = _kalshi_number(market.get("yes_bid_dollars")), _kalshi_number(market.get("yes_ask_dollars"))
            assert price[0] is not None and price[1] is not None
            by_event.setdefault(event, []).append(
                (_kalshi_number(market.get("volume_fp")) or 0.0, market, round((price[0] + price[1]) / 2, 4), tag))
        following = str(page.get("cursor") or "")
        if not following:
            break
        if following == cursor:
            raise RuntimeError("kalshi: a page returned the cursor it was asked with")
        cursor = following
    else:
        raise RuntimeError(f"kalshi: more than {KALSHI_MAX_PAGES} pages of markets")
    found = []
    for event, eligible in by_event.items():
        _count(stats, "drop:sibling_in_same_event", len(eligible) - 1)
        volume, market, price, tag = max(eligible, key=lambda item: item[0])
        _count(stats, "candidates:kalshi")
        rules = [(market.get("rules_primary") or "").strip(), (market.get("rules_secondary") or "").strip()]
        found.append({
            "id": f"kalshi-{market['ticker']}", "market_id": str(market["ticker"]), "topic": KALSHI_TOPIC, "tag": tag,
            "question": kalshi_question(market), "resolution_criteria": "\n\n".join(r for r in rules if r),
            "closes_at": market["close_time"], "volume": volume, "volume_floor": KALSHI_MIN_VOLUME,
            "volume_unit": "contracts", "market_price": price, "market_url": f"https://kalshi.com/events/{event}",
            "method": KALSHI_METHOD})
    return found


def kalshi_resolution(market_id: str, fetch: Fetch = fetch_json) -> dict[str, Any]:
    """{"status": "resolved", "outcome": 1|0} once finalized yes/no; "cancelled" if finalized otherwise; else pending."""
    market = fetch(f"{KALSHI}/markets/{market_id}")["market"]
    if market.get("status") != "finalized":
        return {"status": "pending"}
    if market.get("result") == "yes":
        return {"status": "resolved", "outcome": 1}
    if market.get("result") == "no":
        return {"status": "resolved", "outcome": 0}
    return {"status": "cancelled"}
