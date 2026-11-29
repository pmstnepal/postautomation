# postautomation

## News pipeline (v2)

Stages: scout -> gather -> write+verify -> media -> publish. Design and status: `docs/plan-automation.md`.

    python -m pipeline.run --profile test --dry-run
    python -m pipeline.run --profile diaspora-us-2026w --set max_articles_per_run=2 --set dry_run=false
    python -m pipeline.run --run-id <id> --stage 3 --force     # redo one stage of an existing run

Exit codes: `0` ok, `1` input error (e.g. missing earlier stage file), `2` budget exceeded or run outside the profile's
`experiment_start..experiment_end` window (logged as an error, never a silent 0). `--stage 3` / `--force` moves
`write.json` to `write.json.bak`. Each run also writes `runs/<run_id>/summary.json` (spend, Google News link-resolution
counts, fetch errors, per-topic write failures).

The `test` profile never posts: it forces `dry_run: true` (previews only) and caps spend at $0.25. The poster only ever
sends `status: pending`; `approval_mode: auto` logs a warning and still sends `pending` (auto-publish belongs to the
future reviewer). `--set` accepts comma-separated strings for list keys (`--set regions=US,NP`); unknown keys error.

Config layers (later wins): `config/campaign.yaml` -> `profiles/<name>.yaml` -> `PMST_<KEY>` env -> `--set k=v`.
Each run writes `runs/<run_id>/{config,scout,gather,write,media,publish,usage}.json` and, in dry-run,
`preview_<slug>.html`. Defaults are safe: `dry_run: true`, `approval_mode: manual` (articles are POSTed as `pending`).
Env: `ANTHROPIC_API_KEY`, `YOUTUBE_API_KEY`, `COGNITO_*`, `API_BASE_URL`, `AUTOMATION_ENABLED` (kill switch),
`MAX_POSTS_PER_RUN`. Tests: `python -m pytest tests`.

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
