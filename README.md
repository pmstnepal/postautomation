# postautomation

## News pipeline (v2)

### Mandatory step flow (reference: `pipeline/flow.py`)

Every run executes these seven stages, in this order. None can be skipped by config, env or CLI.

1. **scout** - find candidate topics -> `scout.json`
2. **gather** - resolve and fetch allowlisted sources (>= `min_sources` syndication groups) -> `gather.json`
3. **freshness** - NEW / DUPLICATE / FOLLOW_UP per topic -> `freshness.json`
4. **write** - draft articles; refuses topics without a NEW/FOLLOW_UP verdict; runs the publisher's deterministic SEO check on each draft and makes ONE retry call with the failing rule(s) if it fails (`seo_retry: none|fixed|failed` in `write.json` and counts in `summary.json`; a still-failing draft is kept and the publish gate refuses it) -> `write.json`
5. **verify** - fact-check claims and score quality -> `verify.json`
6. **media** - licensed image or title card -> `media.json`
7. **publish** - gated POST as `pending` -> `publish.json`

`--stage N` (1-7) redoes only stage N and requires valid files for stages 1..N-1, otherwise exit 1 with a message.
Publish refuses (listed in `summary.json` `gate_refusals` with the reason) any draft lacking: a freshness verdict
(NEW/FOLLOW_UP), >= `min_sources` syndication groups from allowlisted domains, a passed verifier result, the sources
footer + AI disclosure, status `pending`, or complete SEO (SEO title <= 60, description 120-160, focus keyword in headline/excerpt and first paragraph, 5-8 tags of 2-50 chars, excerpt; deterministic, produced in `write`, checked in `publish`; canonical terms in `config/keyword_map.yaml`). `summary.json` `flow` lists `{stage, status, started, ended}` per stage.
Trust: `config/campaign.yaml` `source_allowlist` (+ profile overrides) is the only trust source; `config/sources.json`
is legacy-scraper selectors only.

Design and status: `docs/plan-automation.md`.

    python -m pipeline.run --profile test --dry-run
    python -m pipeline.run --profile diaspora-us-2026w --set max_articles_per_run=2 --set dry_run=false
    python -m pipeline.run --run-id <id> --stage 3 --force     # redo one stage of an existing run

Exit codes: `0` ok, `1` input error (e.g. missing earlier stage file), `2` budget exceeded or run outside the profile's
`experiment_start..experiment_end` window (logged as an error, never a silent 0). `--stage N` / `--force` moves
the freshness/write/verify file being redone to `*.json.bak`. Each run also writes `runs/<run_id>/summary.json` (spend, Google News link-resolution
counts, fetch errors, per-topic write failures).

The `test` profile never posts: it forces `dry_run: true` (previews only) and caps spend at $0.25. The poster only ever
sends `status: pending`; `approval_mode: auto` logs a warning and still sends `pending` (auto-publish belongs to the
future reviewer). `--set` accepts comma-separated strings for list keys (`--set regions=US,NP`); unknown keys error.

Config layers (later wins): `config/campaign.yaml` -> `profiles/<name>.yaml` -> `PMST_<KEY>` env -> `--set k=v`.
Each run writes `runs/<run_id>/{config,scout,gather,write,media,publish,usage}.json` and, in dry-run,
`preview_<slug>.html`. Defaults are safe: `dry_run: true`, `approval_mode: manual` (articles are POSTed as `pending`).
Env: `AUTOMATION_ENABLED` (kill switch), `MAX_POSTS_PER_RUN`, `--target` (run_pipeline.bat; a persistent PMST_TARGET env var is ignored). Tests: `python -m pytest tests`.

### Targets, credentials and secrets

    python -m pipeline.run --target local --profile test --dry-run          # default target: local
    run_pipeline.bat --target prod --profile diaspora-us-2026w --set dry_run=false --max-posts 1   # first live test

