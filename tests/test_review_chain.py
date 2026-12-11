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


def test_review_always_chains_on_live_runs_even_with_nothing_posted_or_a_failed_run(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(runmod, "review_chain", lambda c, target, ids, run_id: seen.append(ids) or {"chained": True, "run_id": run_id,
                        "published": [], "awaiting_owner": [], "not_recommended": []})
    none = live_ctx(tmp_path, ids=())
    assert runmod.maybe_chain_review(none, none.cfg, args(), 0)["chained"] is True       # nothing posted: full pending review
    assert runmod.maybe_chain_review(none, none.cfg, args(), 2)["chained"] is True       # failing pipeline run: still reviews
    assert seen == [[], []]


def test_no_review_flag_and_config_switch_are_gone():
    src = (ROOT / "pipeline" / "run.py").read_text(encoding="utf-8")
    assert "--no-review" not in src.replace("no --no-review", "") and "auto_review_after_post" not in cfg()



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


def test_chain_reviews_the_posted_ids_then_the_rest_of_the_pending_queue(offline, monkeypatch):
    """Flow v3 (2026-12-11): this run's ids first, then every other pending post (bot and users) in the same chained review."""
    clean = tr.bot_article("a1", slug="clean-a1", createdAt=_now_minus(3))
    other = tr.bot_article("zz", slug="other-zz", createdAt=_now_minus(3))
    api = tr.FakeApi([clean, other])
    monkeypatch.setattr(rv, "build_reviewer_api", lambda *a, **k: api)
    llm = tr.bot_llm(*tr.ALL_OK, *tr.ALL_OK)
    monkeypatch.setattr(rv, "LLM", lambda *a, **k: llm)
    out = rv.chain(cfg(), "local", ["a1"], "rid")
    assert out["chained"] is True
    seen = set(out["published"]) | {x["slug"] for k in ("awaiting_owner", "not_recommended", "other") for x in out[k]}
    assert seen == {"clean-a1", "other-zz"}                  # both reviewed (the verdict itself is covered elsewhere)


def test_chain_with_no_ids_reviews_the_whole_pending_queue(offline, monkeypatch):
    api = tr.FakeApi([tr.bot_article("zz", slug="other-zz", createdAt=_now_minus(3))])
    monkeypatch.setattr(rv, "build_reviewer_api", lambda *a, **k: api)
    monkeypatch.setattr(rv, "LLM", lambda *a, **k: tr.bot_llm(*tr.ALL_OK))
    out = rv.chain(cfg(), "local", [], "rid2")
    assert out["chained"] is True and (out["published"] or out["awaiting_owner"] or out["not_recommended"] or out["other"])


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
                             tr.bot_llm("contradicted", "supported_other_source", "supported", "supported"), enforce=True)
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
    env2, _ = tr.make_env(cfg_, offline, [a1, c1], tr.bot_llm("contradicted", "supported", "supported", "supported"), enforce=True)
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


@pytest.mark.parametrize("gate", ["copying"])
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


# ---- never-auto BOT posts: full check + fixes, never published ---------------------------------------------------------------------

def _cfg0():
    c = cfgmod.load_config(None, {})
    c["review"]["min_age_minutes"] = 0
    return c


def test_sensitive_bot_post_gets_model_check_and_fixes_but_is_never_published(offline):
    tr.seed_pipeline(offline, "quake-p1")
    art = tr.bot_article("p1", createdAt=tr.ago(3), slug="quake-p1")
    llm = tr.bot_llm("supported", "supported", "unsupported", "supported", topic="deaths")
    env, api = tr.make_env(_cfg0(), offline, [art], llm, enforce=True)
    r = rv.review_article(env, "p1")
    assert "review_bot_claims" in llm.seen                                    # the independent check ran
    assert r["decision"] == "hold" and r["bucket"] == "awaiting_owner" and not r.get("published")
    assert not api.ops("PATCH") and api.arts["p1"]["status"] == "pending"
    put = api.ops("PUT")[0][2]
    assert "500 million dollars" not in put["content"]                         # the usual fix was applied
    assert r["owner_reason"].startswith("Sensitive topic") and "3/4 sentences supported, facts OK" in r["owner_reason"]
    assert "removed unsupported sentence" in r["owner_reason"]
    cs = r["check_summary"]
    assert (cs["supported"], cs["total"]) == (3, 4) and cs["unsupported"] == ["The quake cost 500 million dollars."]
    assert cs["fixes"] == ["removed unsupported sentence"]


def test_sensitive_term_bot_post_is_also_fully_checked(offline):
    art = tr.bot_article("p2", createdAt=tr.ago(3), slug="quake-p2",
                         content=tr.BOT_BODY.replace("Rescue teams searched buildings.", "Two people died.") + tr.FOOTER)
    llm = tr.FakeLLM(review_bot_claims={"claims": [{"sentence": s, "verdict": "supported", "supporting_source_idx": [0], "note": ""}
                                                   for s in ["A strong Kathmandu quake shook the valley on Monday, officials said.",
                                                             "Two people died."]], "topic_class": "none", "flags": []},
                     judge_freshness={})
    env, api = tr.make_env(_cfg0(), offline, [art], llm, enforce=True)
    r = rv.review_article(env, "p2")
    assert "review_bot_claims" in llm.seen and r["decision"] == "hold" and not api.ops("PATCH")
    assert r["bucket"] == "awaiting_owner" and "2/2 sentences supported" in r["owner_reason"]


