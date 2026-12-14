"""Subjects the owner does not want researched (2026-12-14, owner's call).

Crypto ("I have 0 interest in" it) and bets on which words someone will say in a speech, hearing or call are never
researched again, whichever source or topic lists them. Two more kinds are left out because they say nothing about the
world: celebrity gossip and stunts, and markets about prediction markets themselves.
Used by the daily selection (``market_questions``), the Metaculus bot and the weekly miss review.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

# "Sol" and "ether" alone are left out on purpose: OpenAI has a model named Sol, and Solana markets say "Solana".
CRYPTO = re.compile(
    r"\b(bitcoins?|btc|ethereum|eth|solana|xrp|ripple|dogecoin|doge|hyperliquid|crypto\w*|stablecoins?|memecoins?|altcoins?|"
    r"coinbase|binance|kraken ipo|tether|usdt|usdc|microstrategy|mstr|satoshi|airdrops?|nfts?|defi|blockchains?)\b",
    re.IGNORECASE)
SPOKEN_WORDS = re.compile(
    r"\b(say|says|mention|mentions|utter|utters)\b|\b(use|uses) the (word|phrase|term)\b|\bbe (said|mentioned)\b",
    re.IGNORECASE)
GOSSIP = re.compile(
    r"\bpregnan\w*|\baffairs? (be )?(reported|confirmed)\b|\b(hug|kiss|dunk)\b|\bwear an?\b|\bpublicly insult\b|"
    r"\b(divorce|wedding|engaged|split in 20\d\d)\b", re.IGNORECASE)
MARKET_META = re.compile(r"\bpolymarket\b|\bkalshi\b|\bmindshare\b|\b(presidential|election|nominee|nomination) odds\b",
                         re.IGNORECASE)
CRYPTO_TAGS = frozenset({"crypto", "crypto-prices", "bitcoin", "ethereum", "solana"})
SPOKEN_WORDS_TAGS = frozenset({"mention-markets"})


def unwanted(title: str, tags: Iterable[str] = ()) -> str | None:
    """Why a question is never researched ("crypto", "spoken_words", "gossip", "market_meta"), else None.

    ``tags`` are the source's own labels for the event, when it has any; they catch crypto questions whose title names
    no coin ("Clarity Act signed into law in 2026?").
    """
    labels = set(tags)
    if CRYPTO.search(title) or labels & CRYPTO_TAGS:
        return "crypto"
    if SPOKEN_WORDS.search(title) or labels & SPOKEN_WORDS_TAGS:
        return "spoken_words"
    if GOSSIP.search(title):
        return "gossip"
    if MARKET_META.search(title):
        return "market_meta"
    return None
