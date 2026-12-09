"""Offline tests for pipeline/review.py (mocked API, LLM, fetch). Nothing touches the network or credentials."""
import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from api_integration.pmst_api import ArticleApiError, ArticleNotFound, ContentChangedError  # noqa: E402
from pipeline import config as cfgmod  # noqa: E402
from pipeline import review as rv  # noqa: E402
from pipeline.llm import BudgetExceeded  # noqa: E402
from tests.seo_fixture import GOOD_SEO  # noqa: E402

BOT_ID = "4f9c1625-58a7-4d4c-9126-8bec6e14c3a8"
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
OLD_FOOTER = ('<section class="pmst-sources"><h3>Sources</h3><p class="pmst-ai-disclosure">'
              'Compiled with AI assistance from the sources below.</p><ol>'
              '<li><a href="https://kathmandupost.com/a" rel="nofollow noopener">Kathmandu Post – Quake story</a> (2026-12-07)</li>'
              '<li><a href="https://apnews.com/b" rel="nofollow noopener">AP – b</a> (2026-12-07) (via Reuters)</li></ol>'
              '<p>Photo: Wikimedia Commons – <a href="https://commons.wikimedia.org/wiki/File:X.jpg" '
              'rel="nofollow noopener">commons.wikimedia.org</a></p></section>')
FOOTER = ('<section class="pmst-sources"><p class="pmst-sources-line"><small>Sources: '
          '<a href="https://kathmandupost.com/a" rel="nofollow noopener">Kathmandu Post</a> · '
          '<a href="https://apnews.com/b" rel="nofollow noopener">AP</a></small></p></section>')
BOT_P2 = "<p>Rescue teams searched buildings. The quake cost 500 million dollars. Schools will reopen Friday.</p>"
BOT_BODY = "<p>A strong Kathmandu quake shook the valley on Monday, officials said.</p>" + BOT_P2


def ago(hours):
    return (NOW - timedelta(hours=hours)).replace(tzinfo=None).isoformat()


def bot_article(aid="b1", hours=2, **over):
    a = {"id": aid, "title": "Kathmandu quake rattles the valley", "slug": f"quake-{aid}",
         "excerpt": "A Kathmandu quake shook the valley on Monday.", "content": BOT_BODY + FOOTER,
         "category": "nepal-news", "status": "pending", "authorName": "PMST US-Nepal", "authorId": BOT_ID, "createdAt": ago(hours),
         "seoTitle": GOOD_SEO["title"], "seoDescription": GOOD_SEO["description"],
         "seoFocusKeyword": GOOD_SEO["focus_keyword"], "tags": GOOD_SEO["keywords"], "imageKey": None}
    a.update(over)
    return a


def human_article(aid="h1", hours=3, **over):
    a = {"id": aid, "title": "Nepali film festival opens in Dallas", "slug": f"festival-{aid}",
         "excerpt": "A film festival for Nepali cinema opens Saturday in Dallas.",
         "content": "<p>The Nepali film festival opens in Dallas on Saturday with 20 films.</p><p>Tickets are sold online.</p>",
         "category": "entertainment", "status": "pending", "authorName": "Sita Rai", "authorId": "11111111-0000-0000-0000-000000000001", "createdAt": ago(hours),
         "seoTitle": "Nepali film festival opens in Dallas this Saturday with twenty films from the region",
         "seoDescription": "short", "seoFocusKeyword": "film festival",
         "tags": ["film", "Nepal", "Dallas", "festival", "cinema"], "imageKey": None}
    a.update(over)
    return a


