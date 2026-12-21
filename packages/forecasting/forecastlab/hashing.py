from __future__ import annotations

import re

API_KEY_PATTERN = re.compile(r"(?i)(api[_-]?key|authorization|bearer|token)\s*[:=]\s*['\"]?([A-Za-z0-9_\-.]{8,})")
LONG_SECRET_PATTERN = re.compile(r"\b(?:sk-|xai-|tvly-|Bearer )[A-Za-z0-9_\-.]{8,}\b")


def redact_secrets(value: str) -> str:
    redacted = API_KEY_PATTERN.sub(r"\1=[REDACTED]", value)
    return LONG_SECRET_PATTERN.sub("[REDACTED]", redacted)


