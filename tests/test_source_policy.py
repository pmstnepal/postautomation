"""Per-category source policy (owner decision 2026-12-07): gather, publish gate, verifier, reviewer (offline)."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, core_facts as cf, publisher, source_gatherer as sg, source_policy as sp, verifier  # noqa: E402
from tests import test_reviewer as tr  # noqa: E402
from tests.seo_fixture import GOOD_SEO  # noqa: E402
from tests.test_reviewer import patch_sources  # noqa: E402,F401


def cfg(**o):
    return cfgmod.load_config(None, o, env={})


C = cfg()
ALLOW = sg.build_allowlist(C)
FILM_PORTALS = ["thuloparda.com", "artistkhabar.com", "abfilmy.com", "cinepati.com", "lensnepal.com", "thefilmnepal.com", "thecinemanepal.com",
                "nepalfilminsider.com", "filmykhabar.com", "cinepatra.com", "merofilm.com", "cinemaghar.com"]


def src(url, tier, text="story text", **kw):
    return dict({"url": url, "domain": sg.registrable_domain(url), "tier": tier, "publisher": "P", "text": text, "date": None}, **kw)


# ---- evidence tiers ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("url,cat,tier", [
    ("https://www.onlinekhabar.com/entertainment/film-1", "entertainment", 3),
    ("https://www.onlinekhabar.com/content/entertainment/x", "entertainment", 3),
    ("https://www.onlinekhabar.com/politics/x", "entertainment", None),                 # path rule
    ("https://www.ratopati.com/entertainment/story-1", "entertainment", 3),
    ("https://www.ratopati.com/story/1", "entertainment", None),                      # story URLs carry no section: not trusted
    ("https://news.ratopati.com/entertainment/1", "entertainment", None),            # other subdomains are not trusted
    ("https://www.setopati.com/kala/9", "entertainment", 3),
    ("https://www.setopati.com/politics/9", "entertainment", None),
    ("https://www.ratopati.com/story/1", "nepal-news", None),                           # tier 3 never counts for news ...
    ("https://www.setopati.com/kala/9", "sports", None),                                # ... or sports
    ("https://www.ratopati.com/story/1", "housing-rental", None),
    ("https://icc-cricket.com/news/1", "sports", 2),
    ("https://www.the-anfa.com/x", "sports", 2),
    ("https://icc-cricket.com/news/1", "nepal-news", None),                             # official sports bodies: sports only
    ("https://icc-cricket.com/news/1", "entertainment", None),
    ("https://reuters.com/a", "nepal-news", 1), ("https://reuters.com/a", "sports", 1), ("https://reuters.com/a", "entertainment", 1),
    ("https://english.ratopati.com/a", "nepal-news", 2),
])
def test_evidence_tier(url, cat, tier):
    assert sp.evidence_tier(url, C, cat, ALLOW) == tier


# ---- required sources -----------------------------------------------------------------------------------------------------------

def topic(cat, cls=None, title="Community event in Dallas", **kw):
    return dict({"category": cat, "topic": title, "search_query": title, "topic_class": cls}, **kw)


@pytest.mark.parametrize("t,sources,need", [
    (topic("entertainment"), [src("https://www.ratopati.com/entertainment/a", 3)], 1),
    (topic("sports"), [src("https://icc-cricket.com/a", 2)], 1),
    (topic("nepal-news", "community"), [src("https://reuters.com/a", 1)], 1),                       # soft + tier 1
    (topic("nepal-news", "events"), [src("https://mofa.gov.np/a", 2)], 1),                          # soft + official
    (topic("nepal-news", "culture"), [src("https://nepalitimes.com/a", 2)], 1),                     # soft, tier 2 only (Flow v3: 1)
    (topic("nepal-news", "politics"), [src("https://reuters.com/a", 1)], 1),                        # hard
    (topic("nepal-news", "disaster"), [src("https://reuters.com/a", 1)], 1),
    (topic("nepal-news", "community", title="Man died in crash"), [src("https://reuters.com/a", 1)], 1),   # never-auto term
    (topic("nepal-news", None), [src("https://reuters.com/a", 1)], 1),                              # unknown class = hard
    (topic("housing-rental"), [], 1),                                                               # other categories: global
])
def test_required_per_category(t, sources, need):
    assert sp.required(C, t, sources)[0] == need


def test_policy_off_falls_back_to_min_sources():
    off = cfg(source_policy=None)
    assert sp.required(off, topic("entertainment"), [])[0] == 1 and sp.evidence_tier("https://www.ratopati.com/a", off, "entertainment", ALLOW) is None


# ---- gather ----------------------------------------------------------------------------------------------------------------------------

def entry(url):
    host = url.split("/")[2]
    return {"link": url, "title": "Story - " + host, "source": {"title": host, "href": f"https://{host}"}}


def gather(t, urls, texts=None, cfg_=None):
    c = cfg_ or C
    texts = texts or {}
    import pipeline.source_gatherer as g
    old = g.extract_source
    g.extract_source = lambda url, html, cap: {"url": url, "domain": g.registrable_domain(url), "title": "t", "publisher": "P", "date": None,
                                               "text": texts.get(url, f"{t['topic']} Unique text for {url} " * 30)}
    try:
        diag = {}
        out = g.gather_topic(dict(t, search_query="q"), c, g.build_allowlist(c), fetch=lambda u: (u, "<html/>"),
                             news_search=lambda q, h: [entry(u) for u in urls], decode=lambda l: l, stats=g.new_resolve_stats(), diag=diag)
        return out, diag
    finally:
        g.extract_source = old


def test_gather_entertainment_accepts_one_tier3_source_and_records_the_policy():
    out, _ = gather(topic("entertainment", "other", title="Film"), ["https://www.onlinekhabar.com/entertainment/film-1"])
    assert out and len(out["sources"]) == 1 and out["source_policy_applied"]["required"] == 1
    assert out["source_policy_applied"]["single_source"] is True and out["sources"][0]["tier"] == 3


def test_gather_tier3_is_rejected_for_news_and_sports():
    url = "https://www.ratopati.com/story/1"
    for cat in ("nepal-news", "sports"):
        out, diag = gather(topic(cat, "community"), [url])
        assert out is None and diag["usable"] == []


def test_gather_sports_official_one_source_ok_and_hard_news_needs_two():
    assert gather(topic("sports", "other", title="Match"), ["https://icc-cricket.com/news/1"])[0]
    out, diag = gather(topic("nepal-news", "politics", title="Minister resigns"), ["https://reuters.com/a"])
    assert out and out["source_policy_applied"]["required"] == 1 and out["source_policy_applied"]["hard"] is True   # Flow v3: 1 source, owner approval
    out, _ = gather(topic("nepal-news", "politics", title="Minister resigns"), ["https://reuters.com/a", "https://bbc.com/b"])
    assert out and len(out["sources"]) == 2 and out["source_policy_applied"]["required"] == 1


def test_gather_soft_news_one_tier1_ok_one_tier2_not():
    assert gather(topic("nepal-news", "community"), ["https://reuters.com/a"])[0]
    assert gather(topic("nepal-news", "community"), ["https://nepalitimes.com/a"])[0]   # Flow v3: one allowlisted source is enough


def test_wire_copies_still_count_once_for_hard_news():
    same = "Associated Press report. " + "The identical wire story about the minister and the vote. " * 40
    urls = ["https://apnews.com/a", "https://nzherald.co.nz/b"]
    out, diag = gather(topic("nepal-news", "politics", title="Minister resigns"), urls, texts={u: same for u in urls})
    assert out and len(out["sources"]) == 1      # wire copies still count once


# ---- publish gate + verifier ---------------------------------------------------------------------------------------------------------------

def article_for(cat, sources, cls=None, html="<p>Kathmandu quake news. The film opened.</p>"):
    t = {"topic": "T", "category": cat, "focus_keyword": "k", "topic_class": cls, "independent_groups": len(sources), "sources": sources}
    return {"topic": t, "draft": {"title": "Kathmandu quake news", "excerpt": "Kathmandu quake", "html": html, "problems": [],
                                  "seo": dict(GOOD_SEO), "tags": list(GOOD_SEO["keywords"])},
            "verification": {"quality_score": 99, "claims_verified": True, "flags": []}}


def gate(art):
    p = publisher.build_payload(C, art, {}, "pending")
    return publisher.gate_check(C, art, {"T": {"verdict": "NEW"}}, p, ALLOW, {})


def s_(url, text="Kathmandu quake news. The film opened."):
    return {"url": url, "domain": sg.registrable_domain(url), "publisher": "P", "text": text, "date": None}


def test_gate_per_category():
    assert gate(article_for("entertainment", [s_("https://www.onlinekhabar.com/entertainment/f")])) is None
    assert "not on the allowlist for sports" in gate(article_for("sports", [s_("https://www.onlinekhabar.com/entertainment/f")]))
    assert "not on the allowlist for nepal-news" in gate(article_for("nepal-news", [s_("https://www.ratopati.com/entertainment/x")], "community"))
    assert gate(article_for("sports", [s_("https://icc-cricket.com/a")])) is None
    assert gate(article_for("nepal-news", [s_("https://reuters.com/a")], "community")) is None
    assert gate(article_for("nepal-news", [s_("https://reuters.com/a")], "politics")) is None      # Flow v3: 1 source ok (owner approval later)
    assert gate(article_for("nepal-news", [s_("https://nepalitimes.com/a")], "culture")) is None
    assert "not on the allowlist" in gate(article_for("nepal-news", [s_("https://example.org/a")], "culture"))
    assert gate(article_for("nepal-news", [s_("https://reuters.com/a"), s_("https://bbc.com/b")], "politics")) is None


def test_verifier_single_source_needs_every_number_claimed():
    class L:
        def call_tool(self, *a, **k):
            return {"claims": [{"index": 0, "verdict": "supported", "supporting_source_idx": [0], "note": ""}],
                    "scores": {k_: 90 for k_ in verifier.LENSES}, "flags": [], "new_fact_checks": [], "repeated_fraction": None}
    t = {"topic": "T", "focus_keyword": "k", "category": "entertainment",
         "sources": [s_("https://www.ratopati.com/a", "The film earned 500 million rupees in Kathmandu.")]}
    draft = {"title": "t", "html": "<p>The film earned 500 million rupees in Kathmandu.</p>",
             "claims": [{"text": "The film earned", "source_idx": 0}], "problems": [], "seo": {}}
    v = verifier.verify_article(L(), C, t, draft)
    assert v["single_source"] is True and v["unclaimed"] and v["claims_verified"] is False
    draft["claims"] = [{"text": "The film earned 500 million rupees in Kathmandu", "source_idx": 0}]
    assert verifier.verify_article(L(), C, t, draft)["claims_verified"] is True


# ---- Nepali source: translation keeps facts ---------------------------------------------------------------------------------------------------

NE_SRC = [{"text": 'पुष्पकमल दाहाल ले काठमाडौंमा ५० हजार जनालाई सम्बोधन गरे। उनले "हामी सँगै छौं" भने। शनिबार ७ बजे कार्यक्रम सुरु भयो।',
           "date": "2026-03-20"}]


def test_nepali_source_numbers_and_places_are_checked_names_and_quotes_go_to_the_owner():
    c = cf.corpus_for_sources(NE_SRC)
    assert c.nepali is True
    ok = cf.check_fields({"content": "<p>Pushpa Kamal Dahal addressed 50,000 people in Kathmandu. \"We are together\" he said.</p>"},
                         c, include_dates=False)
    assert {f["severity"] for f in ok} == {"translated"} and cf.refusal_reason(ok) is None and not cf.unresolved(ok)
    bad = cf.check_fields({"content": "<p>Pushpa Kamal Dahal addressed 60,000 people in Lalitpur.</p>"}, c, include_dates=False)
    assert {f["kind"] for f in bad if f["severity"] == "refuse"} == {"number", "place"}       # facts stay exact


def test_translated_names_make_the_bot_post_wait_for_the_owner():
    g = [tr.rv.gate("owner_check_names", False, "names/quotes translated from a Nepali source: Pushpa Kamal Dahal")]
    r = {"decision": "hold", "decision_reason": "x", "gates": g, "author_type": "bot", "model": {}, "no_publish": True, "no_publish_ok": True,
         "check_summary": {"supported": 2, "total": 2, "unsupported": [], "contradicted": [], "fixes": []}, "fixes": []}
    b, why = tr.rv.bucket_for(None, r)
    assert b == "awaiting_owner" and why.startswith("Needs your check") and "Independent check: 2/2" in why


def _tr_findings(match):
    return [{"kind": "name", "severity": "translated", "match": match, "found": "Chiranjeevi", "where": "content"}]


def _gates():
    return [tr.rv.gate("claims", True, "all 19 sentences supported"), tr.rv.gate("facts", True, "ok")]


def _rep(gates, hard=False):
    return {"decision": "hold", "decision_reason": "x", "gates": gates, "author_type": "bot", "model": {}, "no_publish": True,
            "no_publish_ok": True, "check_summary": {"supported": 19, "total": 19, "unsupported": [], "contradicted": [], "fixes": []}, "fixes": []}


MODEL_OK = {"claims": [{"verdict": "supported", "sentence": "s"}] * 19}


def test_translated_names_matched_and_all_supported_do_not_hold():
    left = tr.rv.translated_needing_owner(_tr_findings("similar"), MODEL_OK, _gates())
    assert left == []
    b, _ = tr.rv.bucket_for(None, dict(_rep(_gates()), decision="publish", published=True))
    assert b != "awaiting_owner"


def test_translated_name_unmatched_or_check_failed_still_holds():
    for fs, model in [(_tr_findings("missing"), MODEL_OK), (_tr_findings("similar"), {"claims": []}),
                      (_tr_findings("similar"), {"claims": [{"verdict": "unsupported"}]})]:
        left = tr.rv.translated_needing_owner(fs, model, _gates())
        assert left
        g = _gates() + [tr.rv.gate("owner_check_names", False, "x")]
        b, _ = tr.rv.bucket_for(None, _rep(g))
        assert b == "awaiting_owner"


def test_hard_news_with_translated_names_all_ok_still_awaits_owner():
    assert tr.rv.translated_needing_owner(_tr_findings("similar"), MODEL_OK, _gates()) == []
    g = _gates() + [tr.rv.gate("never_auto_topic", False, "hard news")]
    b, why = tr.rv.bucket_for(None, _rep(g))
    assert b == "awaiting_owner" and why.startswith("Sensitive topic")


# ---- reviewer uses the same policy ---------------------------------------------------------------------------------------------------------------

def loaded(url, tier, text="x " * 40):
    return dict(src(url, tier, text), loaded=True, error=None, allowlisted=True, label="P")


def test_reviewer_sources_gate_follows_the_category_policy(tmp_path):
    env, _ = tr.make_env(cfgmod.load_config(None, {}), tmp_path, [], tr.FakeLLM(), enforce=False)
    ent = tr.rv.sources_gate(env, [loaded("https://www.ratopati.com/entertainment/a", 3)], {"category": "entertainment", "title": "Film"})
    assert ent["ok"] and "need 1" in ent["detail"]
    hard = tr.rv.sources_gate(env, [loaded("https://reuters.com/a", 1)], {"category": "nepal-news", "title": "Minister resigns in vote"})
    assert hard["ok"] and "need 1" in hard["detail"]
    forced = tr.rv.sources_gate(env, [loaded("https://reuters.com/a", 1)], {"category": "nepal-news", "title": "Community dinner"}, True)
    assert forced["ok"]                                              # hard needs only 1 source now (owner approval is separate)
    soft = tr.rv.sources_gate(env, [loaded("https://reuters.com/a", 1)], {"category": "nepal-news", "title": "Community dinner"}, False)
    assert soft["ok"]
    foot = tr.rv.load_footer_sources(env, {"sources": [{"url": "https://www.ratopati.com/entertainment/a", "label": "R"}]}, "entertainment")
    assert foot[0]["allowlisted"] is True and foot[0]["tier"] == 3
    foot = tr.rv.load_footer_sources(env, {"sources": [{"url": "https://www.ratopati.com/a", "label": "R"}]}, "nepal-news")
    assert foot[0]["allowlisted"] is False


def test_human_corroboration_uses_the_category_minimum(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(tr.rv.source_gatherer, "gather_topic", lambda t, *a, **k: seen.update(t=t) or None)
    llm = tr.FakeLLM(review_human_claims={"claims": [{"claim": "festival opens", "quote": "festival opens in Dallas on Saturday",
                                                      "importance": "key"}], "search_query": "Dallas festival", "topic_class": "none",
                                          "flags": []})
    env, _ = tr.make_env(cfgmod.load_config(None, {}), tmp_path, [], llm, enforce=False)
    art = tr.human_article("h1", category="entertainment")
    art["content"] = "<p>The Nepali film festival opens in Dallas on Saturday with 20 films.</p>"
    tr.rv.human_model_check(env, art)
    assert seen["t"]["category"] == "entertainment" and seen["t"]["topic_class"] == "community"


# ---- locks ----------------------------------------------------------------------------------------------------------------------------------------

def test_policy_config_lock():
    s = C["source_policy"]
    assert s["entertainment"]["min_sources"] == 1 and s["sports"]["min_sources"] == 1
    assert s["nepal_news_soft"]["min_sources"] == 1 and s["nepal_news_hard"]["min_sources"] == 1 and s["entertainment_tier"] == 3
    assert [e["domain"] for e in s["entertainment_sources"]] == ["onlinekhabar.com", "ratopati.com", "setopati.com", *FILM_PORTALS]
    assert s["sports_official_sources"] == ["icc-cricket.com", "cricketnepal.org.np", "the-anfa.com"]
    assert C["min_sources"] == 1 and C["max_trust_tier"] == 2
    assert "ratopati.com" not in C["source_allowlist"] and "setopati.com" not in C["source_allowlist"]      # tier 3 is NOT the allowlist
