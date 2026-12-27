# Metaculus FutureEval bot (v2)

`scripts/metaculus_bot.py` (logic in `packages/forecasting/forecastlab/metaculus_bot.py`, percentile-to-CDF maths in
`packages/forecasting/forecastlab/metaculus_cdf.py`) forecasts open questions in the Fall 2026 FutureEval tournament
(id 33121, slug `fall-futureeval-2026`) and the minibench series. Ranking is the sum of per-question scores, so
coverage matters; so does never posting a malformed forecast.

**Question types:** binary, multiple choice, numeric and discrete (about 51%, 16%, 22% and 11% of the tournament).
Anything else (date, conditional, group of questions, malformed) is skipped and counted in the run log under
`unsupported` with its type string, so we notice if one ever appears. The listing request sends `forecast_type` once
per supported type. Questions are taken soonest closing first.
Questions on crypto, or on which words someone will say, are skipped too (2026-12-14, owner's call) and listed in the
run log under `skipped_not_wanted`.

**Per run:** list open questions, skip those this account already forecast (and those that failed three times, see
State), take up to 15 (and no more than 60 per rolling 24 hours, counted from our own forecast timestamps), process
them with 3 worker threads. Each question is forecast in one of two modes, posted, then commented on privately. The
two posts are retried up to three times on a network error, a 429 or a 5xx; any other 4xx is not resent.

**Modes**

* **FULL** (default). A model writes 5 search queries (current state, latest data release or official source named
  in the resolution criteria, scheduled dates, history and base rates, what could change it). Tavily searches them
  (forecasting and prediction-market sites excluded). A notes call writes at most 500 words and names up to 3
  follow-up queries; those are searched too (`followup_search_depth`, default basic). A digest call writes at most 650
  words, type aware: for numeric and discrete questions the latest values with dates, trend, historical range and
  upcoming releases; for multiple choice the evidence for each option. Then a panel of 3 independent forecast calls
  runs in parallel threads, each seeing only the question view and the digest, with reasoning effort `medium` and up
  to 8000 tokens.
* **LEAN.** 3-4 queries, one search pass, one digest call, ONE forecast call, no reasoning effort. Used when either
  limit is reached: the money spent in the last rolling 24 hours (earlier runs from the state file plus this run,
  model calls and search fees) is at or above `daily_full_budget_usd` (default $4, about 27 FULL questions), or our
  own forecasts in the last 24 hours on questions that are still open plus the questions already started in this
  run reach `full_per_24h` (default 30). That keeps spend near $5 a day on burst days without skipping questions. The run log records the mode per question and
  `spent_last_24h_usd`. With `--include-forecasted` (practice) earlier forecasts do not count toward the count
  limit, so a rehearsal always starts in FULL.

**Search credits.** The search key is on Tavily's free plan: 1,000 credits a month (a basic search costs 1, an
advanced one 2), refilled on the 1st, no pay-as-you-go. Full research on every question would use them up before
the month ends (about 8 a question against about 200 questions a month in season), and then every search fails. So
before it forecasts, a run asks Tavily how many credits are left (`fetch_search_credits`; plan credits plus
pay-as-you-go when that is on) and gives each question a search budget (`searches_per_question`): credits left,
divided by the days left in the month, divided by the questions expected per day (the average of the last 48
hours from the state file, or this run's batch if larger), between 3 and 8. Full mode spends it on up to 5 planned
queries first and follow-ups with what remains; lean mode on up to 4 queries. If fewer than 3 credits per question
are left, the questions that cannot be researched are not started: no model call, no failure count, and the run
log says `stopped: search credits exhausted`. If the usage request fails the budget is 8 (no limit). The run log
has `search_credits_left` and `searches_per_question`, and the script prints both on a line of their own whenever
questions were up. A practice run uses about 45 credits. More credits (pay-as-you-go at $0.008 each, or the free
search credits Metaculus hands out each season) would lift the limit with no code change.

**Forecast prompts** (one per type) state today's date, say the question is still open and must never be answered as
if decided, and ask for JSON with `reasoning` first and the numbers after it: `probability`; `probabilities` per
option (exact labels); or `percentiles` 2.5 to 97.5 in the question's unit (plain numbers, strictly increasing, wide
intervals). The numeric prompt carries the SDK's two bound sentences (nominal bounds when present).

**Panel and aggregation.** A member that fails parsing or validation is dropped and its error recorded; the question
survives as long as one member is valid, and with none nothing is posted.

