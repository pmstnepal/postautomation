"""Auto-chained review after live posts, the three owner buckets and the rolling awaiting_owner.json (offline)."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, review as rv, run as runmod, shortfall  # noqa: E402
from pipeline.common import RunContext  # noqa: E402
from pipeline.llm import BudgetExceeded  # noqa: E402
from tests import test_reviewer as tr  # noqa: E402
from tests.test_reviewer import patch_sources  # noqa: E402,F401  (fake source extraction for the reviewer)


@pytest.fixture(autouse=True)
def _fake_sources(patch_sources):
    yield


def cfg(**o):
    return cfgmod.load_config(None, o, env={})


def args(no_review=False, target="prod"):
    return SimpleNamespace(no_review=no_review, target=target)


def live_ctx(tmp_path, ids=("a1", "a2"), dry=False, **cfg_over):
    ctx = RunContext("run1", cfg(dry_run=dry, **cfg_over), tmp_path)
    ctx.write("publish", {"results": [{"topic": f"T{i}", "result": "posted", "id": i, "slug": f"s-{i}"} for i in ids]
                          + [{"topic": "X", "result": "refused"}]})
    return ctx


# ---- chain switch ------------------------------------------------------------------------------------------------------------

def test_chain_runs_for_exactly_the_posted_ids_on_live_runs(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(runmod, "review_chain", lambda c, target, ids, run_id: seen.update(t=target, ids=ids, r=run_id) or
                        {"chained": True, "run_id": run_id, "published": ["s-a1"], "awaiting_owner": [], "not_recommended": []})
    ctx = live_ctx(tmp_path)
    out = runmod.maybe_chain_review(ctx, ctx.cfg, args(), 0)
    assert out["chained"] is True and seen == {"t": "prod", "ids": ["a1", "a2"], "r": "run1"}


def test_dry_run_never_chains(tmp_path, monkeypatch):
    monkeypatch.setattr(runmod, "review_chain", lambda *a: pytest.fail("must not chain"))
    ctx = live_ctx(tmp_path, dry=True)
    assert runmod.maybe_chain_review(ctx, ctx.cfg, args(), 0) == {"chained": False, "reason": "dry run"}


def test_no_review_flag_config_switch_and_nothing_posted(tmp_path, monkeypatch):
    monkeypatch.setattr(runmod, "review_chain", lambda *a: pytest.fail("must not chain"))
    ctx = live_ctx(tmp_path)
    assert runmod.maybe_chain_review(ctx, ctx.cfg, args(no_review=True), 0)["reason"] == "--no-review"
    off = live_ctx(tmp_path, auto_review_after_post=False)
    assert "auto_review_after_post" in runmod.maybe_chain_review(off, off.cfg, args(), 0)["reason"]
    none = live_ctx(tmp_path, ids=())
    assert runmod.maybe_chain_review(none, none.cfg, args(), 0)["reason"] == "nothing was posted"


def test_no_review_flag_is_parsed():
    import argparse
    src = (ROOT / "pipeline" / "run.py").read_text(encoding="utf-8")
    assert '"--no-review"' in src and cfg()["auto_review_after_post"] is True


def test_lock_busy_is_recorded_as_deferred(tmp_path, monkeypatch):
    monkeypatch.setattr(rv, "ROOT", tmp_path)
    monkeypatch.setattr(rv, "LLM", lambda *a, **k: SimpleNamespace(spent=0.0))
    monkeypatch.setattr(rv, "build_reviewer_api", lambda *a, **k: object())

    def busy(self):
        raise rv.ReviewLocked("another review is running")
    monkeypatch.setattr(rv.ReviewLock, "acquire", busy)
    out = rv.chain(cfg(), "local", ["a1"], "rid")
    assert out["deferred"] is True and "deferred" in out["note"]
    ctx = live_ctx(tmp_path)
    doc_line = shortfall.outcome_line(2, out)
    assert doc_line.startswith("posted 2: review deferred")


def _now_minus(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).replace(tzinfo=None).isoformat()


@pytest.fixture
def offline(monkeypatch, tmp_path):
    monkeypatch.setattr(rv, "ROOT", tmp_path)
    monkeypatch.setattr(rv.source_gatherer, "fetch_html", lambda u: (u, "<html/>"))
    monkeypatch.setattr(rv.freshness, "search_site", lambda b, q: [])
    return tmp_path


def test_chain_reviews_only_given_ids_and_buckets_results(offline, monkeypatch):
    clean = tr.bot_article("a1", slug="clean-a1", createdAt=_now_minus(3))
    other = tr.bot_article("zz", slug="other-zz", createdAt=_now_minus(3))
    api = tr.FakeApi([clean, other])
    monkeypatch.setattr(rv, "build_reviewer_api", lambda *a, **k: api)
    llm = tr.bot_llm(*tr.ALL_OK)
    monkeypatch.setattr(rv, "LLM", lambda *a, **k: llm)
    out = rv.chain(cfg(), "local", ["a1"], "rid")
    assert out["chained"] is True and out["published"] == ["clean-a1"]
    assert api.arts["a1"]["status"] == "published" and api.arts["zz"]["status"] == "pending"   # other posts untouched


# ---- buckets -----------------------------------------------------------------------------------------------------------------------

def G(name, ok=False, fixable=False, detail="d"):
    return {"name": name, "ok": ok, "fixable": fixable, "detail": detail, "warn": False}


def rep(decision="hold", gates=(), kind="bot", **kw):
    return dict({"decision": decision, "decision_reason": "reason", "gates": list(gates), "author_type": kind, "model": {}}, **kw)


ENV = SimpleNamespace()


@pytest.mark.parametrize("r,bucket", [
    (rep("publish", published=True), "published"),
    (rep("fix_then_publish", published=True, fixes=[1]), "published"),
    (rep(gates=[G("never_auto_topic", detail="deaths")]), "awaiting_owner"),
    (rep(gates=[G("never_auto_keywords"), G("never_auto_topic")]), "awaiting_owner"),
    (rep(gates=[G("never_auto_topic"), G("dates")]), "not_recommended"),
    (rep(gates=[G("dates")]), "not_recommended"),
    (rep(gates=[G("facts")]), "not_recommended"),
    (rep(gates=[G("sources_footer")]), "not_recommended"),
    (rep(gates=[G("freshness", detail="DUPLICATE")]), "not_recommended"),
    (rep(gates=[G("claims")], model={"claims": [{"sentence": "x", "verdict": "contradicted"}]}), "not_recommended"),
    (rep("publish", deferred=True), "awaiting_owner"),                       # daily cap / age deferral
    (rep(gates=[G("sources", ok=True), G("claims", fixable=True)],
         model={"claims": [{"sentence": "a", "verdict": "supported"}] * 5 + [{"sentence": "b", "verdict": "unsupported"}]}),
     "awaiting_owner"),                                                       # partial corroboration, sources still meet min
    (rep(gates=[G("sources", ok=True), G("claims", fixable=True)],
         model={"claims": [{"sentence": "a", "verdict": "supported"}, {"sentence": "b", "verdict": "unsupported"},
                           {"sentence": "c", "verdict": "unsupported"}]}), "not_recommended"),
    (rep(), "awaiting_owner"),                                                # technical stop, no failed gate
    (rep("flag_for_author", kind="human"), "flagged_for_author"),
    (rep(kind="human", gates=[G("never_auto_topic")]), "awaiting_owner"),
    (rep(kind="human", gates=[G("claims")]), "hold"),
    (rep("publish", kind="human", published=True), "published"),
])
def test_bucket_mapping(r, bucket):
    got, reason = rv.bucket_for(ENV, r)
    assert got == bucket and reason


def test_owner_reasons_say_what_to_check():
    assert "Check:" in rv.bucket_for(ENV, rep(gates=[G("never_auto_topic", detail="deaths")]))[1]
    assert "delete it" in rv.bucket_for(ENV, rep(gates=[G("dates", detail="wrong")]))[1]


def test_review_article_sets_bucket_end_to_end(offline):
    cfg_ = cfgmod.load_config(None, {})
    cfg_["review"]["min_age_minutes"] = 0
    env, api = tr.make_env(cfg_, offline, [tr.bot_article("p1", slug="pol-p1", createdAt=tr.ago(3))],
                           tr.bot_llm(*tr.ALL_OK, topic="politics"), enforce=True)
    r = rv.review_article(env, "p1")
    assert r["bucket"] == "awaiting_owner" and "sensitive topic" in r["owner_reason"].lower() and not api.ops("PATCH")
    env2, api2 = tr.make_env(cfg_, offline, [tr.bot_article("c1", slug="ok-c1", createdAt=tr.ago(3))],
                             tr.bot_llm("supported", "supported_other_source", "supported", "contradicted"), enforce=True)
    r2 = rv.review_article(env2, "c1")
    assert r2["bucket"] == "not_recommended" and "contradicted" in r2["owner_reason"] and not api2.ops("PATCH")


# ---- awaiting_owner.json ------------------------------------------------------------------------------------------------------------

def test_awaiting_owner_file_is_written_and_pruned(offline):
    cfg_ = cfgmod.load_config(None, {})
    cfg_["review"]["min_age_minutes"] = 0
    a1 = tr.bot_article("a1", slug="pol-a1", createdAt=tr.ago(3))
    env, api = tr.make_env(cfg_, offline, [a1], tr.bot_llm(*tr.ALL_OK, topic="politics"), enforce=True)
    rv.run_review(env, ["a1"], 48, 5, "local", offline / "runs" / "review_r1", True)
    data = json.loads((offline / "runs" / "awaiting_owner.json").read_text())
    assert [d["id"] for d in data] == ["a1"] and data[0]["bucket"] == "awaiting_owner" and data[0]["reason"]
    assert data[0]["slug"] == "pol-a1" and data[0]["review_run_id"] == "t1" and data[0]["title"]
    # next review run: a1 was approved on the site meanwhile -> pruned; a new clean post is published and not listed
    a1p = dict(a1, status="published")
    b1 = tr.bot_article("b1", slug="ok-b1", createdAt=tr.ago(3))
    env2, api2 = tr.make_env(cfg_, offline, [a1p, b1], tr.bot_llm(*tr.ALL_OK), enforce=True)
    rv.run_review(env2, ["b1"], 48, 5, "local", offline / "runs" / "review_r2", True)
    assert json.loads((offline / "runs" / "awaiting_owner.json").read_text()) == []


def test_still_pending_items_stay_and_not_recommended_is_listed(offline):
    cfg_ = cfgmod.load_config(None, {})
    cfg_["review"]["min_age_minutes"] = 0
    a1 = tr.bot_article("a1", slug="pol-a1", createdAt=tr.ago(3))
    env, _ = tr.make_env(cfg_, offline, [a1], tr.bot_llm(*tr.ALL_OK, topic="politics"), enforce=True)
    rv.run_review(env, ["a1"], 48, 5, "local", offline / "runs" / "review_r1", True)
    c1 = tr.bot_article("c1", slug="bad-c1", createdAt=tr.ago(3))
    env2, _ = tr.make_env(cfg_, offline, [a1, c1], tr.bot_llm("supported", "supported", "supported", "contradicted"), enforce=True)
    rv.run_review(env2, ["c1"], 48, 5, "local", offline / "runs" / "review_r2", True)
    data = {d["id"]: d["bucket"] for d in json.loads((offline / "runs" / "awaiting_owner.json").read_text())}
    assert data == {"a1": "awaiting_owner", "c1": "not_recommended"}


# ---- summary ---------------------------------------------------------------------------------------------------------------------------

def test_summary_review_block_and_outcome_wording(tmp_path):
    ctx = live_ctx(tmp_path, ids=("a1", "a2"))
    block = {"chained": True, "run_id": "run1", "published": ["s-a1"],
             "awaiting_owner": [{"slug": "s-a2", "reason": "sensitive topic (deaths signal). Check: the facts"}],
             "not_recommended": []}

    class L:
        spent = 0.0
    runmod.write_summary(ctx, L(), 0, "prod", [], None, None, block)
    doc = json.loads((ctx.run_dir / "summary.json").read_text())
    assert doc["review"] == block
    assert doc["outcome"] == "posted 2: 1 published, 1 waiting for your approval - sensitive topic (deaths signal)"
    assert shortfall.outcome_line(1, {"chained": False, "reason": "--no-review"}).startswith("posted 1: waiting for review")


# ---- review-of-review fixes -------------------------------------------------------------------------------------------------------

def test_sensitive_reason_always_leads():
    r = rep(gates=[G("never_auto_topic", detail="topic_class=deaths"), G("dates", detail="wrong date")])
    b, why = rv.bucket_for(ENV, r)
    assert b == "not_recommended" and why.startswith("Sensitive topic (topic_class=deaths) - needs your approval; also: failed dates")
    r = rep(gates=[G("never_auto_topic", detail="topic_class=deaths"), G("sources", ok=True), G("claims", fixable=True)],
            model={"claims": [{"sentence": "a", "verdict": "supported"}] * 5 + [{"sentence": "b", "verdict": "unsupported"}]})
    b, why = rv.bucket_for(ENV, r)
    assert b == "awaiting_owner" and why.startswith("Sensitive topic (topic_class=deaths) - needs your approval")
    h = rv.bucket_for(ENV, rep(kind="human", gates=[G("never_auto_keywords", detail="death signal")]))
    assert h[0] == "awaiting_owner" and h[1].startswith("Sensitive topic (death signal)")


@pytest.mark.parametrize("gate", ["copying", "image_credit"])
def test_copying_and_image_credit_are_hard(gate):
    b, why = rv.bucket_for(ENV, rep(gates=[G(gate)]))
    assert b == "not_recommended" and "delete it" in why


def test_recorded_holds_do_not_promise_a_re_review():
    b, why = rv.bucket_for(ENV, rep(record=True))                    # recorded in review_history: once-only
    assert b == "awaiting_owner" and "will not be re-reviewed" in why and "retried" not in why
    b, why = rv.bucket_for(ENV, rep(write_attempted=True, decision_reason="PUT failed (HTTP 500)"))
    assert "will not be re-reviewed" in why
    b, why = rv.bucket_for(ENV, rep("publish", deferred=True, record=False))
    assert b == "awaiting_owner" and "retried" in why and "will not" not in why


def test_chain_error_after_a_publish_reports_what_was_published(offline, monkeypatch):
    art = tr.bot_article("a1", slug="clean-a1", createdAt=_now_minus(3))
    api = tr.FakeApi([art, tr.bot_article("a2", slug="second-a2", createdAt=_now_minus(3))])
    monkeypatch.setattr(rv, "build_reviewer_api", lambda *a, **k: api)
    monkeypatch.setattr(rv, "LLM", lambda *a, **k: SimpleNamespace(spent=0.0))

    def boom(env, ids, *a, **k):
        api.arts["a1"]["status"] = "published"      # the review published a1, then blew up
        raise RuntimeError("disk full")
    monkeypatch.setattr(rv, "run_review", boom)
    out = rv.chain(cfg(), "local", ["a1", "a2"], "rid")
    assert out["published"] == ["clean-a1"] and out["deferred"] is False and "disk full" in out["error"]
    assert "published" in shortfall.outcome_line(2, out) and "review error" in shortfall.outcome_line(2, out)
    out2 = rv.chain(cfg(), "local", ["a2"], "rid2")          # nothing published: honest "deferred, stays pending"
    assert out2["deferred"] is True and not out2["published"]


def test_fetch_settings_are_clamped():
    from pipeline import source_gatherer as sg
    sg.configure_fetch({"fetch_max_retries": 99, "fetch_retry_backoff_s": [-5, 500]})
    assert sg.FETCH_CFG["retries"] == 3 and sg.FETCH_CFG["backoff"] == (0.0, 10.0)
    sg.configure_fetch({"fetch_max_retries": -4})
    assert sg.FETCH_CFG["retries"] == 0
    sg.configure_fetch(cfg())


@pytest.mark.parametrize("fit", [None, "high", True, "0.9"])
def test_missing_or_non_numeric_category_fit_is_excluded(fit):
    from pipeline import trend_scout
    t = {"topic": "T", "search_query": "q", "focus_keyword": "k", "tags": [], "category": "sports", "score": 5,
         "youtube_video_id": None, "reason": "r"}
    if fit is not None:
        t["category_fit"] = fit
    class L:
        def call_tool(self, *a, **k):
            return {"topics": [t]}
    excluded = []
    assert trend_scout.score_candidates(L(), cfg(), [{"source": "s", "text": "x"}], excluded) == []
    assert excluded and excluded[0]["category_fit"] == 0.0


# ---- API tag round trip (live run 20261207T125615Z: "1 tag(s) dropped by cleaning") --------------------------------------------------

TAGS_SENT = ["Nepal floods", "Kathmandu", "Gokarna", "Rasuwa", "Bhotekoshi", "Pashupati", "Nepali diaspora"]


def test_api_duplicate_stored_tag_is_not_an_seo_failure_but_is_recorded(offline):
    cfg_ = cfgmod.load_config(None, {})
    cfg_["review"]["min_age_minutes"] = 0
    # the API returns the STORED rows: two legacy rows for the same name come back as "Nepal floods" and "nepal  FLOODS"
    api_tags = TAGS_SENT + ["nepal  FLOODS"]
    art = tr.bot_article("t1", slug="tags-t1", createdAt=tr.ago(3), tags=api_tags)
    env, api = tr.make_env(cfg_, offline, [art], tr.bot_llm(*tr.ALL_OK), enforce=True)
    r = rv.review_article(env, "t1")
    seo = [g for g in r["gates"] if g["name"] == "seo"][0]
    assert seo["ok"], seo["detail"]
    assert r["tags_raw"] == api_tags and r["tags_clean"] == TAGS_SENT and "duplicate/unsafe" in r["tags_note"]
    assert r["decision"] in ("publish", "fix_then_publish")


def test_too_few_usable_api_tags_still_fail_and_objects_are_accepted(offline):
    cfg_ = cfgmod.load_config(None, {})
    few = tr.bot_article("t2", slug="few-t2", createdAt=tr.ago(3), tags=["Nepal", "nepal", "NEPAL", "Kathmandu", "Dallas"])
    env, _ = tr.make_env(cfg_, offline, [few], tr.bot_llm(*tr.ALL_OK), enforce=False)
    assert "need 5-8 tags" in [g for g in rv.deterministic_gates(env, few, "bot") if g["name"] == "seo"][0]["detail"]
    objs = dict(few, tags=[{"id": i, "name": n} for i, n in enumerate(TAGS_SENT)])
    assert rv.seo_payload(objs)["tags"] == TAGS_SENT and rv.api_tags(objs) == TAGS_SENT


def test_seo_fix_cleans_model_tag_candidates_instead_of_refusing(offline):
    cfg_ = cfgmod.load_config(None, {})
    art = tr.bot_article("t3", slug="fix-t3", createdAt=tr.ago(3), seoTitle="x" * 90, tags=["a1", "b2", "c3", "d4", "e5"])
    fix = dict(tr.GOOD_SEO_FIX, seo_title="Kathmandu quake news", focus_keyword="Kathmandu quake",
               seo_description=tr.GOOD_SEO["description"],
               tags=["Kathmandu", "kathmandu", "Nepal earthquake", "rescue teams", "Kathmandu Valley", "Nepal government"])
    env, _ = tr.make_env(cfg_, offline, [art], tr.FakeLLM(review_seo_fix=fix), enforce=False)
    out, notes = rv.propose_seo_fix(env, art, "bot", "seo: seoTitle must be 1-60 chars (got 90)")
    assert out and out["fields"]["tags"] == ["Kathmandu", "Nepal earthquake", "rescue teams", "Kathmandu Valley", "Nepal government"]
    short = dict(fix, tags=["Kathmandu", "kathmandu", "Nepal", "nepal"])      # only 2 usable: never padded
    env2, _ = tr.make_env(cfg_, offline, [art], tr.FakeLLM(review_seo_fix=short), enforce=False)
    out2, notes2 = rv.propose_seo_fix(env2, art, "bot", "seo: x")
    assert out2 is None and "need 5-8 tags" in " ".join(notes2)


def test_publisher_records_tag_drift_between_sent_and_stored(tmp_path, monkeypatch):
    from pipeline import publisher
    from tests.test_pipeline import SOURCES
    from tests.seo_fixture import GOOD_SEO
    c = cfgmod.load_config(None, {"dry_run": False}, env={})
    ctx = RunContext("tg", c, tmp_path, dry_run=False)
    srcs = [dict(SOURCES[0], text="Hello World. Kathmandu quake."), SOURCES[1]]
    art = {"topic": {"topic": "T", "category": "news", "sources": srcs},
           "draft": {"title": "Hello World", "excerpt": "Kathmandu quake", "html": "<p>Kathmandu quake.</p>", "problems": [],
                     "seo": dict(GOOD_SEO), "tags": list(GOOD_SEO["keywords"])},
           "verification": {"quality_score": 99, "claims_verified": True, "flags": []}}
    ctx.write("write", {"articles": [art]})
    ctx.write("freshness", {"decisions": {"T": {"verdict": "NEW"}}})
    ctx.write("media", {"items": []})
    stored = list(GOOD_SEO["keywords"][:4]) + ["kathmandu"]           # one sent tag came back as a different legacy row

    class Api:
        def get_article_by_slug_quiet(self, slug):
            return None
    monkeypatch.setattr(publisher, "post_article", lambda api, payload: {"id": 7, "tags": stored})
    out = publisher.publish_all(ctx, Api(), env={})
    r = out["results"][0]
    assert r["result"] == "posted" and r["tag_drift"]["missing"] and r["tag_drift"]["api"] == stored