def test_sensitive_bot_post_with_a_failed_hard_gate_is_not_recommended(offline):
    art = tr.bot_article("p3", createdAt=tr.ago(3), slug="quake-p3")
    llm = tr.bot_llm("contradicted", "supported", "supported", "supported", topic="politics")
    env, api = tr.make_env(_cfg0(), offline, [art], llm, enforce=True)
    r = rv.review_article(env, "p3")
    assert r["bucket"] == "not_recommended" and r["owner_reason"].startswith("Sensitive topic (")
    assert "contradicted" in r["owner_reason"] and not api.ops("PATCH") and not api.ops("PUT")
    nofoot = tr.bot_article("p4", createdAt=tr.ago(3), slug="quake-p4", content=tr.BOT_BODY.replace("Schools", "Two died. Schools"))
    env2, api2 = tr.make_env(_cfg0(), offline, [nofoot], tr.bot_llm(*tr.ALL_OK, topic="deaths"), enforce=True)
    r2 = rv.review_article(env2, "p4")
    assert r2["bucket"] == "not_recommended" and r2["owner_reason"].startswith("Sensitive topic") and not api2.ops("PATCH")


def test_human_never_auto_post_still_short_circuits(offline):
    h = tr.human_article("h9", createdAt=tr.ago(3), content="<p>Police made an arrest after the crime on Saturday.</p>")
    llm = tr.FakeLLM()
    env, api = tr.make_env(_cfg0(), offline, [h], llm, enforce=True)
    r = rv.review_article(env, "h9")
    assert r["decision"] == "hold" and "never_auto" in r["decision_reason"] and llm.seen == []   # no model call
    assert not api.ops("PUT") and not api.ops("PATCH")


def test_sensitive_check_respects_the_budget(offline):
    from pipeline.llm import BudgetExceeded
    art = tr.bot_article("p5", createdAt=tr.ago(3), slug="quake-p5")
    env, _ = tr.make_env(_cfg0(), offline, [art], tr.FakeLLM(review_bot_claims=BudgetExceeded("budget")), enforce=True)
    # the term-free post is sensitive only through the model topic class, so force the term path too
    art["content"] = art["content"].replace("Rescue teams", "Two died. Rescue teams")
    env.api.arts["p5"]["content"] = art["content"]
    with pytest.raises(BudgetExceeded):
        rv.review_article(env, "p5")


def test_awaiting_owner_json_carries_the_check_line(offline):
    tr.seed_pipeline(offline, "quake-p6")
    art = tr.bot_article("p6", createdAt=tr.ago(3), slug="quake-p6")
    env, _ = tr.make_env(_cfg0(), offline, [art], tr.bot_llm("supported", "supported", "supported", "supported", topic="deaths"),
                         enforce=True)
    rv.run_review(env, ["p6"], 48, 5, "local", offline / "runs" / "review_x", True)
    data = json.loads((offline / "runs" / "awaiting_owner.json").read_text())
    assert data[0]["bucket"] == "awaiting_owner" and data[0]["check"] == "4/4 sentences supported, facts OK"
    rj = json.loads((offline / "runs" / "review_x" / "review.json").read_text())["articles"][0]
    assert rj["check_summary"]["total"] == 4 and rj["check_line"] == data[0]["check"]


# ---- a failed/unapplied fix must never read as a pass -------------------------------------------------------------------------------

def _sensitive_with_fix(offline, name):
    tr.seed_pipeline(offline, f"quake-{name}")
    art = tr.bot_article(name, createdAt=tr.ago(3), slug=f"quake-{name}")
    llm = tr.bot_llm("supported", "supported", "unsupported", "supported", topic="deaths")
    return tr.make_env(_cfg0(), offline, [art], llm, enforce=True)


def _no_false_pass(r):
    assert r["bucket"] in ("not_recommended", "awaiting_owner") and r["owner_reason"].startswith("Sensitive topic")
    assert "facts OK" not in r["owner_reason"] and "fixed:" not in r["owner_reason"] and "Independent check" not in r["owner_reason"]


def test_fix_followed_by_failing_gates_is_not_a_pass(offline):
    env, api = _sensitive_with_fix(offline, "f1")
    real_put = api.put_article

    def put_and_break(i, body):
        out = real_put(i, body)
        api.arts[i]["tags"] = ["only", "two"]                                      # a gate (not an invariant) now fails
        return out
    api.put_article = put_and_break
    r = rv.review_article(env, "f1")
    assert "gates failed after fix" in r["decision_reason"] and r["bucket"] == "not_recommended" and not api.ops("PATCH")
    _no_false_pass(r)