* binary: median of the members, clipped to 1%-99%.
* multiple choice: members must match the options (exactly, else case-insensitively; unknown keys ignored, missing
  counts as 0) and sum to 0.9-1.1 before normalising; the mean per option gets a floor of `min(0.01, 0.5/n)` and is
  renormalised so the values sum to exactly 1.0 at 6 decimals, each within [0.001, 0.999].
* numeric and discrete: each member's percentiles become a CDF; the CDFs are averaged pointwise (a mixture).

**Angles and review** (since 2026-12-20; the script turns both on, `--no-lenses` and `--no-critic` turn them off; the
library's `RunConfig` keeps them off). In FULL mode each panel member gets one angle (`PANEL_LENSES`: outside view,
inside view, red team) added before the answer format, because three copies of one prompt gave nearly identical
answers. Then a lead forecaster (`CRITIC_PROMPT`, the panel model at `--critic-reasoning-effort`, default high) sees
the same question view and digest plus every valid member's forecast and reasoning, checks them against the
resolution criteria, the dates, the digest and base rates, and gives its own forecast in the same format. The final
answer weighs the panel's aggregate and the review equally (binary: mean of the two; multiple choice: mean per
option; numeric: mean of the two CDFs). If the review fails validation, or the blend does, the panel's answer stands
and the run log's `warnings` says so; the review is in the run log as `critic`. The posted comment then shows the
review's reasoning. LEAN mode has no angles and no review. The review sees nothing the panel did not see.

**Numeric CDF rules** (`metaculus_cdf.py`, a port of the official SDK's `NumericDistribution`, forecasting-tools
0.3.7, MIT). Percentiles in the question's units are checked (log-scale fields, not far outside the bounds), given
explicit bound points, evaluated on the question's grid (201 points, or `inbound_outcome_count + 1` for discrete),
and standardised: nothing beyond a closed bound, at least 0.001 beyond an open one, a minimum step of
0.01/(size-1), a maximum step of 0.2 scaled to the grid. `validate_cdf` then checks length, range, strictly
increasing steps within those limits and the end points before anything is posted. Nothing that fails validation is
ever sent. Checked against the SDK itself on 2026-12-08 (random percentile sets, all bound combinations, linear and
log scales, grids of 6 to 201 points): identical to within 1e-5 whenever the declared values are all different, and
rejected by both in the same cases. The one deliberate difference is repeated values (several percentiles with the
same value): the CDF jumps to the highest of them at that value, mass declared exactly at a bound stays inside the
range, and repeated values beyond an open bound keep their place (the SDK moves them onto the bound, and fails
outright on some of these inputs).

**Isolation:** the question view is an allowlist (title, type, description, resolution criteria, fine print, options,
unit, bound sentences, open, close and resolve times, today). Community prediction, aggregations, forecaster counts
and prices are never passed on. Notes and digests are told to drop any market or forecasting-platform odds.
Tournament rules forbid a human in the loop and blind copying of the community prediction; the bot never sees the
community prediction.

**Comment.** The private comment shows the final forecast (binary percent; one line per option; the 5th, 25th,
median, 75th and 95th percentile values with the unit), one line on how it was made (how many independent forecasts
were combined and how, how many searches in how many passes), the reasoning of the panel member closest to the final
answer, and research highlights.

**Schedule:** `.github/workflows/metaculus-bot.yml`, cron `8,28,48 * * * *` plus manual dispatch (inputs: `dry_run`,
`tournament`, `max_questions`). Read-only repo permissions; it never pushes. The run log JSON is uploaded as an
artifact (30 days, one `iter-NN` folder per bot run) and never committed.

**Between runs:** a small first job (`timer`) reads the environment `metaculus-watch` through the API and picks one of
two ways to wait. The bot, the state file, the concurrency group and every stop below are the same in both.

* **Environment timer** (job `forecast-after-wait`), when the environment's only protection rule is a wait timer of 15
  to 60 minutes. GitHub holds the job for that time without a runner; then it runs the bot once, saves the state and
  starts the next run. With 17 minutes the bot runs about every 18-19 minutes, at no fixed minute; the first run
  after a push or a restart waits too. No deployment records (`deployment: false`). If the job starts less than 10
  minutes after the check (timer removed or skipped by hand), it falls back to the watch loop. It starts no next run
  when another one is already waiting on the timer.
* **Watch loop** (job `forecast`), in every other case, including an error in the check.

