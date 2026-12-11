"""CLI: python -m pipeline.run --profile X [--set k=v] [--stage N] [--run-id ID] [--dry-run] [--force]

Exit codes: 0 ok, 1 usage/input error (e.g. a required earlier stage file is missing or invalid), 2 budget exceeded
or outside the experiment window.

The mandatory flow (pipeline/flow.py): 1 scout, 2 gather, 3 freshness, 4 write, 5 verify, 6 media, 7 publish. Every
stage runs in order; --stage N resumes at N only if stages 1..N-1 left valid files. Each stage writes
runs/<run_id>/<name>.json and is skipped on re-run if its output exists (use --force or --stage N to redo it).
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
from . import flow
from . import brief as briefmod
from . import shortfall
from . import freshness, media, publisher, source_gatherer, trend_scout, verifier
from .common import CredentialsError, RunContext, poster_credentials, youtube_key
from .llm import BudgetExceeded, LLM

log = logging.getLogger("pipeline")
ROOT = Path(__file__).resolve().parent.parent
STAGES = dict(enumerate(flow.STAGES, 1))   # {1: "scout", ... 7: "publish"}
EXIT_OK, EXIT_INPUT, EXIT_BLOCKED = 0, 1, 2
StageInputError = flow.FlowError
check_inputs = flow.check_inputs


def backup_stage(ctx, name: str) -> None:
    """Keep the previous stage output as <name>.json.bak instead of deleting it."""
    p = ctx.stage_path(name)
    if p.exists():
        bak = p.with_name(p.name + ".bak")
        os.replace(p, bak)
        log.info("moved %s to %s", p.name, bak.name)


SITE_CATEGORIES = ("entertainment", "nepal-news", "sports")


def resolve_request(categories: Optional[str], per_category: Optional[int], max_posts: Optional[int] = None) -> dict:
    """Validate the dashboard flags -> {categories, per_category, cap}. ValueError on bad input."""
    cats = [c.strip() for c in (categories or ",".join(SITE_CATEGORIES)).split(",") if c.strip()]
    bad = [c for c in cats if c not in SITE_CATEGORIES]
    if bad or not cats:
        raise ValueError(f"--categories: unknown {bad or 'empty'}; allowed: {', '.join(SITE_CATEGORIES)}")
    cats = list(dict.fromkeys(cats))
    n = 1 if per_category is None else per_category
    if not 1 <= n <= 5:
        raise ValueError("--per-category must be between 1 and 5")
    cap = len(cats) * n
    if max_posts is not None:
        cap = min(cap, max_posts)
    return {"categories": cats, "per_category": n, "cap": cap}


MAX_COUNT_PER_CATEGORY, MAX_COUNT_TOTAL = 5, 15


def parse_counts(text: str, max_posts: Optional[int] = None) -> dict:
    """--counts 'entertainment=2,nepal-news=1' -> {counts, categories, per_category: None, cap}. ValueError on any
    unknown/malformed/duplicate key, a value outside 1..5, or a total above 15."""
    items = [p.strip() for p in str(text or "").split(",")]
    if not text or any(not p for p in items):
        raise ValueError("--counts: expected category=N[,category=N...] (e.g. entertainment=2,nepal-news=1)")
    counts: dict = {}
    for p in items:
        k, sep, v = p.partition("=")
        k, v = k.strip(), v.strip()
        if not sep or k not in SITE_CATEGORIES:
            raise ValueError(f"--counts: bad entry {p!r}; keys must be one of {', '.join(SITE_CATEGORIES)}")
        if k in counts:
            raise ValueError(f"--counts: duplicate category {k!r}")
        if not (v.isascii() and v.isdigit()) or not 1 <= int(v) <= MAX_COUNT_PER_CATEGORY:
            raise ValueError(f"--counts: {k} must be a whole number 1..{MAX_COUNT_PER_CATEGORY}")
        counts[k] = int(v)
    if sum(counts.values()) > MAX_COUNT_TOTAL:
        raise ValueError(f"--counts: total {sum(counts.values())} is above the limit of {MAX_COUNT_TOTAL}")
    cap = sum(counts.values())
    if max_posts is not None:
        cap = min(cap, max_posts)
    return {"counts": counts, "categories": list(counts), "per_category": None, "cap": cap}


def request_from_legacy(categories, per_category, max_posts=None) -> dict:
    """--categories/--per-category are converted to counts internally (same behaviour as before)."""
    r = resolve_request(categories, per_category, max_posts)
    return dict(r, counts={c: r["per_category"] for c in r["categories"]})


def category_counts(requested, gather, write, publish) -> dict:
    """Per requested category: written / posted / refused (write refusals + publish refusals/gate refusals)."""
    cat_of = {t.get("topic"): t.get("category") for t in gather.get("topics", [])}
    out = {c: {"written": 0, "posted": 0, "refused": 0} for c in requested["categories"]}

    def bump(topic, key):
        c = cat_of.get(topic)
        if c in out:
            out[c][key] += 1
    for a in write.get("articles", []):
        bump((a.get("topic") or {}).get("topic"), "written")
    for r in write.get("refused", []):
        bump(r.get("topic"), "refused")
    for r in publish.get("results", []):
        if r.get("result") == "posted":
            bump(r.get("topic"), "posted")
        elif r.get("result") == "refused":
            bump(r.get("topic"), "refused")
    return out


def review_chain(cfg, target, ids, run_id):   # indirection so tests can stub the reviewer
    from . import review
    return review.chain(cfg, target, ids, run_id)


def maybe_chain_review(ctx, cfg, args, code) -> dict:
    """Flow v3 (owner 2026-12-11): the reviewer ALWAYS runs after a LIVE run, unconditionally (also when nothing was posted and also
    after a failing run, code != 0): this run's posted ids first, then the rest of the pending queue (bot AND real users' posts, same
    single flow). The ONLY exception is a dry run, which never touches prod. No switch, no --no-review."""
    if ctx.dry_run:
        return {"chained": False, "reason": "dry run"}
    try:
        ids = [str(r["id"]) for r in ctx.read("publish").get("results", []) if r.get("result") == "posted" and r.get("id")]
    except (FileNotFoundError, json.JSONDecodeError):
        ids = []
    try:
        return review_chain(cfg, args.target, ids, ctx.run_id)
    except BudgetExceeded as e:
        return {"chained": True, "run_id": ctx.run_id, "deferred": True, "note": f"review stopped: {e}", "published": [],
                "awaiting_owner": [], "not_recommended": []}


def write_summary(ctx, llm, exit_code: int, target: Optional[str] = None, flow_rows=None, requested=None,
                  brief=None, review_block=None) -> None:
    """runs/<id>/summary.json: target, spend, posted articles, image source per article, resolve stats, failures."""
    def load(name):
        try:
            return ctx.read(name)
        except (FileNotFoundError, json.JSONDecodeError):
            return {}
    scout, gather, write = load("scout"), load("gather"), load("write")
    media_items, publish = load("media").get("items", []), load("publish")
    results = {r["topic"]: r for r in publish.get("results", [])}
    images = []
    for item in media_items:
        post = results.get(item["topic"], {})
        images.append({"topic": item["topic"], "image_source": post.get("image_source", item.get("image_source", "none")),
                       "image_origin": item.get("image_origin"), "image_credit": post.get("image_credit", item.get("image_credit")),
                       "reasons": post.get("image_notes", item.get("image_notes") or []), "codex": item.get("codex")})
    doc = {"run_id": ctx.run_id, "target": target, "exit_code": exit_code, "dry_run": ctx.dry_run,
           "spent_usd": round(llm.spent, 6),
           "posted": [{"id": r.get("id"), "slug": r.get("slug"), "status": r.get("status"),
                       "image_notes": r.get("image_notes", [])}
                      for r in publish.get("results", []) if r.get("result") == "posted"],
           "images": images, "image_pending": sum(1 for i in images if i["image_source"] == "image_pending"),
           "resolve_stats": gather.get("resolve_stats"),
           "rejected_domains": gather.get("rejected_domains", {}),
           "decoder": gather.get("decoder"),
           "syndication": gather.get("syndication", {}),
           "flow": flow_rows if flow_rows is not None else [],
           "gate_refusals": publish.get("gate_refusals", []),
           "write_refused": write.get("refused", []),
           "freshness": ({k: v for k, v in load("freshness").items() if k != "decisions"} or None),
           "candidate_counts": scout.get("candidate_counts", {}),
           "fetch_errors": (scout.get("fetch_errors") or []) + [e["error"] for e in gather.get("fetch_errors", [])],
           "topics_scouted": len(scout.get("topics", [])), "topics_gathered": len(gather.get("topics", [])),
           "seo_retry": {k: sum(1 for a in write.get("articles", []) if (a.get("draft") or {}).get("seo_retry", "none") == k)
                         for k in ("none", "fixed", "failed")},
           "articles_written": len(write.get("articles", [])), "write_failures": write.get("failures", [])}
    bm = next((t.get("brief") for t in gather.get("topics", []) if t.get("brief")), None) or         next((t.get("brief") for t in scout.get("topics", []) if t.get("brief")), None) or (briefmod.meta(brief) if brief else None)
    if bm:
        doc.update(brief_id=bm.get("id"), basis=bm.get("basis"), brief_hash=bm.get("hash"), notes_hash=bm.get("notes_hash"),
                   brief_editorial_hash=bm.get("editorial_hash"))
    doc["fact_findings"] = [{"topic": a["topic"]["topic"], "findings": (a.get("verification") or {}).get("fact_findings", []),
                             "removed_unsupported": (a.get("verification") or {}).get("removed_unsupported", [])}
                            for a in write.get("articles", []) if (a.get("verification") or {}).get("fact_findings")
                            or (a.get("verification") or {}).get("removed_unsupported")]
    if requested:
        doc["requested"] = {"counts": requested["counts"], "categories": requested["categories"],
                            "per_category": requested.get("per_category")}
        doc["per_category_counts"] = category_counts(requested, gather, write, publish)
    (ctx.run_dir / "summary.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    doc["fetch_retries"] = gather.get("fetch_retries")
    doc["source_policy_applied"] = {t["topic"]: t.get("source_policy_applied") for t in gather.get("topics", [])
                                    if t.get("source_policy_applied")}
    doc["replacements"] = write.get("replacements", [])
    doc["date_checks"] = {a["topic"]["topic"]: (a.get("verification") or {}).get("date_checks") for a in write.get("articles", [])
                          if (a.get("verification") or {}).get("date_checks")}
    doc["money_checks"] = {a["topic"]["topic"]: (a.get("verification") or {}).get("money_checks") for a in write.get("articles", [])
                           if (a.get("verification") or {}).get("money_checks")}
    doc["machine_translated"] = {t["topic"]: t["machine_translated_sources"] for t in gather.get("topics", [])
                                 if t.get("machine_translated_sources")}
    doc["discovery"] = scout.get("discovery")
    doc["google_news"] = {"scout": scout.get("google_news"), "gather": gather.get("google_news")}
    doc["discovered_via"] = {t["topic"]: t.get("discovered_via") for t in scout.get("topics", []) if t.get("discovered_via")}
    if review_block is not None:
        doc["review"] = review_block
        if doc["posted"]:
            doc["outcome"] = shortfall.outcome_line(len(doc["posted"]), review_block)
    sf = shortfall.build(requested, scout, gather, load("freshness"), write, publish)
    if requested:
        doc["shortfall"] = sf
    if not ctx.dry_run and not doc["posted"]:
        doc["why_nothing_posted"] = shortfall.why_nothing_posted(sf, scout, gather)
    (ctx.run_dir / "summary.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    log.info("summary: %s", {k: v for k, v in doc.items() if k not in ("fetch_errors", "shortfall")})
    if doc.get("why_nothing_posted"):
        log.warning("%s", doc["why_nothing_posted"])
    for line in shortfall.log_lines(sf if requested else {}):
        log.info("%s", line)
    if doc.get("outcome"):
        log.info("%s", doc["outcome"])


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
    ap.add_argument("--stage", type=int, choices=sorted(STAGES),
                    help="run only this stage (forced); 1 scout 2 gather 3 freshness 4 write 5 verify 6 media 7 publish")
    ap.add_argument("--run-id")
    ap.add_argument("--dry-run", action="store_true", help="force dry_run=true")
    ap.add_argument("--force", action="store_true", help="re-run stages even if output exists")
    ap.add_argument("--target", choices=["local", "prod"], default="local",
                    help="API target from config api.<name> (default local; prod needs the newsdesk credentials file)")
    ap.add_argument("--categories", metavar="CSV",
                    help="subset of nepal-news,entertainment,sports; only these categories are scouted and written")
    ap.add_argument("--per-category", type=int, metavar="N", dest="per_category",
                    help="1..5 topics per selected category (cap for the run = categories x N)")
    ap.add_argument("--counts", metavar="CAT=N,...",
                    help="posts per category, e.g. entertainment=2,nepal-news=1,sports=1 (each 1..5, total <= 15); "
                    "exclusive with --categories/--per-category/--brief")
    ap.add_argument("--brief", metavar="BRIEF_ID", help="'My story' mode: build ONE article from briefs/<BRIEF_ID>/ "
                    "(exclusive with --categories/--per-category)")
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
    if args.counts is not None and (args.categories is not None or args.per_category is not None
                                    or args.brief is not None):
        ap.error("--counts cannot be combined with --categories/--per-category/--brief")   # exit 2
    if args.brief is not None and (args.categories is not None or args.per_category is not None):
        ap.error("--brief cannot be combined with --categories/--per-category")   # exit 2
    brief = None
    if args.brief is not None:
        try:
            brief = briefmod.load_brief(ROOT, args.brief)
        except briefmod.BriefError as e:
            log.error("%s", e)
            return EXIT_INPUT
        overrides["max_articles_per_run"] = 1
    requested = None
    if args.counts is not None or args.categories is not None or args.per_category is not None:
        try:
            requested = (parse_counts(args.counts, args.max_posts) if args.counts is not None
                         else request_from_legacy(args.categories, args.per_category, args.max_posts))
        except ValueError as e:
            ap.error(str(e))   # exit 2
        overrides["categories"] = requested["categories"]
        overrides["category_counts"] = requested["counts"]
        overrides["max_articles_per_run"] = requested["cap"]
        overrides["max_candidates"] = max(int(cfgmod.load_config(args.profile)["max_candidates"]),
                                          min(150, 15 * requested["cap"]))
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

    flog = flow.FlowLog()
    start = args.stage or 1
    code = EXIT_OK
    crash = None
    try:
        flow.check_inputs(ctx, start)
        for n in range(1, start):
            flog.mark(STAGES[n], "reused")
        for n in range(start, len(STAGES) + 1):
            name = STAGES[n]
            redo = args.force or args.stage == n
            if redo and name in ("freshness", "write", "verify"):
                backup_stage(ctx, name)
            if ctx.has(name) and not redo and name not in ("write", "verify"):
                log.info("stage %d (%s) already done; skipping", n, name)
                flog.mark(name, "reused")
                continue
            flow.check_inputs(ctx, n)
            log.info("stage %d: %s", n, name)
            flog.begin(name)
            if name == "scout" and brief is not None:
                # the topic is the owner's brief (nothing to scout); the stage still runs and writes scout.json
                ctx.write("scout", {"candidates": [], "topics": [briefmod.scout_topic(brief)], "fetch_errors": [],
                                    "candidate_counts": {"brief": 1}})
            elif name == "scout":
                trend_scout.run(ctx, youtube_key() if cfg["youtube"]["enabled"] else None)
            elif name == "gather":
                source_gatherer.run(ctx)
            elif name == "freshness":
                fapi = None
                if not ctx.dry_run:  # dry runs: history + public search only (no login)
                    try:
                        fapi = get_api()
                    except SystemExit as e:
                        log.warning("freshness: no poster login, using public search only (%s)", e)
                freshness.run(ctx, fapi, target_cfg["base_url"])
            elif name == "write":
                verifier.write_run(ctx)  # per-topic resumable
            elif name == "verify":
                verifier.verify_run(ctx)
            elif name == "media":
                media.run(ctx, None if ctx.dry_run else get_api(), target_cfg.get("media_cdn"),
                          youtube_key() if cfg.get("youtube_embed", True) else None)
            elif name == "publish":
                publisher.run(ctx, None if ctx.dry_run else get_api())
            flog.end(name)
            if args.stage:   # --stage N runs only that stage (its prerequisites were validated above)
                break
    except BudgetExceeded as e:
        log.error("ABORT: %s", e)
        code = EXIT_BLOCKED
    except StageInputError as e:
        log.error("%s", e)
        code = EXIT_INPUT
    except Exception as e:   # uncaught: the review chain and the summary still run, then the error is re-raised
        log.exception("run crashed: %s", type(e).__name__)
        crash, code = e, EXIT_BLOCKED
    review_block = maybe_chain_review(ctx, cfg, args, code)
    write_summary(ctx, llm, code, args.target, flog.rows, requested, brief, review_block)
    log.info("done; artifacts in %s (spent ~$%.4f)", run_dir, llm.spent)
    if crash is not None:
        raise crash
    return code


if __name__ == "__main__":
    sys.exit(main())