def test_post_fix_check_failure_is_not_a_pass(offline):
    env, api = _sensitive_with_fix(offline, "f2")
    real_put = api.put_article

    def put_and_rename(i, body):
        out = real_put(i, body)
        api.arts[i]["title"] = "A completely different headline"
        return out
    api.put_article = put_and_rename
    r = rv.review_article(env, "f2")
    assert "post-fix check failed" in r["decision_reason"] and not api.ops("PATCH")
    _no_false_pass(r)


def test_article_changed_before_the_fix_is_held_not_a_pass(offline):
    env, api = _sensitive_with_fix(offline, "f3")
    api.edit_on_get = 2                                   # a human edits between review and the PUT
    r = rv.review_article(env, "f3")
    assert "article changed" in r["decision_reason"] and not api.ops("PUT") and not api.ops("PATCH")
    assert r["bucket"] == "awaiting_owner" and r["owner_reason"].startswith("Sensitive topic") and "held:" in r["owner_reason"]
    _no_false_pass(r)


def test_a_completed_fix_still_reads_as_a_pass(offline):
    env, api = _sensitive_with_fix(offline, "f4")
    r = rv.review_article(env, "f4")
    assert r["bucket"] == "awaiting_owner" and "Independent check: 3/4 sentences supported, facts OK, fixed:" in r["owner_reason"]


# ---- attribution style (owner rule 2026-12-07) ----------------------------------------------------------------------------------------

def test_prompts_carry_the_attribution_rule():
    from pipeline.llm import load_prompt
    for name in ("writer", "followup"):
        t = load_prompt(name)
        assert "ATTRIBUTION STYLE" in t and "Do NOT name news outlets" in t and "Reports differ on" in t
        assert "own exclusive/original reporting" in t
    assert "according to Reuters" not in load_prompt("writer")
    assert "ATTRIBUTION STYLE" in load_prompt("brief_original") and "no outlet names" in load_prompt("brief_original")
    assert "neutral attribution" in load_prompt("reviewer").lower() and "NOT required" in load_prompt("verifier")


def test_neutral_attribution_passes_verifier_and_gate():
    from pipeline import publisher, source_gatherer as sg, verifier
    from tests.test_flow import article
    from tests.seo_fixture import GOOD_SEO
    c = cfg()
    topic = {"topic": "T", "focus_keyword": "k", "category": "nepal-news",
             "sources": [{"publisher": "Reuters", "url": "https://reuters.com/a", "domain": "reuters.com", "date": None,
                          "text": "Quake killed 12 people in Kathmandu. Officials said rescue continued."},
                         {"publisher": "BBC", "url": "https://bbc.com/b", "domain": "bbc.com", "date": None, "text": "Kathmandu quake."}]}
    draft = {"title": "Kathmandu quake kills 12", "html": "<p>Kathmandu quake news: according to reports, the quake killed 12 people "
             "in Kathmandu, and officials said rescue continued.</p>", "claims": [{"text": "Quake killed 12 people in Kathmandu", "source_idx": 0}],
             "problems": [], "seo": {}}

    class L:
        def call_tool(self, *a, **k):
            return {"claims": [{"index": 0, "verdict": "supported", "supporting_source_idx": [0], "note": "ok"}],
                    "scores": {k_: 90 for k_ in verifier.LENSES}, "flags": [], "new_fact_checks": [], "repeated_fraction": None}
    v = verifier.verify_article(L(), c, topic, draft)
    assert v["claims_verified"] is True and not v["fact_findings"]
    art = article()
    art["topic"]["sources"][0]["text"] = topic["sources"][0]["text"]
    art["draft"]["html"] = draft["html"]
    art["draft"]["excerpt"] = "Kathmandu quake"
    payload = publisher.build_payload(c, art, {}, "pending")
    assert publisher.gate_check(c, art, {"T": {"verdict": "NEW"}}, payload, sg.build_allowlist(c), {}) is None


def test_reviewer_keeps_a_sentence_with_neutral_attribution(offline):
    body = ("<p>A strong Kathmandu quake shook the valley on Monday, according to reports.</p>"
            "<p>Rescue teams searched buildings, officials said. Schools will reopen Friday.</p>")
    art = tr.bot_article("n1", createdAt=tr.ago(3), slug="neutral-n1", content=body + tr.FOOTER)
    sents = ["A strong Kathmandu quake shook the valley on Monday, according to reports.",
             "Rescue teams searched buildings, officials said.", "Schools will reopen Friday."]
    llm = tr.FakeLLM(review_bot_claims={"claims": [{"sentence": s, "verdict": "supported", "supporting_source_idx": [0], "note": ""}
                                                   for s in sents], "topic_class": "none", "flags": []}, judge_freshness={})
    env, api = tr.make_env(_cfg0(), offline, [art], llm, enforce=True)
    r = rv.review_article(env, "n1")
    assert r["decision"] == "publish" and r["bucket"] == "published" and not r["fixes"] and not api.ops("PUT")