One-time setup of the timer (needs repository admin; the next run to start picks it up):
`gh api -X PUT repos/nikoamoretti/forecastlab/environments/metaculus-watch -F wait_timer=17`. To go back to the watch
loop, delete the environment. How a run waiting on the timer counts in the concurrency group is not documented by
GitHub and was not tried before this was written (2026-12-24): check the first runs after the setup.

**Watch loop:** a run in this mode runs the bot, sleeps until the next :08, :28 or :48 UTC, runs it again, and so on
for up to 320 minutes, then dispatches the next run of the same workflow on `grok/forecastlab-mvp` (`actions:
write`), so the bot keeps going without any machine of ours. The concurrency group keeps one run at a time; cron, the
push trigger and the Mac timer just queue behind it (cron restarts the chain if it ever breaks). A failed bot run is
logged and turns the run red but the loop continues; a 401/403 from Metaculus stops and does not chain. Dry runs,
tournament inputs other than `33121,minibench`, a missing token and dates after 2027-04-30 run once without chaining.
Starting the next run is tried up to five times. **Kill switch:** set the repository variable `METACULUS_LOOP=off`
(read when a run starts, so later runs do one bot run without waiting and do not chain) and cancel the running or
waiting run to stop it now. The Mac timer is now only a backup.

**State.** The workflow passes `--state-file`: a JSON file with a failure count per question id and the money
spent by each run of the last 48 hours. A question that failed three times is skipped (`skipped_after_failures` in
the run log) so one broken question cannot burn money every 20 minutes; counts are kept only while the question is
open. The spend history drives the LEAN switch above. The file travels from one run to the next through the
Actions cache (`metaculus-bot-state-<run id>`, newest entry wins). A missing or corrupt file means empty state; it is
written atomically at the end of a run and not on dry runs.

Provider HTTP 402 and explicit quota errors pause paid requests for 30 minutes. In-flight requests can
finish and their costs are logged. A panel interrupted by billing cannot submit a partial result. Billing
failures do not count toward the three question failures. After the pause the next eligible question runs
alone before parallel processing resumes. No paid test request is made. Ordinary rate limits are separate.

Run logs label the revised prompts `event_window_v1`. The time available to an event comes from its
resolution criteria. Submission and adjudication dates are distinct. Compare forecasts only after resolution,
separating models, prompt versions, question types and tournament rounds.

**Practice:** `.github/workflows/metaculus-bot-practice.yml` (manual dispatch, or a push to a branch named
`claude/metaculus-bot-practice-**`) runs (a) real posts in `bot-testing-area` with `--include-forecasted`, up to 6
questions, all FULL, $3 ceiling, then (b) a dry run on the real tournaments, 4 questions with `--full-per-24h 2` (two
FULL, two LEAN), $2 ceiling. Both print a block per question (`--print-details`: type, post id, title, mode, the
question's options or bounds, final forecast, each member's summary or error, searches, cost, error), and both run
directories are uploaded as an artifact (7 days). Step (b) runs even if (a) failed, and the job fails if either
failed. Read the job log or the artifact before trusting a change to the bot.

**Standing:** `.github/workflows/metaculus-standing.yml` (manual dispatch, or a push to a branch named
`codex/metaculus-standing-**`) runs `scripts/metaculus_standing.py`, read-only. Its job log shows the bot's line on the
Fall 2026 leaderboard (`ours: rank=... score=... questions=...`, spot peer score summed over scored questions), the top
5 bots, the Preseen bots (`watch:`), how many bots are on the board, and our forecasts still waiting to resolve by
month. For numeric project IDs and the extra rounds passed with `--score-project`, use the
`contribution` lines for settled scores. Match by project and post ID and reconcile totals to the leaderboard.
The filtered posts listing alone can omit resolved questions.

