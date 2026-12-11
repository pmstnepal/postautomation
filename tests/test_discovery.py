"""Topic discovery feeds, per-category search terms and the (owner-locked) trust policy (offline)."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, source_gatherer as sg, trend_scout  # noqa: E402
from pipeline.common import RunContext  # noqa: E402
from pipeline.trend_scout import discovery_rss as REAL_DISCOVERY  # noqa: E402  (conftest patches the module attribute)


def cfg(**o):
    return cfgmod.load_config(None, o, env={})


NOW = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)


def rfc(hours_ago):
    from email.utils import format_datetime
    from datetime import timedelta
    return format_datetime(NOW - timedelta(hours=hours_ago))


def rss(items):
    body = "".join(f"<item><title>{t}</title><link>{l}</link><pubDate>{rfc(h)}</pubDate><description>&lt;p&gt;{d}&lt;/p&gt;</description>"
                   + "".join(f"<category>{c}</category>" for c in cats) + "</item>" for t, l, h, d, cats in items)
    return f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>'


NE = rss([("काठमाडौंमा बाढी पीडितलाई राहत", "https://www.setopati.com/a1", 3, "बाढी पीडित", ["समाचार"]),
          ("पुरानो समाचार", "https://www.setopati.com/old", 400, "old", []),
          ("नेपाल क्रिकेट टोली घोषणा", "https://www.setopati.com/a2", 5, "टोली", ["खेलकुद"])])
EN = rss([("Nepal film festival opens in Dallas", "https://english.onlinekhabar.com/f1", 2, "Festival <b>news</b>", ["Entertainment"]),
          ("Second item", "https://english.onlinekhabar.com/f2", 2, "s", []), ("Third item", "https://english.onlinekhabar.com/f3", 2, "s", [])])


# ---- feed parsing ----------------------------------------------------------------------------------------------------------------

def test_nepali_feed_parsing_recency_and_fields():
    out = REAL_DISCOVERY({"url": "https://www.setopati.com/feed", "lang": "ne", "categories": "mixed"}, 48, 6, lambda u: (u, NE))
    assert out["fetched"] == 3 and out["in_window"] == 2 and len(out["items"]) == 2          # the 400 h old item is dropped
    it = out["items"][0]
    assert it["lang"] == "ne" and it["discovery_host"] == "setopati.com" and it["source"] == "discovery:setopati.com"
    assert it["text"].startswith("काठमाडौंमा बाढी") and it["feed_tags"] == ["समाचार"] and it["url"] == "https://www.setopati.com/a1"


def test_english_feed_parsing_caps_items_and_strips_html():
    out = REAL_DISCOVERY({"url": "https://english.onlinekhabar.com/feed", "lang": "en", "categories": "mixed"}, 48, 2, lambda u: (u, EN))
    assert len(out["items"]) == 2 and out["in_window"] == 3 and "<b>" not in out["items"][0]["text"]
    assert out["items"][0]["feed_tags"] == ["Entertainment"] and out["items"][0]["category_hint"] == "mixed"


def test_feed_failure_is_non_fatal_and_recorded(monkeypatch):
    c = cfg(include_keywords=[], regions=[], discovery_feeds=[{"url": "https://bad.example/feed", "lang": "ne", "categories": "mixed"},
                                                              {"url": "https://english.onlinekhabar.com/feed", "lang": "en", "categories": "mixed"}])

    def fake(feed, hours, max_items, fetch=None):
        if "bad.example" in feed["url"]:
            raise ConnectionError("reset by peer https://x?key=SECRET")
        return REAL_DISCOVERY(feed, hours, max_items, lambda u: (u, EN))
    monkeypatch.setattr(trend_scout, "discovery_rss", fake)
    disc, counts = {}, {}
    out = trend_scout.collect_candidates(c, None, [], counts, disc)
    assert disc["feed_errors"][0]["feed"] == "https://bad.example/feed" and "SECRET" not in disc["feed_errors"][0]["error"]
    assert any(x["source"] == "discovery:english.onlinekhabar.com" for x in out)
    assert counts["discovery:english.onlinekhabar.com"] == {"fetched": 3, "in_window": 3, "used": 3}


# ---- scout: Nepali items, discovered_via -----------------------------------------------------------------------------------------------

def _scout_topic(**kw):
    t = {"topic": "Flood relief in Kathmandu", "search_query": "Nepal flood relief", "focus_keyword": "flood relief", "tags": [],
         "category": "nepal-news", "category_fit": 0.9, "source_indexes": [0, 99, True], "score": 80, "youtube_video_id": None,
         "reason": "r"}
    t.update(kw)
    return t


def test_nepali_candidates_get_english_instructions_and_discovered_via():
    cands = [{"source": "discovery:setopati.com", "text": "काठमाडौंमा बाढी", "url": "https://www.setopati.com/a1", "lang": "ne",
              "category_hint": "mixed", "discovery_host": "setopati.com", "feed_tags": ["समाचार"]},
             {"source": "news", "text": "other"}]

    class L:
        def call_tool(self, model, system, user, *a, **k):
            self.user = user
            return {"topics": [_scout_topic()]}
    llm = L()
    out = trend_scout.score_candidates(llm, cfg(), cands)
    assert "[lang=ne]" in llm.user and "ENGLISH" in llm.user and "[hint=mixed]" in llm.user and "[tags: समाचार]" in llm.user
    assert out[0]["discovered_via"] == ["setopati.com"] and out[0]["discovery_links"] == ["https://www.setopati.com/a1"]
    assert "source_indexes" not in out[0]


# ---- gather: a discovery link is evidence only when allowlisted ---------------------------------------------------------------------------

def test_discovery_link_is_evidence_only_if_allowlisted(tmp_path, monkeypatch):
    c = cfg()
    ctx = RunContext("d", c, tmp_path)
    ctx.write("scout", {"topics": [{"topic": "T", "search_query": "q", "category": "nepal-news",
                                    "discovery_links": ["https://www.setopati.com/a1", "https://english.ratopati.com/story-1"]}]})
    fetched, seeds = [], []
    monkeypatch.setattr(sg, "fetch_html", lambda u: (fetched.append(u), (u, "<html/>"))[1])
    monkeypatch.setattr(sg, "extract_source", lambda url, html, cap: {"url": url, "domain": sg.registrable_domain(url), "title": "t",
                                                                      "publisher": "P", "date": None, "text": "x " * 50})
    monkeypatch.setattr(sg, "gather_topic", lambda t, *a, **k: seeds.append(k.get("seed")) or None)
    sg.run(ctx)
    assert fetched == ["https://english.ratopati.com/story-1"]            # setopati (not allowlisted) was never fetched
    assert [s["url"] for s in seeds[0]] == ["https://english.ratopati.com/story-1"]


# ---- per-category search terms --------------------------------------------------------------------------------------------------------

def _queries(monkeypatch, c):
    qs = []
    monkeypatch.setattr(trend_scout, "google_trends_rss", lambda g: [])
    monkeypatch.setattr(trend_scout, "google_news_rss", lambda q, h, ed="US:en": qs.append(q) or [])
    trend_scout.collect_candidates(c, None, [], {})
    return qs


def test_category_terms_only_for_requested_categories_and_capped(monkeypatch):
    base = dict(regions=["US"], discovery_enabled=False, google_news_editions=["US:en"])
    none = _queries(monkeypatch, cfg(**base))
    assert "Kollywood" not in none and "ANFA" not in none                       # default run: shared keywords only
    sports = _queries(monkeypatch, cfg(category_counts={"sports": 1}, categories=["sports"], **base))
    assert "ANFA" in sports and "Nepal Premier League" in sports and "Kollywood" not in sports and "Nepal TPS" not in sports
    capped = _queries(monkeypatch, cfg(category_counts={"entertainment": 1}, categories=["entertainment"],
                                       max_queries_per_category=2, **base))
    ent = [q for q in capped if q in cfgmod.load_config(None, {})["category_search_terms"]["entertainment"]]
    assert ent == ["Nepali Kollywood", "Nepali movie"]
    both = _queries(monkeypatch, cfg(category_counts={"entertainment": 1, "sports": 1}, categories=["entertainment", "sports"], **base))
    assert len([q for q in both if q in cfgmod.load_config(None, {})["category_search_terms"]["entertainment"]]) <= 8
    assert len(both) == len(set(q.lower() for q in both))                        # deduped


def test_candidate_hint_and_default_terms_present():
    c = cfg()
    assert c["max_queries_per_category"] == 8 and c["discovery_enabled"] is True and c["max_candidates"] == 100
    assert "Nepali concert USA" in c["category_search_terms"]["entertainment"] and "Nepal TPS" in c["category_search_terms"]["nepal-news"]
    assert len(c["discovery_feeds"]) == 23 and {f["lang"] for f in c["discovery_feeds"]} == {"ne", "en"}


# ---- trust policy is locked ----------------------------------------------------------------------------------------------------------

LOCKED_ALLOWLIST = {
    "reuters.com": 1, "apnews.com": 1, "bbc.com": 1, "kathmandupost.com": 1, "myrepublica.nagariknetwork.com": 2,
    "thehimalayantimes.com": 2, "english.onlinekhabar.com": 2, "risingnepaldaily.com": 2, "nepalnews.com": 2,
    "washingtonpost.com": 1, "abcnews.com": 1, "abcnews.go.com": 1, "thecanadianpressnews.ca": 1, "theguardian.com": 1,
    "aljazeera.com": 1, "nzherald.co.nz": 2, "uscis.gov": 1, "state.gov": 1, "travel.state.gov": 1, "np.usembassy.gov": 1,
    "mofa.gov.np": 1, "*.gov.np": 1,
    # owner decision 2026-12-07 (the only additions)
    "english.ratopati.com": 2, "nepalitimes.com": 2, "nepallivetoday.com": 2}


def test_trust_policy_is_locked():
    c = cfg()
    assert dict(c["source_allowlist"]) == LOCKED_ALLOWLIST
    assert c["max_trust_tier"] == 2 and c["min_sources"] == 1
    allow = sg.build_allowlist(c)
    for dom in ("setopati.com", "dcnepal.com", "onlinekhabar.com", "baahrakhari.com", "ekantipur.com"):
        assert sg.tier_for(f"https://www.{dom}/a", allow, 2) is None            # discovery-only sites are never evidence
    for host in ("english.onlinekhabar.com", "english.ratopati.com", "nepalitimes.com", "nepallivetoday.com"):
        assert sg.tier_for(f"https://{host}/a", allow, 2) == 2
    assert c["publisher_names"]["english.ratopati.com"] == "Ratopati English"
    assert c["publisher_names"]["nepalitimes.com"] == "Nepali Times" and c["publisher_names"]["nepallivetoday.com"] == "Nepal Live Today"


def test_english_ratopati_is_trusted_but_the_nepali_site_is_not():
    allow = sg.build_allowlist(cfg())
    assert sg.tier_for("https://english.ratopati.com/story/1", allow, 2) == 2
    assert sg.tier_for("https://www.english.ratopati.com/story/1", allow, 2) == 2
    for u in ("https://ratopati.com/story/1", "https://www.ratopati.com/story/1", "https://evil-english.ratopati.com.example/a"):
        assert sg.tier_for(u, allow, 2) is None