`--target local|prod` selects `api.local` / `api.prod` in `config/campaign.yaml` (non-secret: base URL, Cognito pool and
client ids, region, media CDN). `local` = the docker stack (`http://localhost:8080`, cognito-local on `:9229`).
`--max-posts N` overrides `max_articles_per_run`. Login is Cognito `USER_PASSWORD_AUTH` (no client secret) with the ID token.

**No passwords or API keys are read from env or the repo.** They live in owner-only `KEY=VALUE` files (UTF-8, `#` comments
ok) in `%USERPROFILE%\.pmst\`; the run logs the file path and username only, never values. A missing or incomplete file
stops the run with an error naming the path.

| File (default) | Override env var | Keys |
|---|---|---|
| `newsdesk.env` (poster bot, role user, server forces pending) | `PMST_POSTER_CREDENTIALS_FILE` | `COGNITO_USERNAME`, `COGNITO_PASSWORD` |
| `reviewbot.env` (reviewer, Phase 2, not used yet) | `PMST_REVIEWER_CREDENTIALS_FILE` | `COGNITO_USERNAME`, `COGNITO_PASSWORD` |
| `anthropic.env` | `PMST_ANTHROPIC_KEY_FILE` | `ANTHROPIC_API_KEY` |
| `youtube.env` (optional: absent = YouTube sources skipped) | `PMST_YOUTUBE_KEY_FILE` | `YOUTUBE_API_KEY` |

The owner creates `anthropic.env` and `youtube.env` themselves, one line each, placeholder shown:

    ANTHROPIC_API_KEY=sk-ant-REPLACE_ME
    YOUTUBE_API_KEY=REPLACE_ME

Env vars `ANTHROPIC_API_KEY` / `YOUTUBE_API_KEY` still override the files for development.

### Images (`image_policy: licensed_or_card`)

Order: (a) the source's og:image only if its domain is listed in `image_ok_domains` (default none), credit
`Photo: <Publisher>`; (b) Wikimedia Commons search (PD, CC0, CC BY, CC BY-SA only), credit
`Photo: <Author>, <License>, via Wikimedia Commons` with the file page link; (c) a branded 1200x630 title card
(no credit). Credits are rendered once, in the Sources footer. No AI images, no hotlinking, `featuredImage` is never
sent. The file is uploaded via `POST /media/upload` + presigned PUT; the article gets `imageKey = media/u/<uuid>`
(same mapping as the Angular `rawKeyToMediaKey`) only after `<media_cdn>/media/u/<uuid>/thumb.webp` is live (polled
every 5 s for up to 90 s). If not, the article is posted without an image and recorded as `image_pending` in
`runs/<id>/summary.json` (which also lists target, posted ids/slugs/status, image source per article, cost).

### Scheduling on Windows (Task Scheduler)

Runs `run_pipeline.bat` every 3 hours. All arguments are passed to `pipeline.run` unchanged, so the profile is given
explicitly (`run_pipeline.bat --profile test --set dry_run=false`). Output is appended to
`runs\logs\pipeline_YYYYMMDD.log` and the exit code is Python's. The `test` profile never posts; to create pending
drafts use the campaign profile with `--set dry_run=false`:

    schtasks /Create /TN "PMST News Pipeline" /SC HOURLY /MO 3 /TR "\"D:\pmst-services\postautomation\run_pipeline.bat\" --profile test" /F

Remove with `schtasks /Delete /TN "PMST News Pipeline" /F`. Create the venv first:
`python -m venv .venv-pipeline && .venv-pipeline\Scripts\pip install -r requirements.txt`.

### Python and dependencies

**Supported Python: 3.11 to 3.14** (`googlenewsdecoder` requires >=3.11; the legacy 3.10 target no longer installs). `requirements.txt` is the human-edited source (compatible ranges). `requirements-lock.txt` is the hash-pinned full resolved set generated with `pip-compile --generate-hashes --allow-unsafe requirements.txt`; install reproducibly with `pip install --require-hashes -r requirements-lock.txt`. Regenerate after editing requirements.txt.

### Scheduling

Runs locally via `run_pipeline.bat` + Windows Task Scheduler (see above). No GitHub Actions workflow runs the pipeline; credentials stay local only. `runs/` is never committed.
