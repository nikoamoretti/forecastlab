#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
unset OPENAI_API_KEY CODEX_API_KEY
exec /usr/bin/python3 scripts/cursor_research.py daily "$@"
