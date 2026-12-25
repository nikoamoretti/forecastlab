# ForecastLab

Yes-or-no questions about the real world, forecast by Claude before the answer is known and scored against the
result and against the prediction market's price.

## How it works

1. **Every weekday a Claude routine picks the day's questions**: U.S. data releases (FRED) and prediction-market
   questions (Polymarket, Kalshi). [docs/DAILY_CLAUDE_FORECASTS.md](docs/DAILY_CLAUDE_FORECASTS.md)
2. **Claude Haiku researches each one on the web** in five passes and saves the pages it opened with the lines it
   quotes. A question whose research opened no page is not forecast. [docs/CURSOR_RESEARCH.md](docs/CURSOR_RESEARCH.md)
3. **A separate Claude that never sees the market price forecasts each question** from that research.
4. **Every evening the results are scored** and the track record is rebuilt into `data/track_record.json`.
   [docs/TRACK_RECORD.md](docs/TRACK_RECORD.md)
5. **The site shows the record**: the score, each question with its research, and a form to ask Claude a question.

The Metaculus tournament bot shares the research code. [docs/metaculus-bot.md](docs/metaculus-bot.md)

## Layout

| Path | What it is |
| --- | --- |
| `packages/forecasting/forecastlab/` | Question selection, research, the statistical baseline, the Metaculus bot |
| `apps/api/forecastlab_api/` | The API: serves the track record and research files, sign-in, question requests |
| `apps/web/` | The site (Next.js): track record, one page per question, ask a question |
| `scripts/` | What the daily routine and the workflows run |
| `artifacts/`, `data/` | Every day's questions, research and forecasts, and the built track record |

## Run on a Mac

Double-click `Start ForecastLab.command`, or run `./scripts/dev_up.sh`. It installs from the lockfiles, starts
the API (port 8765) and the site (port 3000) and opens it. Control-C stops both.

## Checks

```bash
uv sync --extra dev --frozen
uv run pytest -q          # tests
uv run ruff check         # lint, with caps on function size and branching
uv run mypy               # strict types
uv run vulture            # code nothing calls
cd apps/web && npm ci && npm run typecheck && npm run lint && npm run build
```

Every pull request runs the same checks plus the browser tests (`.github/workflows/ci.yml`), and so does a push
to any other branch unless it only adds daily-run data. A push to `grok/forecastlab-mvp` that changes more than
documentation runs them as the first part of the release (`.github/workflows/release.yml`), which then puts the
API and the site on Vercel: upload, stage, check, promote (`scripts/release_cloud.py`).