**Token:** add the repo secret `METACULUS_TOKEN` (the bot account's API token; sent as `Authorization: Token ...`).
Without it every run prints `METACULUS_TOKEN not set; skipping` and stays green. Model and search keys use the same
secrets as the daily run (`OPENROUTER_API_KEY` or `FORECASTLAB_MODEL_API_KEY`, `TAVILY_API_KEY` or
`FORECASTLAB_SEARCH_API_KEY`).

**Models** (since 2026-12-20, when the OpenRouter account ran out of credit): the workflows set three models through
environment variables (a repo variable of the same name overrides each): `METACULUS_BOT_MODEL` = `gpt-6.3-astra` for
the FULL panel, `METACULUS_BOT_RESEARCH_MODEL` = `gpt-6.2-sol` for queries, notes and digest, and
`METACULUS_BOT_LEAN_MODEL` = `gpt-6.2-sol` for the single LEAN forecast (`--model`, `--research-model`,
`--lean-model`). A model id that names an OpenAI model (`gpt-...`, `o3`) is called directly at api.openai.com with
the `OPENAI_API_KEY` secret; an id with a vendor prefix (`anthropic/claude-sonnet-5.5`) goes through OpenRouter. On
OpenAI every call sends `reasoning_effort` (the FULL panel's, else `low`) and `max_completion_tokens` (the answer's
limit plus 4,000 tokens of reasoning room) and no temperature, which these models refuse. OpenAI reports no cost, so
spend is counted from `OPENAI_RATES_PER_MTOK` (list prices read 2026-12-20: Astra 6.3 $8 in and $40 out per million
tokens, Sol 6.2 $2 and $10); an unlisted OpenAI model counts at the dearest rate. `scripts/openai_models.py`
(workflow `openai-models.yml`, push to `claude/openai-models-**`) lists the models the key can use.

**Research backend** (`--research-backend`, env `METACULUS_BOT_RESEARCH_BACKEND`; the workflows choose
`openai-web` since 2026-12-20, the script's default is `tavily`). With `openai-web` and an OpenAI research model, the
research model searches the web itself in one Responses API call with the `web_search` tool, at most 6 searches in
FULL mode and 4 in LEAN (`--web-searches`, `--web-searches-lean`; the prompt asks for at least 5 and 2), with `filters.blocked_domains` set to
`EXCLUDED_DOMAINS` (accepted by the API on 2026-12-20). It writes notes (facts with dates and URLs, at most 700 or 400
words, no forecast), and the usual digest step makes the digest from them, dropping any market or forecasting-site
odds. A cited URL on a blocked site adds a run-log warning. If the call fails, the question falls back to the Tavily
passes with a warning. Tavily credits then no longer limit how many questions a run starts. Spend counts the call's
tokens at list price plus `OPENAI_WEB_SEARCH_FEE_USD` ($0.025, an estimate on the high side) a search; one search
brought about 8,500 input tokens on 2026-12-20. The repo's two search secrets are the same Tavily key
(`openai-models.yml` prints both keys' credits).

**Costs:** before 2026-12-20, model `anthropic/claude-sonnet-5.5` on OpenRouter (Sonnet 5.5 lists at $2 in and $10
out per million tokens). Measured in the practice run of 2026-12-08 (6 FULL
questions, every type): $0.093 of model calls per FULL question (3 research and 3 panel calls, about 24,000 prompt
and 4,500 completion tokens) plus 5-8 searches, so about $0.15 with search fees. LEAN is about $0.05 of model calls
(3 calls) plus 3-4 searches, about $0.08. Every successful search is counted as spend at Tavily's pay-as-you-go
price ($0.008 basic, $0.016 advanced; `SEARCH_FEE_USD`), in the per-question cost, the run total, the cost ceiling
and the 24-hour budget; the run log's `usage` shows `searches` and `search_usd`. On the free plan that money is
not actually charged, so reported costs are an upper bound. Both workflows also print one `search credits:` line
(plan and credits used) at the start of a run. A run stops starting new questions once it has spent $6.00 (OpenRouter's reported cost, else the list-price
estimate, plus search fees; questions already running finish). If OpenRouter rejects the reasoning parameter (HTTP
400) the call is retried once without it (temperature 0.3, at most 2500 tokens) and the run log counts
`reasoning_fallbacks`.

**Flags** (`scripts/metaculus_bot.py`): `--dry-run`, `--tournament` (repeatable or comma separated; default
`33121,minibench`), `--max-questions 15`, `--max-per-24h 60`, `--cost-ceiling 6.0`, `--panel-size 3`,
`--full-per-24h 30`, `--daily-full-budget 4.0`, `--question-workers 3`, `--include-forecasted` (practice only), `--types`, `--state-file`,
`--reasoning-effort` (`none` switches it off), `--followup-search-depth`, `--print-details`, `--model`, `--out-dir`.
The summary line is `open binary=N forecast=N posted=N errors=N cost=$X stopped=... open=N lean=N log=PATH`.
Each question that failed adds a line `failed: [type] post N mode=M error=...` (redacted, cut short), so the cause is in
the job log even where the run-log artifact cannot be downloaded.
Without `--print-details`, each warning adds a line `warning: [type] post N ...`: web research that fell back to
Tavily, a lead-forecaster review that failed (the panel's answer stands), a blocked site cited by web research.
