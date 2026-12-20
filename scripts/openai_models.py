"""List the OpenAI models the key can use and make one tiny test call per candidate model.

Prints model ids, HTTP statuses, token counts and (redacted, cut short) error messages only: never the key.
Run by .github/workflows/openai-models.yml (push to ``claude/openai-models-**`` or ``claude/metaculus-bot-practice-**``).
"""

from __future__ import annotations

import os
import re
import sys
from typing import Any

import httpx

from forecastlab.hashing import redact_secrets
from forecastlab.metaculus_bot import EXCLUDED_DOMAINS

BASE = "https://api.openai.com/v1"
INTERESTING = re.compile(r"^(gpt-6|gpt-5\.[5-9]|o[3-9])")
PROMPT = "Reply with the single word: ok"


def chat_probe(client: httpx.Client, model: str, body_extra: dict[str, Any]) -> str:
    body: dict[str, Any] = {"model": model, "messages": [{"role": "user", "content": PROMPT}]}
    body.update(body_extra)
    response = client.post(f"{BASE}/chat/completions", json=body)
    if response.status_code >= 400:
        try:
            message = str(response.json().get("error", {}).get("message", ""))
        except ValueError:
            message = response.text
        return f"status={response.status_code} error={redact_secrets(message[:220])}"
    data = response.json()
    usage = data.get("usage") or {}
    details = usage.get("completion_tokens_details") or {}
    text = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")[:20]
    return (
        f"status=200 model={data.get('model')} prompt={usage.get('prompt_tokens')} "
        f"completion={usage.get('completion_tokens')} reasoning={details.get('reasoning_tokens')} text={text!r}"
    )


def web_search_probe(client: httpx.Client, model: str, filters: dict[str, Any] | None) -> str:
    """One Responses API call with the web search tool; prints counts and cited domains only, never page text."""
    tool: dict[str, Any] = {"type": "web_search"}
    if filters:
        tool["filters"] = filters
    body = {
        "model": model,
        "input": "What was the most recent US CPI year-over-year inflation print, and when was it released? Cite sources.",
        "tools": [tool],
        "reasoning": {"effort": "low"},
        "max_output_tokens": 3000,
    }
    response = client.post(f"{BASE}/responses", json=body)
    if response.status_code >= 400:
        try:
            message = str(response.json().get("error", {}).get("message", ""))
        except ValueError:
            message = response.text
        return f"status={response.status_code} error={redact_secrets(message[:300])}"
    data = response.json()
    items = data.get("output") or []
    searches = sum(1 for i in items if isinstance(i, dict) and i.get("type") == "web_search_call")
    domains: set[str] = set()
    for item in items:
        for part in item.get("content") or [] if isinstance(item, dict) else []:
            for note in part.get("annotations") or [] if isinstance(part, dict) else []:
                url = str(note.get("url") or "") if isinstance(note, dict) else ""
                host = url.split("/")[2] if url.count("/") >= 2 else ""
                if host:
                    domains.add(host)
    usage = data.get("usage") or {}
    return (
        f"status=200 searches={searches} input={usage.get('input_tokens')} output={usage.get('output_tokens')} "
        f"cited={sorted(domains)}"
    )


def main() -> int:
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        print("openai: OPENAI_API_KEY is not set")
        return 0
    client = httpx.Client(headers={"Authorization": f"Bearer {key}"}, timeout=120)
    response = client.get(f"{BASE}/models")
    print(f"models: status={response.status_code}")
    ids: list[str] = []
    if response.status_code == 200:
        ids = sorted(str(m.get("id")) for m in response.json().get("data") or [] if isinstance(m, dict))
        print(f"models: {len(ids)} in all")
        for model_id in ids:
            if INTERESTING.match(model_id):
                print(f"  {model_id}")
    wanted = [m.strip() for m in os.environ.get("OPENAI_PROBE_MODELS", "").split(",") if m.strip()]
    candidates = wanted or [m for m in ids if INTERESTING.match(m) and "-20" not in m][:8]
    for model in candidates:
        for label, extra in (
            ("reasoning=low", {"max_completion_tokens": 400, "reasoning_effort": "low"}),
            ("no reasoning, temperature", {"max_completion_tokens": 400, "temperature": 0.3}),
            ("max_tokens", {"max_tokens": 400}),
        ):
            print(f"probe {model} [{label}]: {chat_probe(client, model, extra)}")
    search_model = os.environ.get("OPENAI_PROBE_SEARCH_MODEL", "").strip()
    if search_model:
        blocked = {"blocked_domains": list(EXCLUDED_DOMAINS)}
        print(f"web search {search_model} [blocked_domains]: {web_search_probe(client, search_model, blocked)}")
        print(f"web search {search_model} [no filter]: {web_search_probe(client, search_model, None)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