class FakeApi:
    def __init__(self, arts):
        self.arts = {a["id"]: dict(a) for a in arts}
        self.calls, self.gets = [], 0
        self.patch_error = None
        self.edit_on_get = None   # 1-based GET number at which a "human" edits the article first

    def _hash(self, i):
        a = self.arts[i]
        return hashlib.sha256(json.dumps([a.get(k) for k in ("title", "excerpt", "content", "seoTitle", "seoDescription",
                                                              "seoFocusKeyword", "tags", "category")], default=str).encode()).hexdigest()

    def list_articles_admin(self, status="pending", page=0, size=100):
        self.calls.append(("LIST", page))
        items = sorted((dict(a, reviewHash=self._hash(a["id"])) for a in self.arts.values() if a["status"] == status),
                       key=lambda x: x["createdAt"], reverse=True)
        return {"content": items if page == 0 else [], "last": True}

    def get_article_by_id(self, i):
        self.gets += 1
        if i not in self.arts:
            raise ArticleNotFound("nf", 404, "")
        if self.edit_on_get == self.gets:
            self.arts[i]["excerpt"] += " (edited)"
        self.calls.append(("GET", i))
        return dict(self.arts[i], reviewHash=self._hash(i))

    def put_article(self, i, body):
        self.calls.append(("PUT", i, body))
        self.arts[i].update(body)
        return {}

    def update_status(self, i, status, review_hash, note=None):
        self.calls.append(("PATCH", i, status, review_hash))
        if self.patch_error:
            raise self.patch_error
        if review_hash != self._hash(i):
            raise ContentChangedError("changed", 409, "CONTENT_CHANGED")
        self.arts[i]["status"] = status
        return {}

    def ops(self, name):
        return [c for c in self.calls if c[0] == name]


class FakeLLM:
    def __init__(self, **handlers):
        self.handlers, self.spent, self.seen = handlers, 0.0, []

    def call_tool(self, model, system, user, tool_name, desc, schema, max_tokens=0, label="", role=""):
        self.seen.append(tool_name)
        h = self.handlers[tool_name]
        if isinstance(h, Exception):
            raise h
        return h(user) if callable(h) else h


GOOD_SEO_FIX = {"seo_title": "Nepali film festival opens in Dallas", "headline": "", "focus_keyword": "film festival",
                "seo_description": "The Nepali film festival opens in Dallas on Saturday with twenty films, and tickets are sold online "
                                   "through the organisers.",
                "tags": ["film", "Nepal", "Dallas", "festival", "cinema"], "reason": "seoTitle was over 60 characters"}


def bot_claims(*verdicts, topic="none"):
    sents = ["A strong Kathmandu quake shook the valley on Monday, officials said.", "Rescue teams searched buildings.",
             "The quake cost 500 million dollars.", "Schools will reopen Friday."]
    return {"claims": [{"sentence": s, "verdict": v, "supporting_source_idx": [0], "note": ""} for s, v in zip(sents, verdicts)],
            "topic_class": topic, "flags": []}


@pytest.fixture
def cfg():
    c = cfgmod.load_config(None, {})
    c["review"]["min_age_minutes"] = 0
    return c


@pytest.fixture(autouse=True)
def patch_sources(monkeypatch):
    texts = {"kathmandupost.com": "Kathmandu quake officials said valley Monday rescue teams buildings 500 million dollars " * 12,
             "apnews.com": "Associated reports describe tremors across the capital region overnight with damage " * 12}

    def fake_extract(url, html, cap):
        dom = rv.registrable_domain(url)
        return {"url": url, "domain": dom, "title": "t", "publisher": dom, "date": "2026-12-07", "author": None,
                "image": None, "text": texts.get(dom, "other text " * 40)}
    monkeypatch.setattr(rv.source_gatherer, "extract_source", fake_extract)


def make_env(cfg, tmp_path, arts, llm, enforce=False, **kw):
    api = FakeApi(arts)
    env = rv.ReviewEnv(cfg, api, llm, tmp_path, "t1", enforce, "https://api.example/prod/api",
                       fetch=kw.pop("fetch", lambda u: (u, "<html/>")), search_fn=kw.pop("search_fn", lambda b, q: []),
                       now=NOW, **kw)
    return env, api


def seed_pipeline(tmp_path, slug, claims=None, unclaimed=None):
    """A content_history.json entry as freshness.record_history writes it (the verifier's view of the draft)."""
    p = tmp_path / "runs" / "content_history.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps([{
        "external_id": "x", "slug": slug, "title": "t", "dry_run": False, "posted_at": ago(1.5),
        "claims": claims if claims is not None else ["A strong Kathmandu quake shook the valley on Monday, officials said.",
                                                     "Rescue teams searched buildings.", "Schools will reopen Friday."],
        "unclaimed": unclaimed if unclaimed is not None else ["number 500 million"], "verification_flags": []}]), encoding="utf-8")


def bot_llm(*verdicts, topic="none", seo=None):
    h = {"review_bot_claims": bot_claims(*verdicts, topic=topic), "judge_freshness": {}}
    if seo:
        h["review_seo_fix"] = seo
    return FakeLLM(**h)


ALL_OK = ("supported", "supported_other_source", "supported", "supported")


