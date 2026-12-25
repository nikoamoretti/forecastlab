import pytest
from scripts.codex_daily import check_call


def test_public_call_requires_blind_probability_before_cutoff():
    question = {"id": "q", "source": "day", "call": {"method": "codex_call_v1", "probability": .53}}
    row = {"probability": .53, "created_at": "2026-01-01T10:00:00Z", "rationale": "example", "sources": ["https://example.org"]}
    evidence = {"model": "gpt-test", "researched_by": {"q": "codex-gpt-test"}, "sources": {"q": [{"url": "https://example.org"}]}}
    cutoff = "2026-01-01T11:00:00Z"
    check_call(question, row, evidence, cutoff, "day")
    for changes in ({"probability": .52}, {"created_at": cutoff}, {"sources": []}):
        with pytest.raises(ValueError):
            check_call(question, {**row, **changes}, evidence, cutoff, "day")
