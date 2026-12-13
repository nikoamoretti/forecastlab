import json
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import live_prices  # noqa: E402


def _bars(price: float, start: datetime, hours: int) -> dict[int, tuple[float, float, float]]:
    t0 = int(start.timestamp())
    return {t0 + 3600 * i: (price * 0.99, price * 1.01, price * (1 + 0.004 * (-1) ** i)) for i in range(hours)}


def test_run_prices_crypto_questions_only_and_keeps_going_when_an_asset_fails(tmp_path) -> None:
    now = datetime(2026, 12, 3, 12, 40, tzinfo=UTC)
    questions = [
        {"id": "btc", "question": "Will the price of Bitcoin be above $52,000 on December 7?", "resolution_criteria": "",
         "closes_at": "2026-12-07T17:00:00Z", "topic": "Crypto"},
        {"id": "eth", "question": "Will Ethereum dip to $1,200 December 1-7?", "resolution_criteria": "",
         "closes_at": "2026-12-08T05:00:00Z", "topic": "Crypto"},
        {"id": "gpu", "question": "Will a new model top the leaderboard by December 7?", "resolution_criteria": "",
         "closes_at": "2026-12-07T00:00:00Z", "topic": "Tech"},
    ]
    (tmp_path / "questions.json").write_text(json.dumps({"questions": questions}))
    asked = []

    def fetch(product, start, end):
        asked.append(product)
        if product == "ETH-USD":
            raise TimeoutError("read timed out")
        assert end == now and (end - start).days == 31
        return _bars(60000.0, start, 31 * 24)

    assert live_prices.run([str(tmp_path)], now=now, fetch=fetch) == 0
    written = json.loads((tmp_path / "live_prices.json").read_text())
    assert sorted(asked) == ["BTC-USD", "ETH-USD"]
    assert set(written["questions"]) == {"btc"} and written["skipped"] == {"eth": "no recent ETH candles"}
    btc = written["questions"]["btc"]
    assert btc["asset"] == "BTC" and btc["settles_at"] == "2026-12-07T17:00Z" and btc["probability"] > 0.95
    assert written["read_at"] == "2026-12-03T12:40Z"
