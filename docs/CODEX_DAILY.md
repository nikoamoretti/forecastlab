# Daily Codex forecasts

GitHub Actions prepares the weekday branch `codex/daily-forecasts-YYYYMMDD` at 10:10 UTC. Check preparation succeeded, including all feeds. A manual prepare dispatch can recover a missed schedule. Do not select a second roster or regenerate frozen inputs. The optional Mac batch is separate and should never run on the native daily roster.

The signed-in weekday Codex task reads a blind projection of the frozen questions. Keep raw prices out of model context. Research once, cite actual pages and record the real model and UTC time. Use explicit skips. Never export session credentials, API keys, private state or model transcripts. There is no hosted model fallback.

After sealing, use a fresh checkout of the daily branch. Run `uv sync --frozen` and `uv run --frozen python -m scripts.codex_daily "$STATE" YYYYMMDD` where STATE holds the private dated packet and predictions. Review only the generated public artifacts, data/track_record.json and data/research changes. Never replace a recorded set. Open a PR and check CI. Owner merge triggers the reviewed production release. Verify the public question, probability and attribution.

For nightly resolution dispatch daily-run.yml with step finish and a separate codex/daily-forecasts-YYYYMMDD-results branch. Review the scored changes before merging. Prior calls stay frozen. Both CI and finish run `python -m scripts.codex_daily --verify` without any model calls. The research archive retains historical provider names.