# ---- scope --------------------------------------------------------------------------------------------------

def test_scope_lookback_history_and_pending_only(cfg, tmp_path):
    arts = [bot_article("new", 2), bot_article("old", 100), bot_article("done", 3), bot_article("pub", 2, status="published")]
    env, api = make_env(cfg, tmp_path, arts, FakeLLM())
    env.hist["reviewed"]["done"] = {"at": "x"}
    ids, skipped = rv.select_scope(env, 48, 20, None)
    assert ids == ["new"]
    assert {"id": "done", "reason": "already reviewed (review_history.json)"} in skipped
    ids, _ = rv.select_scope(env, 200, 20, None)
    assert ids == ["old", "new"]            # oldest first
    assert rv.select_scope(env, 200, 1, None)[0] == ["old"]   # --max


def test_scope_ids_skip_listing_but_respect_history(cfg, tmp_path):
    env, api = make_env(cfg, tmp_path, [bot_article("a"), bot_article("b")], FakeLLM())
    env.hist["reviewed"]["b"] = {}
    ids, skipped = rv.select_scope(env, 48, 20, ["a", "b"])
    assert ids == ["a"] and skipped[0]["id"] == "b"
    assert not api.ops("LIST")


def test_ids_must_still_be_pending(cfg, tmp_path):
    env, api = make_env(cfg, tmp_path, [bot_article("p", status="published")], FakeLLM(), enforce=True)
    rep = rv.review_article(env, "p")
    assert rep["decision"] == "skip" and not api.ops("PATCH")


# ---- bot ------------------------------------------------------------------------------------------------------

def test_bot_clean_article_published_with_current_hash(cfg, tmp_path):
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*ALL_OK), enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "publish" and rep["published"] is True
    assert not api.ops("PUT")
    assert api.ops("PATCH") == [("PATCH", "b1", "published", api._hash("b1"))]
    assert api.arts["b1"]["status"] == "published"
    assert env.hist["reviewed"]["b1"]["published"] is True


def test_bot_sentence_removal_touches_only_flagged_sentence(cfg, tmp_path):
    seed_pipeline(tmp_path, "quake-b1")
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm("supported", "supported", "unsupported", "supported"), enforce=True)
    before = api.arts["b1"]["content"]
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "fix_then_publish" and rep["published"] is True
    put = api.ops("PUT")[0][2]
    expected = before.replace(" The quake cost 500 million dollars.", "")
    assert expected != before and put["content"] == expected
    assert set(put) == {"title", "slug", "content"}          # nothing else changed: SEO was already fine
    assert put["title"] == "Kathmandu quake rattles the valley"
    assert rep["unsourced_sentences"] == ["The quake cost 500 million dollars."]
    assert rep["fixes"][0]["reason"] and rep["fixes"][0]["before"].startswith("The quake cost")


def test_put_then_reget_then_patch_uses_new_hash(cfg, tmp_path):
    seed_pipeline(tmp_path, "quake-b1")
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm("supported", "supported", "unsupported", "supported"), enforce=True)
    old_hash = api._hash("b1")
    rv.review_article(env, "b1")
    names = [c[0] for c in api.calls]
    assert names.index("PUT") < names.index("PATCH")
    assert names[names.index("PUT") + 1] == "GET"            # re-GET right after the PUT
    assert names[names.index("PATCH") - 1] == "GET"          # and again right before the PATCH
    patched = api.ops("PATCH")[0][3]
    assert patched != old_hash and patched == api._hash("b1")


