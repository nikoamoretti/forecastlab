# ForecastLab

- Run Python commands from the repository root. Install with `uv sync --extra dev --frozen`. Check research changes with `uv run python -m pytest tests/test_cursor_research.py`, then run the full suite, `uv run python -m ruff check` and `uv run python -m mypy`.
- Research code lives in `packages/forecasting/forecastlab/cursor_research.py`. Keep the Mac entry point in `scripts/cursor_research.py` compatible with Python 3.9 and the standard library.
- Use fixture questions in tests. Live daily branches, publishing and forecasts have external effects. Verify saved findings and source checks before reporting success.
- The default branch triggers production releases. Keep workflow credentials out of artifacts. See `apps/web/AGENTS.md` for frontend work.

Use docs/CODEX_DAILY.md for production runs. Keep model work on signed-in Codex. Validate with `uv run --frozen python -m scripts.codex_daily --verify`. Preserve historical identifiers and frozen calls.
