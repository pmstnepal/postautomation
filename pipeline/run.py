"""CLI: python -m pipeline.run --profile X [--set k=v] [--stage N] [--run-id ID] [--dry-run] [--force]

Exit codes: 0 ok, 1 usage/input error (e.g. a required earlier stage file is missing), 2 budget exceeded or
outside the experiment window.

Stages: 1 scout, 2 gather, 3 write+verify, 4 media, 5 publish. Each stage writes runs/<run_id>/<name>.json and is
skipped on re-run if its output exists (use --force or --stage N to redo it).
"""
import argparse
import json
import logging
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

from . import config as cfgmod
from . import media, publisher, source_gatherer, trend_scout, verifier
from .common import CredentialsError, RunContext, poster_credentials, youtube_key
from .llm import BudgetExceeded, LLM

log = logging.getLogger("pipeline")
ROOT = Path(__file__).resolve().parent.parent
STAGES = {1: "scout", 2: "gather", 3: "write", 4: "media", 5: "publish"}
REQUIRES = {2: ["scout"], 3: ["gather"], 4: ["write"], 5: ["write", "media"]}
EXIT_OK, EXIT_INPUT, EXIT_BLOCKED = 0, 1, 2


class StageInputError(RuntimeError):
    pass


def check_inputs(ctx, n: int) -> None:
    """Friendly error when a stage's input file is missing or unreadable."""
    for need in REQUIRES.get(n, []):
        try:
            ctx.read(need)
        except FileNotFoundError:
            raise StageInputError(f"stage {n} ({STAGES[n]}) needs {need}.json, which is missing in {ctx.run_dir}; "
                                  f"run stage {n - 1} first (or omit --stage)")
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise StageInputError(f"{need}.json in {ctx.run_dir} is corrupt ({e}); re-run its stage with "
                                  f"--stage {[k for k, v in STAGES.items() if v == need][0]} --force")


def backup_stage(ctx, name: str) -> None:
    """Keep the previous stage output as <name>.json.bak instead of deleting it."""
    p = ctx.stage_path(name)
    if p.exists():
        bak = p.with_name(p.name + ".bak")
        os.replace(p, bak)
        log.info("moved %s to %s", p.name, bak.name)


