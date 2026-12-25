# ForecastLab

ForecastLab records yes-or-no forecasts before outcomes are known and scores them against official results and market benchmarks.

## How it works

1. GitHub Actions freezes weekday questions and benchmarks. The daily Codex task sees only the blind questions.
2. Signed-in Codex researches each question once and records a probability, rationale and links before cutoff. Missing evidence gets a skip reason.
3. The [daily workflow](docs/CODEX_DAILY.md) checks model attribution, cutoff and probabilities, then rebuilds the public record.
4. Results are scored separately. The site preserves previous models and their original scores.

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