def test_bot_seo_rewrite_allowed_but_body_untouched(cfg, tmp_path):
    seo = dict(GOOD_SEO_FIX, seo_title="Kathmandu quake news", focus_keyword="Kathmandu quake",
               seo_description=GOOD_SEO["description"], tags=GOOD_SEO["keywords"])
    art = bot_article(seoTitle="x" * 90)
    env, api = make_env(cfg, tmp_path, [art], bot_llm(*ALL_OK, seo=seo), enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "fix_then_publish"
    put = api.ops("PUT")[0][2]
    assert put["seoTitle"] == "Kathmandu quake news" and put["content"] == art["content"]
    assert all(f["reason"] for f in rep["fixes"])


def test_bot_headline_adjusted_only_for_keyword_rule(cfg, tmp_path):
    art = bot_article(title="Tremor hits the capital valley", excerpt="Officials describe the shaking.",
                      seoFocusKeyword="Kathmandu quake")
    bad = dict(GOOD_SEO_FIX, seo_title="Kathmandu quake news", focus_keyword="Kathmandu quake", headline="Kathmandu quake hits capital valley",
               seo_description=GOOD_SEO["description"], tags=GOOD_SEO["keywords"])
    env, api = make_env(cfg, tmp_path, [art], bot_llm(*ALL_OK, seo=bad), enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "fix_then_publish"
    assert api.ops("PUT")[0][2]["title"] == "Kathmandu quake hits capital valley"
    assert any(f["kind"] == "headline" for f in rep["fixes"])


def test_bot_contradicted_sentence_holds(cfg, tmp_path):
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm("contradicted", "supported", "supported", "supported"), enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and "contradicted" in rep["decision_reason"]
    assert not api.ops("PUT") and not api.ops("PATCH")
    assert rep["record"] is True


def test_bot_unfindable_unsourced_sentence_holds(cfg, tmp_path):
    art = bot_article(content=BOT_BODY.replace("500 million", "<strong>500 million</strong>") + FOOTER)
    env, api = make_env(cfg, tmp_path, [art], bot_llm("supported", "supported", "unsupported", "supported"), enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and not api.ops("PUT")


def test_bot_too_much_removed_holds(cfg, tmp_path):
    seed_pipeline(tmp_path, "quake-b1", claims=[])
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm("unsupported", "supported", "supported", "supported"), enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and "needs a rewrite" in rep["decision_reason"]


def test_bot_missing_footer_holds(cfg, tmp_path):
    env, api = make_env(cfg, tmp_path, [bot_article(content=BOT_BODY)], bot_llm(*ALL_OK), enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and "sources_footer" in rep["decision_reason"]
    assert "review_bot_claims" not in env.llm.seen          # no model spend after a hard gate failure


def test_bot_source_not_loading_or_not_allowlisted_holds(cfg, tmp_path):
    def bad_fetch(url):
        raise OSError("down")
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*ALL_OK), enforce=True, fetch=bad_fetch)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and "sources" in rep["decision_reason"]
    art = bot_article(content=BOT_BODY + FOOTER.replace("kathmandupost.com", "evil.example"))
    env, api = make_env(cfg, tmp_path, [art], bot_llm(*ALL_OK), enforce=True)
    assert rv.review_article(env, "b1")["decision"] == "hold"


def test_never_auto_category_term_and_model_topic_hold(cfg, tmp_path):
    env, api = make_env(cfg, tmp_path, [bot_article(category="politics")], bot_llm(*ALL_OK), enforce=True)
    assert rv.review_article(env, "b1")["decision"] == "hold"
    art = bot_article(content=BOT_BODY.replace("Rescue teams", "A man was arrested. Rescue teams") + FOOTER)
    env, api = make_env(cfg, tmp_path, [art], bot_llm(*ALL_OK), enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and "never_auto_keywords" in rep["decision_reason"]
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*ALL_OK, topic="health"), enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and "never_auto_topic" in rep["decision_reason"] and not api.ops("PATCH")


def test_duplicate_of_published_article_holds(cfg, tmp_path):
    prior = {"slug": "quake-earlier", "title": "Kathmandu quake rattles valley", "seoFocusKeyword": "Kathmandu quake",
             "excerpt": "A Kathmandu quake shook the valley.", "publishedAt": "2026-12-06T10:00:00"}
    llm = bot_llm(*ALL_OK)
    llm.handlers["judge_freshness"] = {"verdict": "DUPLICATE", "prior_slug": "quake-earlier", "new_facts": [], "reason": "same quake"}
    env, api = make_env(cfg, tmp_path, [bot_article()], llm, enforce=True, search_fn=lambda b, q: [prior])
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and "DUPLICATE" in rep["decision_reason"] and not api.ops("PATCH")


def test_freshness_search_failure_fails_closed(cfg, tmp_path):
    def boom(b, q):
        raise OSError("site down")
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*ALL_OK), enforce=True, search_fn=boom)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and "freshness" in rep["decision_reason"]


# ---- 409 / drift --------------------------------------------------------------------------------------------------

def test_409_content_changed_stops_and_records_without_retry(cfg, tmp_path):
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*ALL_OK), enforce=True)
    api.patch_error = ContentChangedError("changed", 409, "CONTENT_CHANGED")
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and rep["stopped"] is True and rep["record"] is True
    assert len(api.ops("PATCH")) == 1                       # never retried
    assert api.arts["b1"]["status"] == "pending"