def write_summary(ctx, llm, exit_code: int, target: Optional[str] = None) -> None:
    """runs/<id>/summary.json: target, spend, posted articles, image source per article, resolve stats, failures."""
    def load(name):
        try:
            return ctx.read(name)
        except (FileNotFoundError, json.JSONDecodeError):
            return {}
    scout, gather, write = load("scout"), load("gather"), load("write")
    media_items, publish = load("media").get("items", []), load("publish")
    images = [{"topic": m.get("topic"), "image_source": m.get("image_source", "none")} for m in media_items]
    doc = {"run_id": ctx.run_id, "target": target, "exit_code": exit_code, "dry_run": ctx.dry_run,
           "spent_usd": round(llm.spent, 6),
           "posted": [{"id": r.get("id"), "slug": r.get("slug"), "status": r.get("status")}
                      for r in publish.get("results", []) if r.get("result") == "posted"],
           "images": images, "image_pending": sum(1 for i in images if i["image_source"] == "image_pending"),
           "resolve_stats": gather.get("resolve_stats"),
           "fetch_errors": (scout.get("fetch_errors") or []) + [e["error"] for e in gather.get("fetch_errors", [])],
           "topics_scouted": len(scout.get("topics", [])), "topics_gathered": len(gather.get("topics", [])),
           "articles_written": len(write.get("articles", [])), "write_failures": write.get("failures", [])}
    (ctx.run_dir / "summary.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    log.info("summary: %s", {k: v for k, v in doc.items() if k != "fetch_errors"})


def build_api(cfg, target: str, env=None):
    """Log in as the newsdesk poster bot on the chosen target. Non-secret settings come from cfg['api'][target];
    the username/password come from the credentials file. Only the file path and username are ever logged."""
    from api_integration.cognito_client import CognitoClient
    from api_integration.pmst_api import PMSTAPIClient
    t = cfgmod.api_target(cfg, target)
    try:
        path, username, password = poster_credentials(env)
    except CredentialsError as e:
        raise SystemExit(str(e))
    log.info("API target=%s base_url=%s credentials file=%s user=%s", target, t["base_url"], path, username)
    cog = CognitoClient(t["cognito_pool_id"], t["cognito_client_id"], region=t["region"],
                        endpoint_url=t.get("cognito_endpoint"), use_env_secret=False)
    if not cog.authenticate(username, password):
        raise SystemExit(f"Cognito authentication failed for user {username} (target {target})")
    return PMSTAPIClient(t["base_url"], cog)


def in_experiment_window(cfg, today: Optional[date] = None) -> bool:
    today = today or datetime.now(timezone.utc).date()
    start, end = cfg.get("experiment_start"), cfg.get("experiment_end")
    if start and today < date.fromisoformat(str(start)):
        return False
    if end and today > date.fromisoformat(str(end)):
        return False
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="pipeline.run")
    ap.add_argument("--profile")
    ap.add_argument("--set", dest="sets", action="append", default=[], metavar="KEY=VALUE")
    ap.add_argument("--stage", type=int, choices=sorted(STAGES), help="run only this stage (forced)")
    ap.add_argument("--run-id")
    ap.add_argument("--dry-run", action="store_true", help="force dry_run=true")
    ap.add_argument("--force", action="store_true", help="re-run stages even if output exists")
    ap.add_argument("--target", choices=["local", "prod"], default="local",
                    help="API target from config api.<name> (default local; prod needs the newsdesk credentials file)")
    ap.add_argument("--max-posts", type=int, metavar="N", help="override max_articles_per_run (first live test: 1)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # No .env loading on the pipeline path: a repo file must not be able to change safety settings.

    if not publisher.automation_enabled():
        log.warning("AUTOMATION_ENABLED is false; exiting")
        return EXIT_OK

    overrides = cfgmod.parse_overrides(args.sets)
    if args.dry_run:
        overrides["dry_run"] = True
    if args.max_posts is not None:
        if args.max_posts < 1:
            ap.error("--max-posts must be >= 1")
        overrides["max_articles_per_run"] = args.max_posts
    cfg = cfgmod.load_config(args.profile, overrides)
    if not in_experiment_window(cfg):
        log.error("Outside experiment window (%s..%s, today %s UTC); refusing to run. Update the profile or pass "
                  "--set experiment_start=... --set experiment_end=...", cfg["experiment_start"],
                  cfg["experiment_end"], datetime.now(timezone.utc).date())
        return EXIT_BLOCKED

    run_id = args.run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = ROOT / "runs" / run_id
    cfgmod.write_resolved(cfg, run_dir, args.profile, overrides)
    llm = LLM(cfg, usage_path=run_dir / "usage.json")
    ctx = RunContext(run_id, cfg, ROOT, llm=llm)
    log.info("run %s target=%s dry_run=%s approval_mode=%s max_posts=%s", run_id, args.target, ctx.dry_run,
             cfg["approval_mode"], cfg["max_articles_per_run"])
    target_cfg = cfgmod.api_target(cfg, args.target)

    api_cache = []

    def get_api():  # one login per run, shared by the media and publish stages
        if not api_cache:
            api_cache.append(build_api(cfg, args.target))
        return api_cache[0]

    todo = [args.stage] if args.stage else sorted(STAGES)
    code = EXIT_OK
    try:
        for n in todo:
            name = STAGES[n]
            check_inputs(ctx, n)
            if ctx.has(name) and not args.force and not args.stage and n != 3:
                log.info("stage %d (%s) already done; skipping", n, name)
                continue
            log.info("stage %d: %s", n, name)
            if n == 1:
                trend_scout.run(ctx, youtube_key() if cfg["youtube"]["enabled"] else None)
            elif n == 2:
                source_gatherer.run(ctx)
            elif n == 3:
                if args.force or args.stage == 3:
                    backup_stage(ctx, "write")
                verifier.run(ctx)  # per-topic resumable
            elif n == 4:
                media.run(ctx, None if ctx.dry_run else get_api(), target_cfg.get("media_cdn"))
            elif n == 5:
                publisher.run(ctx, None if ctx.dry_run else get_api())
    except BudgetExceeded as e:
        log.error("ABORT: %s", e)
        code = EXIT_BLOCKED
    except StageInputError as e:
        log.error("%s", e)
        code = EXIT_INPUT
    write_summary(ctx, llm, code, args.target)
    log.info("done; artifacts in %s (spent ~$%.4f)", run_dir, llm.spent)
    return code


if __name__ == "__main__":
    sys.exit(main())
