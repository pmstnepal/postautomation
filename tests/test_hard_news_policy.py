"""Hard news in ANY category: two sources, never auto-published; path-matching hardening (Opus review 2026-12-07)."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, freshness, publisher, source_gatherer as sg, source_policy as sp, trend_scout  # noqa: E402
from tests import test_reviewer as tr  # noqa: E402
from tests.test_reviewer import patch_sources  # noqa: E402,F401
from tests.test_source_policy import article_for, s_, gather, topic  # noqa: E402

pytestmark = pytest.mark.real_terms           # the full never_auto_terms list


def cfg(**o):
    return cfgmod.load_config(None, o, env={})


C = cfg()
ALLOW = sg.build_allowlist(C)


# ---- policy: hard in every category -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("t", [
    topic("sports", "other", title="Avalanche on Everest leaves climbers missing"),          # terms
    topic("sports", "disaster", title="Everest expedition update"),                          # class only
    topic("entertainment", "deaths", title="Singer remembered"),
    topic("entertainment", "other", title="Celebrity died at 45"),
    topic("sports", "other", title="Cricketer arrested over fraud"),
    topic("nepal-news", "disaster", title="Village update"),
    topic("nepal-news", "accident", title="Village update"),
    topic("sports", "crime", title="Match report"),
])
def test_hard_topics_need_one_source_but_are_always_hard_in_every_category(t):
    """Flow v3 (2026-12-11): 1 source is enough; hard stays hard (reviewer: always awaiting_owner)."""
    assert sp.is_hard(C, t) and sp.required(C, t, [{"tier": 1, "url": "https://reuters.com/a"}])[0] == 1


@pytest.mark.parametrize("t", [topic("sports", "other", title="Nepal beat UAE by five wickets"),
                               topic("entertainment", "other", title="Nepali film trailer released"),
                               topic("entertainment", None, title="New Nepali song hits one million views")])
def test_ordinary_sports_and_entertainment_stay_single_source(t):
    assert not sp.is_hard(C, t) and sp.required(C, t, [])[0] == 1


def test_new_terms_catch_english_and_devanagari():
    for text in ("Avalanche hits camp", "flooding in Terai", "landslide blocks road", "earthquake of 6.1", "quake shakes valley",
                 "two climbers missing", "activist detained", "factory fire", "bridge collapse", "rescue under way", "storm warning",
                 "boy drowned", "बाढीले गाउँ बगायो", "पहिरोमा परी", "भूकम्पको धक्का", "हिमपहिरो गयो", "बेपत्ता छन्", "आगलागी भयो",
                 "उद्धार जारी", "हिरासतमा लिइयो"):
        assert any(sp.has_never_term(text, t) for t in C["review"]["never_auto_terms"]), text
    assert not any(sp.has_never_term("Nepali film trailer released", t) for t in C["review"]["never_auto_terms"])
    assert {"disaster", "accident"} <= set(C["review"]["never_auto_categories"])


def test_avalanche_sports_with_one_source_is_not_gathered_and_gate_refuses():
    t = topic("sports", "other", title="Avalanche on Everest leaves climbers missing")
    out, diag = gather(t, ["https://reuters.com/a"])
    assert out and out["source_policy_applied"]["required"] == 1 and out["source_policy_applied"]["hard"] is True
    art = article_for("sports", [s_("https://reuters.com/a")], "other")
    art["topic"]["topic_class"], art["topic"]["search_query"] = "other", "Avalanche on Everest leaves climbers missing"
    p = publisher.build_payload(C, art, {}, "pending")
    assert publisher.gate_check(C, art, {"T": {"verdict": "NEW"}}, p, ALLOW, {}) is None      # the reviewer holds it for the owner


def test_scout_prompt_classifies_every_category_and_reviewer_enum_has_disaster_accident():
    class L:
        def call_tool(self, model, system, user, *a, **k):
            self.user = user
            return {"topics": []}
    llm = L()
    trend_scout.score_candidates(llm, C, [{"source": "s", "text": "x"}])
    assert "Classify EVERY topic" in llm.user and "entertainment/sports topics use 'other'" not in llm.user
    from pipeline import review as rv
    for schema in (rv.BOT_SCHEMA, rv.HUMAN_CLAIMS_SCHEMA):
        assert {"disaster", "accident"} <= set(schema["properties"]["topic_class"]["enum"])
    from pipeline.llm import load_prompt
    assert "disaster (floods" in load_prompt("reviewer")


def test_history_record_carries_the_hard_flag(tmp_path):
    from pipeline.common import RunContext
    ctx = RunContext("h", cfg(), tmp_path)
    art = article_for("sports", [s_("https://reuters.com/a")], "disaster")
    freshness.record_history(ctx, art, "ext1", "slug-1", None, False)
    e = json.loads((tmp_path / "runs" / "content_history.json").read_text())[0]
    assert e["hard_news"] is True and e["topic_class"] == "disaster"


# ---- reviewer: hard news is never auto-published --------------------------------------------------------------------------------------

def seed(root, slug, hard):
    p = root / "runs" / "content_history.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps([{"external_id": "x", "slug": slug, "title": "t", "dry_run": False, "posted_at": tr.ago(1.5),
                              "claims": ["A district update arrived on Monday, officials said."], "unclaimed": [],
                              "verification_flags": [], "hard_news": hard, "topic_class": "disaster" if hard else "other"}]),
                 encoding="utf-8")


def review(tmp_path, art, llm, hard):
    c = cfg()
    c["review"]["min_age_minutes"] = 0
    c["review"]["repair_images"] = False
    seed(tmp_path, art["slug"], hard)
    env, api = tr.make_env(c, tmp_path, [art], llm, enforce=True)
    return tr.rv.review_article(env, art["id"]), api


def claims_ok(topic_class="none"):
    return {"claims": [{"sentence": s, "verdict": "supported", "supporting_source_idx": [0], "note": ""} for s in
                       ["A district update arrived on Monday, officials said.", "Schools will reopen Friday."]],
            "topic_class": topic_class, "flags": []}


def body(text):
    return f"<p>{text}</p><p>Schools will reopen Friday.</p>" + tr.FOOTER


def test_terms_free_nepal_news_disaster_with_two_sources_is_held_never_published(tmp_path):
    art = tr.bot_article("d1", slug="village-d1", createdAt=tr.ago(3), title="Village district update arrives",
                         excerpt="A district update arrived on Monday.", seoTitle="District update news",
                         seoDescription="A district update arrived on Monday and officials said that schools will reopen on Friday after the community meeting held in the district office.",
                         seoFocusKeyword="district update", tags=["district", "Nepal community", "school reopening", "community meeting", "officials"],
                         content=body("A district update arrived on Monday, officials said."))
    llm = tr.FakeLLM(review_bot_claims=claims_ok("none"), judge_freshness={})
    r, api = review(tmp_path, art, llm, hard=True)             # the PIPELINE classified it as a disaster; no term, model says none
    assert r["decision"] == "hold" and r["bucket"] == "awaiting_owner", r["owner_reason"]
    assert not api.ops("PATCH") and api.arts["d1"]["status"] == "pending"
    assert r["owner_reason"].startswith("Sensitive topic") and "hard news (disaster)" in r["owner_reason"]
    r2, api2 = review(tmp_path, dict(art, id="d2", slug="village-d2"), llm, hard=False)       # control: same post, not hard -> published
    assert r2["bucket"] == "published" and api2.ops("PATCH"), r2["owner_reason"]


@pytest.mark.parametrize("cat,text", [("sports", "Avalanche on Everest leaves climbers stranded near the camp"),
                                      ("entertainment", "A celebrity died after a long illness"),
                                      ("sports", "Cricketer arrested over a fraud case")])
def test_hard_terms_in_sports_and_entertainment_are_held_for_the_owner(tmp_path, cat, text):
    art = tr.bot_article("e1", slug="hard-e1", createdAt=tr.ago(3), category=cat, title=text, content=body(text + ", officials said."))
    llm = tr.FakeLLM(review_bot_claims=claims_ok(), judge_freshness={})
    r, api = review(tmp_path, art, llm, hard=False)
    assert r["decision"] == "hold" and not api.ops("PATCH") and r["bucket"] in ("awaiting_owner", "not_recommended")
    assert r["owner_reason"].startswith("Sensitive topic")


def test_model_topic_class_disaster_holds(tmp_path):
    art = tr.bot_article("m1", slug="calm-m1", createdAt=tr.ago(3), title="Calm district update", excerpt="A district update.",
                         content=body("A strong Kathmandu valley update arrived on Monday, officials said."))
    r, api = review(tmp_path, art, tr.FakeLLM(review_bot_claims=claims_ok("disaster"), judge_freshness={}), hard=False)
    assert r["decision"] == "hold" and not api.ops("PATCH") and "topic_class=disaster" in r["owner_reason"]


# ---- path matching + exact hosts ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("url,ok", [
    ("https://www.setopati.com/kala/9", True), ("https://www.setopati.com/kala", True), ("https://www.setopati.com/Kala/9", True),
    ("https://www.setopati.com//kala//9", True), ("https://www.setopati.com/kalakar-politics/x", False),
    ("https://www.setopati.com/entertainmentnews/x", False), ("https://www.setopati.com/entertainment/x", True),
    ("https://www.setopati.com/entertainment/../politics/x", False), ("https://www.setopati.com/entertainment/%2e%2e/politics", False),
    ("https://www.setopati.com/entertainment/%252e%252e/politics", False), ("https://www.setopati.com/politics/kala/x", False),
    ("https://www.onlinekhabar.com/content/entertainment/x", True), ("https://www.onlinekhabar.com/entertainmentx", False),
    ("https://news.setopati.com/kala/9", False),                     # exact host only
    ("https://www.ratopati.com/entertainment/s1", True), ("https://news.ratopati.com/entertainment/s1", False),
    ("https://www.ratopati.com/politics/s1", False),
])
def test_entertainment_path_and_host_matching(url, ok):
    assert (sp.evidence_tier(url, C, "entertainment", ALLOW) == 3) is ok


def test_config_keeps_every_never_auto_term():
    """Lock: deleting a sensitive term from campaign.yaml must fail a test (risk review 2026-12-07)."""
    import yaml
    from pathlib import Path
    from tests.conftest import NEW_NEVER_AUTO_TERMS
    cfg = yaml.safe_load((Path(__file__).resolve().parent.parent / "config" / "campaign.yaml").read_text(encoding="utf-8"))
    terms = set(cfg["review"]["never_auto_terms"])
    required = set(NEW_NEVER_AUTO_TERMS) | {"passed away", "passes away", "pass away", "demise", "निधन",
                                           "death", "died", "dead", "kill", "murder", "arrest", "accident"}
    assert required <= terms, sorted(required - terms)