def test_hash_drift_before_patch_stops_without_patching(cfg, tmp_path):
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*ALL_OK), enforce=True)
    api.edit_on_get = 2                                      # GET #1 = review, GET #2 = the one right before PATCH
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and rep["stopped"] is True
    assert not api.ops("PATCH")


# ---- human ----------------------------------------------------------------------------------------------------------

def human_llm(verdict="corroborated", importance="key", seo=GOOD_SEO_FIX, topic="none",
              quote="The Nepali film festival opens in Dallas on Saturday with 20 films."):
    return FakeLLM(
        review_human_claims={"claims": [{"claim": "The festival opens Saturday in Dallas", "importance": importance,
                                         "quote": quote}],
                             "search_query": "Nepali film festival Dallas", "topic_class": topic, "flags": []},
        review_human_judge={"verdicts": [{"index": 0, "verdict": verdict, "supporting_source_idx": [0], "note": ""}]},
        review_seo_fix=seo, judge_freshness={})


@pytest.fixture
def corroboration(monkeypatch):
    src = {"url": "https://kathmandupost.com/fest", "domain": "kathmandupost.com", "publisher": "Kathmandu Post",
           "title": "Festival", "date": "2026-12-06", "tier": 1, "text": "Completely different reporting about a festival " * 30}
    monkeypatch.setattr(rv.source_gatherer, "gather_topic", lambda *a, **k: {"sources": [dict(src)]})
    return src


def test_human_seo_only_issue_published_unchanged(cfg, tmp_path, corroboration):
    art = human_article()
    env, api = make_env(cfg, tmp_path, [art], human_llm(), enforce=True)
    rep = rv.review_article(env, "h1")
    assert rep["decision"] == "publish" and rep["published"] is True
    assert not api.ops("PUT") and len(api.ops("PATCH")) == 1 and not rep["fixes"]
    assert api.arts["h1"]["title"] == art["title"] and api.arts["h1"]["content"] == art["content"]
    assert rep.get("seo_notes")


def test_human_never_gets_headline_or_body_change(cfg, tmp_path, corroboration):
    art = human_article(seoFocusKeyword="zebra crossing")
    greedy = dict(GOOD_SEO_FIX, focus_keyword="zebra crossing", headline="Zebra crossing film festival")
    env, api = make_env(cfg, tmp_path, [art], human_llm(seo=greedy), enforce=True)
    rv.review_article(env, "h1")
    assert not api.ops("PUT") and api.arts["h1"]["title"] == art["title"]


def test_human_never_auto_topic_holds_without_writes(cfg, tmp_path, corroboration):
    env, api = make_env(cfg, tmp_path, [human_article(category="politics")], human_llm(), enforce=True)
    rep = rv.review_article(env, "h1")
    assert rep["decision"] == "hold" and "never_auto" in rep["decision_reason"] and not api.ops("PUT") and not api.ops("PATCH")


def test_human_flag_puts_only_title_and_excerpt(cfg, tmp_path, corroboration):
    env, api = make_env(cfg, tmp_path, [human_article()], human_llm("uncorroborated"), enforce=True)
    art = dict(api.arts["h1"])
    rep = rv.review_article(env, "h1")
    assert rep["decision"] == "flag_for_author" and not api.ops("PATCH") and len(api.ops("PUT")) == 1
    cur = api.arts["h1"]
    assert cur["content"] == art["content"] and cur["seoTitle"] == art["seoTitle"] and cur["title"].startswith("[Needs update] ")


def test_report_only_and_advisory_alias_never_write(cfg, tmp_path, corroboration, monkeypatch):
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*ALL_OK), enforce=False)
    rv.review_article(env, "b1")
    assert not api.ops("PUT") and not api.ops("PATCH")
    seen = {}
    monkeypatch.setattr(rv, "build_reviewer_api", lambda cfg, target, env=None: FakeApi([]))
    monkeypatch.setattr(rv, "run_review", lambda env, *a, **k: seen.update(enforce=env.enforce) or {"_code": 0})
    monkeypatch.setattr(rv, "ROOT", tmp_path)
    assert rv.main(["--run-id", "z", "--advisory"]) == 0 and seen["enforce"] is False
    assert rv.main(["--run-id", "z2", "--report-only"]) == 0 and seen["enforce"] is False
    assert rv.main(["--run-id", "z3", "--enforce"]) == 0 and seen["enforce"] is True


