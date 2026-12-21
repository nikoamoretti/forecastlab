"""What every forecaster's reading must be free of: prediction-market sites and sentences that quote odds."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

RESEARCH_FILE = "research.json"
TEXT_CHARS = 8000  # kept per source in research.json

# Forecasters must never see market prices: no market sites, and no sentence that mentions one.
MARKET_DOMAINS = ("polymarket.com", "kalshi.com", "manifold.markets", "metaculus.com", "predictit.org",
                  "betfair.com", "smarkets.com", "oddschecker.com")
MARKET_WORDS = re.compile(r"polymarket|kalshi|manifold|metaculus|predictit|betting odds|implied probability"
                          r"|prediction markets?|betting markets?|sportsbooks?|bookmakers?", re.IGNORECASE)
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")

def is_market_site(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == domain or host.endswith("." + domain) for domain in MARKET_DOMAINS)


def clean(text: str) -> str:
    """The text without any sentence that names a prediction market or odds, whitespace collapsed."""
    kept = [s.strip() for s in SENTENCE.split(text or "") if s.strip() and not MARKET_WORDS.search(s)]
    return re.sub(r"[ \t]+", " ", "\n".join(kept)).strip()
