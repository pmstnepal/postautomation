"""Offline tests: freshness stage (history, site search, prefilter, LLM verdict rules, follow-up writer/verifier)."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline import config as cfgmod, freshness, publisher, verifier, writer  # noqa: E402
from pipeline.common import RunContext  # noqa: E402

NOW = datetime.now(timezone.utc)
PRIOR_AT = (NOW - timedelta(days=3)).isoformat()


class FakeLLM:
    def __init__(self, answer=None):
        self.answer, self.calls = answer, []
        self.spent = 0.0

    def call_tool(self, model, system, user, tool, desc, schema, max_tokens=0, label="", role=""):
        self.calls.append((tool, system, user))
        return dict(self.answer) if tool != "write_article" and not callable(self.answer) else self.answer(tool, user)


def make_ctx(tmp_path, llm, dry=False, **over):
    c = cfgmod.load_config("test", over, env={})
    ctx = RunContext("r1", c, tmp_path, llm=llm, dry_run=dry)
    return ctx


def topic(title="Nepal flood victims remains returned to families", date=None, kw="Nepal flood"):
    return {"topic": title, "focus_keyword": kw, "category": "nepal-news",
            "sources": [{"url": "https://apnews.com/a", "domain": "apnews.com", "publisher": "AP", "title": title,
                         "date": date or (NOW - timedelta(days=5)).date().isoformat(), "text": "Officials said ten bodies."}]}


def seed_history(ctx, dry_run=False, slug="nepal-flood-remains-abc123"):
    path = freshness.history_path(ctx)
    freshness.save_history(path, [{
        "external_id": "x", "slug": slug, "article_id": "1", "title": "Nepal returns remains of flood victims",
        "focus_keyword": "Nepal flood", "entities": ["Nepal", "Kathmandu"], "fact_summary": ["Ten bodies identified by DNA"],
        "sources": [], "category": "nepal-news", "posted_at": PRIOR_AT, "dry_run": dry_run}])


def run_stage(ctx, t, search=lambda b, q: [], api=None):
    ctx.write("gather", {"topics": [t]})
    return freshness.run(ctx, api, "http://api", search_fn=search)


def test_same_story_different_url_is_duplicate(tmp_path):
    llm = FakeLLM({"verdict": "DUPLICATE", "prior_slug": "nepal-flood-remains-abc123", "new_facts": [], "reason": "same event"})
    ctx = make_ctx(tmp_path, llm)
    seed_history(ctx)
    out = run_stage(ctx, topic())
    assert out["duplicate"] == 1 and out["skipped"][0]["prior_slug"] == "nepal-flood-remains-abc123"
    assert len(llm.calls) == 1


def test_follow_up_with_new_facts_and_later_source(tmp_path):
    llm = FakeLLM({"verdict": "FOLLOW_UP", "prior_slug": "nepal-flood-remains-abc123",
                   "new_facts": ["Government announced Rs 5 lakh relief per family"], "reason": "new development"})
    ctx = make_ctx(tmp_path, llm)
    seed_history(ctx)
    out = run_stage(ctx, topic(date=(NOW - timedelta(days=1)).date().isoformat()))
    d = out["decisions"][topic()["topic"]]
    assert d["verdict"] == "FOLLOW_UP" and out["follow_up"] == 1
    fu = freshness.follow_up_info(d)
    assert fu["prior_url"] == "https://pmstusnepal.com/news/nepal-flood-remains-abc123"
    draft = {"title": "Relief announced", "html": "<p>New.</p>", "claims": [], "seo": {}}
    writer.enforce_follow_up(draft, fu)
    assert draft["title"].startswith("Update: ") and fu["prior_url"] in draft["html"]
    slug = publisher.follow_up_slug(draft["title"], "abcdef", fu)
    assert slug != fu["prior_slug"] and "-update-" in slug


def test_follow_up_without_new_facts_or_later_source_rejected(tmp_path):
    ans = {"verdict": "FOLLOW_UP", "prior_slug": "nepal-flood-remains-abc123", "new_facts": [], "reason": "?"}
    ctx = make_ctx(tmp_path, FakeLLM(ans))
    seed_history(ctx)
    d = run_stage(ctx, topic(date=(NOW - timedelta(days=1)).date().isoformat()))["decisions"][topic()["topic"]]
    assert d["verdict"] == "DUPLICATE" and "without new facts" in d["reason"]
    ans["new_facts"] = ["fact"]   # facts present but source older than the prior post
    ctx2 = make_ctx(tmp_path / "b", FakeLLM(ans))
    seed_history(ctx2)
    d = run_stage(ctx2, topic(date=(NOW - timedelta(days=9)).date().isoformat()))["decisions"][topic()["topic"]]
    assert d["verdict"] == "DUPLICATE" and "after the prior" in d["reason"]
    ctx3 = make_ctx(tmp_path / "c", FakeLLM(dict(ans, new_facts=["f"])), allow_follow_ups=False)
    seed_history(ctx3)
    d = run_stage(ctx3, topic(date=(NOW - timedelta(days=1)).date().isoformat()))["decisions"][topic()["topic"]]
    assert d["verdict"] == "DUPLICATE" and "disabled" in d["reason"]


def test_unrelated_is_new_without_llm_call(tmp_path):
    llm = FakeLLM({"verdict": "DUPLICATE", "prior_slug": "", "new_facts": [], "reason": ""})
    ctx = make_ctx(tmp_path, llm)
    seed_history(ctx)
    out = run_stage(ctx, topic("Nepal cricket team wins qualifier", kw="Nepal cricket"))
    assert out["new"] == 1 and llm.calls == []


def test_dry_run_history_does_not_block_real_posts(tmp_path):
    llm = FakeLLM({"verdict": "DUPLICATE", "prior_slug": "nepal-flood-remains-abc123", "new_facts": [], "reason": "dup"})
    ctx = make_ctx(tmp_path, llm)
    seed_history(ctx, dry_run=True)
    out = run_stage(ctx, topic())
    assert out["new"] == 1 and llm.calls == []


def test_dry_run_records_flagged_entry_and_90_day_prune(tmp_path):
    ctx = make_ctx(tmp_path, FakeLLM(), dry=True)
    art = {"topic": topic(), "draft": {"title": "T", "claims": [{"text": "Ten bodies were returned in Kathmandu"}],
                                       "seo": {"focus_keyword": "k"}}}
    freshness.record_history(ctx, art, "e1", "slug-1", None, True)
    old = {"external_id": "old", "slug": "o", "posted_at": (NOW - timedelta(days=100)).isoformat()}
    p = freshness.history_path(ctx)
    freshness.save_history(p, freshness.load_history(p) + [old])
    h = freshness.load_history(p)
    assert [e["slug"] for e in h] == ["slug-1"] and h[0]["dry_run"] is True and h[0]["fact_summary"]


def test_human_article_found_via_site_search_counts(tmp_path):
    llm = FakeLLM({"verdict": "DUPLICATE", "prior_slug": "human-flood-story", "new_facts": [], "reason": "dup of human piece"})
    ctx = make_ctx(tmp_path, llm)
    human = [{"slug": "human-flood-story", "title": "Nepal flood victims returned to families",
              "excerpt": "Remains of ten victims were returned.", "publishedAt": PRIOR_AT}]
    queries = []

    def search(base, q):
        queries.append(q)
        return human
    out = run_stage(ctx, topic(), search=search)
    assert out["duplicate"] == 1 and out["skipped"][0]["prior_slug"] == "human-flood-story" and queries


def test_search_failure_is_recorded_not_fatal(tmp_path):
    ctx = make_ctx(tmp_path, FakeLLM({"verdict": "NEW", "prior_slug": "", "new_facts": [], "reason": ""}))

    def boom(b, q):
        raise RuntimeError("down key=SECRET")
    out = run_stage(ctx, topic(), search=boom)
    assert out["new"] == 1 and out["errors"] and "SECRET" not in out["errors"][0]


def test_follow_up_verifier_checks():
    fu = {"new_facts": ["a", "b"]}
    ok = {"new_fact_checks": [{"index": 0, "supported": True}, {"index": 1, "supported": True}], "repeated_fraction": 0.2}
    assert verifier.check_follow_up(ok, fu) == []
    assert verifier.check_follow_up(dict(ok, repeated_fraction=0.8), fu)           # mostly a rewrite
    assert verifier.check_follow_up(dict(ok, new_fact_checks=ok["new_fact_checks"][:1]), fu)  # unsupported/missing
    assert verifier.check_follow_up({}, fu)                                        # fails closed