def test_human_uncorroborated_key_claim_holds(cfg, tmp_path, corroboration):
    env, api = make_env(cfg, tmp_path, [human_article()], human_llm("uncorroborated"), enforce=True)
    rep = rv.review_article(env, "h1")
    assert rep["decision"] == "flag_for_author" and "uncorroborated" in rep["decision_reason"]
    assert len(api.ops("PUT")) == 1 and not api.ops("PATCH")      # only the flag edit; never published


def test_human_contradicted_holds_and_minor_uncorroborated_passes(cfg, tmp_path, corroboration):
    env, api = make_env(cfg, tmp_path, [human_article()], human_llm("contradicted", importance="minor"), enforce=True)
    assert rv.review_article(env, "h1")["decision"] == "flag_for_author"
    llm = human_llm("uncorroborated", importance="minor")
    llm.handlers["review_human_claims"]["claims"].append({"claim": "Doors open at six", "importance": "key", "quote": "Tickets are sold online."})
    llm.handlers["review_human_judge"]["verdicts"] = [
        {"index": 0, "verdict": "uncorroborated", "supporting_source_idx": [], "note": ""},
        {"index": 1, "verdict": "corroborated", "supporting_source_idx": [0], "note": ""}]
    env, api = make_env(cfg, tmp_path, [human_article()], llm, enforce=True)
    assert rv.review_article(env, "h1")["decision"] == "publish"


def test_human_no_independent_coverage_holds(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(rv.source_gatherer, "gather_topic", lambda *a, **k: None)
    env, api = make_env(cfg, tmp_path, [human_article()], human_llm(), enforce=True)
    rep = rv.review_article(env, "h1")
    assert rep["decision"] == "flag_for_author" and "review_human_judge" not in env.llm.seen


def test_human_copying_holds(cfg, tmp_path, monkeypatch):
    body = "The Nepali film festival opens in Dallas on Saturday with twenty films from across the region and tickets are sold online."
    art = human_article(content=f"<p>{body}</p>")
    monkeypatch.setattr(rv.source_gatherer, "gather_topic", lambda *a, **k: {"sources": [
        {"url": "https://kathmandupost.com/x", "domain": "kathmandupost.com", "publisher": "KP", "title": "t", "date": None,
         "tier": 1, "text": body + " More text follows here."}]})
    env, api = make_env(cfg, tmp_path, [art], human_llm(quote=body), enforce=True)
    rep = rv.review_article(env, "h1")
    assert rep["decision"] == "flag_for_author" and "copying" in rep["decision_reason"]


def test_caption_dates_are_checked():
    art = bot_article(content="<p>Festival coverage.</p><figure><img alt='Photo'>"
                              "<figcaption>The festival began on Mangsir 45, 2081.</figcaption></figure>")
    result, problems = rv.dates_gate(art, "bot", [])
    assert not result["ok"]
    assert any(p["kind"] == "invalid" for p in problems)


@pytest.mark.parametrize("failed_reads", [1, 2, 3])
def test_optional_image_recovers_current_hash_after_put(cfg, tmp_path, monkeypatch, failed_reads):
    cfg["review"]["repair_images"] = True
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*ALL_OK), enforce=True)
    monkeypatch.setattr(rv, "regenerate_image", lambda *args: {
        "imageKey": "media/u/new", "credit": "Photo: Kathmandu Post"
    })
    get = api.get_article_by_id
    remaining = failed_reads

    def interrupted_get(aid):
        nonlocal remaining
        if api.ops("PUT") and remaining:
            remaining -= 1
            raise ArticleApiError("unavailable", 503, "")
        return get(aid)

    monkeypatch.setattr(api, "get_article_by_id", interrupted_get)
    rep = rv.review_article(env, "b1")
    assert len(api.ops("PUT")) == 1 and remaining == 0
    if failed_reads < 3:
        assert rep["published"], rep["decision_reason"]
        assert api.ops("PATCH") == [("PATCH", "b1", "published", api._hash("b1"))]
        assert api._hash("b1") != rep["review_hash_seen"]
    else:
        assert rep["deferred"] and not rep["record"]
        assert not api.ops("PATCH")
        assert "b1" not in env.hist["reviewed"]


def test_human_external_image_missing_credit_is_a_note(cfg, tmp_path, corroboration):
    art = human_article(featuredImage="https://images.example.org/p.jpg")
    env, api = make_env(cfg, tmp_path, [art], human_llm())
    rep = rv.review_article(env, "h1")
    assert rep["decision"] != "flag_for_author"
    image_gate = next(g for g in rep["gates"] if g["name"] == "image_credit")
    assert image_gate["ok"] and image_gate["warn"]
    assert "without a credit line" in image_gate["detail"]
    art = human_article(featuredImage="https://images.example.org/p.jpg",
                        content="<p>The Nepali film festival opens in Dallas on Saturday with 20 films.</p><p>Photo: Ram Thapa.</p>")
    env, api = make_env(cfg, tmp_path, [art], human_llm(), enforce=True)
    assert rv.review_article(env, "h1")["decision"] == "publish"


def test_human_post_with_uncredited_external_image_is_published(cfg, tmp_path, corroboration):
    art = human_article()
    cfg["exclude_keywords"] = ["excluded phrase"]
    art["content"] += '<p><img src="https://images.example.org/p.jpg" alt="excluded phrase 2026"></p>'
    env, api = make_env(cfg, tmp_path, [art], human_llm(), enforce=True)

    rep = rv.review_article(env, "h1")

    assert rep["decision"] == "publish"
    assert api.arts["h1"] == dict(art, status="published")
    assert not api.ops("PUT")


# ---- modes, caps, errors, reports ---------------------------------------------------------------------------------------

def test_advisory_never_writes_and_does_not_mark_reviewed(cfg, tmp_path):
    seed_pipeline(tmp_path, "quake-b1")
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm("supported", "supported", "unsupported", "supported"), enforce=False)
    run_dir = tmp_path / "runs" / "review_t1"
    doc = rv.run_review(env, None, 48, 20, "local", run_dir)
    assert not api.ops("PUT") and not api.ops("PATCH")
    assert doc["articles"][0]["decision"] == "fix_then_publish" and doc["articles"][0]["fixes"]
    hist = json.loads((tmp_path / "runs" / "review_history.json").read_text())
    assert hist["reviewed"] == {} and hist["advisory"][0]["id"] == "b1"
    assert "NOT applied" in (run_dir / "report.md").read_text(encoding="utf-8")
    # still in scope next time
    assert rv.select_scope(rv.ReviewEnv(cfg, api, FakeLLM(), tmp_path, "t2", False, "u", now=NOW), 48, 20, None)[0] == ["b1"]


def test_enforce_records_reviewed_and_report_files(cfg, tmp_path):
    env, api = make_env(cfg, tmp_path, [bot_article("a"), bot_article("c", 4, category="sports")], bot_llm(*ALL_OK), enforce=True)
    run_dir = tmp_path / "runs" / "review_t1"
    doc = rv.run_review(env, None, 48, 20, "local", run_dir)
    hist = json.loads((tmp_path / "runs" / "review_history.json").read_text())
    assert set(hist["reviewed"]) == {"a", "c"} and hist["reviewed"]["a"]["published"] is True
    assert json.loads((run_dir / "review.json").read_text())["mode"] == "review"
    assert "decision: publish" in (run_dir / "report.md").read_text(encoding="utf-8")
    assert doc["_code"] == 0


def test_daily_cap_defers_without_recording(cfg, tmp_path):
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*ALL_OK), enforce=True)
    for i in range(5):
        env.hist["reviewed"][f"old{i}"] = {"at": NOW.isoformat(), "published": True}
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and rep["deferred"] and rep["record"] is False
    assert not api.ops("PATCH")


def test_cap_counts_publishes_in_the_same_run(cfg, tmp_path):
    cfg["review"]["max_publish_per_day"] = 1
    env, api = make_env(cfg, tmp_path, [bot_article("a"), bot_article("c", 4)], bot_llm(*ALL_OK), enforce=True)
    doc = rv.run_review(env, None, 48, 20, "local", tmp_path / "runs" / "review_t1")
    assert [a["decision"] for a in doc["articles"]].count("publish") == 1 and len(api.ops("PATCH")) == 1


def test_min_age_defers(cfg, tmp_path):
    cfg["review"]["min_age_minutes"] = 600
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*ALL_OK), enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["deferred"] and not api.ops("PATCH") and rep["record"] is False


def test_llm_error_holds_and_is_not_recorded(cfg, tmp_path):
    llm = bot_llm(*ALL_OK)
    llm.handlers["review_bot_claims"] = RuntimeError("model down")
    env, api = make_env(cfg, tmp_path, [bot_article()], llm, enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and rep["record"] is False and not api.ops("PATCH")


def test_budget_exceeded_aborts_run_with_exit_2(cfg, tmp_path):
    llm = bot_llm(*ALL_OK)
    llm.handlers["review_bot_claims"] = BudgetExceeded("budget")
    env, api = make_env(cfg, tmp_path, [bot_article()], llm, enforce=True)
    doc = rv.run_review(env, None, 48, 20, "local", tmp_path / "runs" / "review_t1")
    assert doc["_code"] == 2 and not api.ops("PATCH")


def test_put_failure_holds_without_patch(cfg, tmp_path):
    seed_pipeline(tmp_path, "quake-b1")
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm("supported", "supported", "unsupported", "supported"), enforce=True)

    def bad_put(i, body):
        raise ArticleApiError("x", 403, "no")
    api.put_article = bad_put
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and not api.ops("PATCH") and "PUT failed" in rep["decision_reason"]


# ---- units ----------------------------------------------------------------------------------------------------------------

def test_find_remove_exact_and_paragraph_cleanup():
    html = "<p>One. Two. Three.</p><p>Only this.</p>" + FOOTER
    assert rv.find_remove(html, "Two.") == "<p>One. Three.</p><p>Only this.</p>" + FOOTER
    assert rv.find_remove(html, "Only this.") == "<p>One. Two. Three.</p>" + FOOTER
    assert rv.find_remove(html, "Three.") == "<p>One. Two.</p><p>Only this.</p>" + FOOTER
    assert rv.find_remove(html, "Missing.") is None
    assert rv.find_remove("<p>Dup. Dup.</p>", "Dup.") is None                       # ambiguous
    assert rv.find_remove("<p>Tom &amp; Jerry went.</p>", "Tom & Jerry went.") == ""  # entity form


def test_parse_footer_and_classification():
    f = rv.parse_footer(BOT_BODY + FOOTER)
    assert f["present"] and not f["legacy"] and [s["url"] for s in f["sources"]] == ["https://kathmandupost.com/a", "https://apnews.com/b"]
    ids = [BOT_ID]
    assert rv.is_bot(bot_article(), ids) and not rv.is_bot(human_article(), ids)
    assert not rv.is_bot(human_article(authorName="PMST US-Nepal"), ids)   # display name is never used
    assert not rv.is_bot({"authorName": "PMST US-Nepal"}, ids)
    assert not rv.parse_footer("<p>x</p>")["present"]


def test_review_prompt_is_separate_and_has_modes():
    p = rv.reviewer_prompt("bot_claims")
    assert "independent" in p.lower() and "MODE: bot_claims" in p and "human_judge" not in p.split("MODE: bot_claims")[1]
    from pipeline.llm import load_prompt
    assert load_prompt("reviewer") != load_prompt("verifier") and load_prompt("reviewer") != load_prompt("writer")


def test_cli_default_is_single_review_mode_local(monkeypatch, tmp_path):
    seen = {}

    def fake_build(cfg, target, env=None):
        seen["target"] = target
        return FakeApi([])

    def fake_run(env, ids, lb, mx, target, run_dir, ignore_lookback=False):
        seen.update(enforce=env.enforce, lb=lb, mx=mx, ids=ids)
        return {"_code": 0}
    monkeypatch.setattr(rv, "build_reviewer_api", fake_build)
    monkeypatch.setattr(rv, "run_review", fake_run)
    monkeypatch.setattr(rv, "ROOT", tmp_path)
    assert rv.main(["--run-id", "x"]) == 0
    assert seen == {"target": "local", "enforce": True, "lb": 48, "mx": 20, "ids": None}
    assert rv.main(["--run-id", "y", "--target", "prod", "--ids", "a, b", "--lookback-hours", "6", "--max", "2"]) == 0
    assert seen == {"target": "prod", "enforce": True, "lb": 6, "mx": 2, "ids": ["a", "b"]}


def test_reviewer_never_uses_poster_credentials():
    src = (Path(rv.__file__)).read_text(encoding="utf-8")
    assert "poster_credentials" not in src and "newsdesk" not in src.replace("newsdesk bot", "")
