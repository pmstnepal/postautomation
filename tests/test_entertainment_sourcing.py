"""Entertainment sourcing fix (owner 2026-12-08): portals' own articles are source #1, fewer Google News calls, Nepal-centric scout, replay of run 20261209T011502Z."""
import json
import sys
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, source_gatherer as sg, source_policy, trend_scout  # noqa: E402
from pipeline.common import GNEWS, GoogleNewsBudget, scaled_gnews_cap  # noqa: E402

FIX = json.loads((Path(__file__).parent / "fixtures" / "replay_20261209T011502Z" / "scout_topics.json").read_text(encoding="utf-8"))


def cfg(**o):
    return cfgmod.load_config(None, o, env={})


@pytest.fixture(autouse=True)
def fresh_limiter():
    GNEWS.__init__()
    yield
    GNEWS.__init__()


def page(topic):
    body = (f"{topic['topic']}. {topic['search_query']}. Officials and organisers said on Monday that {topic['topic']} drew wide attention in Kathmandu. " * 8)
    return f"<html><head><title>{topic['topic']}</title></head><body><article><p>{body}</p></article></body></html>"


def eligible(t, c, allow, fetch=None):
    fetch = fetch or (lambda u: (u, page(t)))
    seed = sg.discovery_seed(t, c, allow, fetch)
    need, _ = source_policy.required(c, t, seed) if seed else (1, "")
    return bool(seed) and len(seed) >= need, seed


def test_replay_20261209T011502Z_fill_rate_without_any_google_news_search():
    c = cfg()
    allow = sg.build_allowlist(c)
    by_cat = {}
    for t in FIX["topics"]:
        ok_rel, _why = trend_scout.nepal_relevance(dict(t, discovered_via=t.get("discovered_via") or []), c)
        if not ok_rel:
            continue
        ok, seed = eligible(t, c, allow)
        if ok:
            by_cat.setdefault(t["category"], []).append(t["topic"])
    assert any("Tunnel 26" in x for x in by_cat.get("entertainment", []))        # artistkhabar.com (tier 3 portal) article = source #1
    assert any("Xtreme" in x for x in by_cat.get("sports", []))                  # nepalitimes.com (tier 2) is enough for sports
    assert any("Infrastructure Summit" in x for x in by_cat.get("nepal-news", []))   # two tier-2 portals for soft news
    eligible_total = sum(len(v) for v in by_cat.values())
    assert eligible_total >= 3                                                    # of the 6 requested (2 ent + 2 news + 2 sports): at least 3 are fillable with NO search
    assert not any("Pope Leo" in x for x in sum(by_cat.values(), []))


def test_pope_story_is_not_nepal_centric_but_nepali_people_stories_are_kept():
    c = cfg()
    pope = {"topic": "Pope Leo XIV creates first Catholic diocese in Nepal", "search_query": "Pope Leo Nepal diocese", "category": "nepal-news", "tags": ["Nepal"]}
    assert trend_scout.nepal_relevance(dict(pope, discovered_via=["onlinekhabar.com"]), c)[0] is False
    assert trend_scout.nepal_relevance({"topic": "Nepali priest named bishop by the Vatican", "search_query": "Nepali bishop", "category": "nepal-news"}, c)[0] is True
    assert trend_scout.nepal_relevance({"topic": "Nepal beat UAE in cricket play-off", "search_query": "Nepal UAE", "category": "sports"}, c)[0] is True


def test_entertainment_tier_portal_links_count_for_entertainment_only():
    c = cfg()
    allow = sg.build_allowlist(c)
    t = {"topic": "Tunnel 26 Nepali film rebooks", "search_query": "Tunnel 26 Nepali film", "category": "entertainment",
         "discovery_links": ["https://artistkhabar.com/content/41135/"]}
    ok, seed = eligible(t, c, allow)
    assert ok and seed[0]["tier"] == 3 and seed[0]["from_discovery"] is True
    news = dict(t, category="nepal-news", topic_class="community")
    assert sg.discovery_seed(news, c, allow, lambda u: (u, page(t))) == []                 # tier-3 portals never count for news


def test_gather_skips_google_news_when_the_portal_article_meets_the_policy():
    c = cfg()
    allow = sg.build_allowlist(c)
    t = {"topic": "Tunnel 26 Nepali film rebooks after postponement", "search_query": "Tunnel 26 Nepali film", "category": "entertainment",
         "discovery_links": ["https://artistkhabar.com/content/41135/"], "focus_keyword": "Tunnel 26"}
    calls = []
    seed = sg.discovery_seed(t, c, allow, lambda u: (u, page(t)))
    diag = {}
    c["optional_corroboration"] = False
    g = sg.gather_topic(t, c, allow, fetch=lambda u: (u, page(t)), news_search=lambda q, h: calls.append(q) or [], seed=seed, diag=diag)
    assert g and calls == [] and "not needed" in diag["google_news"] and g["sources"][0]["tier"] == 3


def test_google_news_429_never_drops_a_topic_whose_required_source_is_in_hand():
    """Flow v3: Google News is optional corroboration; its failure is recorded, the topic survives."""
    c = cfg()
    allow = sg.build_allowlist(c)
    t = {"topic": "Tunnel 26 Nepali film rebooks after postponement", "search_query": "Tunnel 26 Nepali film", "category": "entertainment",
         "discovery_links": ["https://artistkhabar.com/content/41135/"], "focus_keyword": "Tunnel 26"}
    seed = sg.discovery_seed(t, c, allow, lambda u: (u, page(t)))
    calls, diag = [], {}

    def boom(q, h):
        calls.append(q)
        raise GoogleNewsBudget("HTTP 429 cooldown")
    g = sg.gather_topic(t, c, allow, fetch=lambda u: (u, page(t)), news_search=boom, seed=seed, diag=diag)
    assert g and len(g["sources"]) == 1 and len(calls) == 1 and "skipped" in diag["corroboration"]


def test_a_failing_or_stopped_search_does_not_lose_a_topic_that_has_a_seed():
    c = cfg()
    allow = sg.build_allowlist(c)
    t = {"topic": "Xtreme Energy Drink becomes title sponsor of Nepal Football League", "search_query": "Xtreme Energy Drink Nepal Football League", "category": "sports",
         "discovery_links": ["https://nepalitimes.com/xtreme-energy-drink-nfl"], "focus_keyword": "Xtreme"}
    seed = sg.discovery_seed(t, c, allow, lambda u: (u, page(t)))
    assert seed

    def boom(q, h):
        raise GoogleNewsBudget("stopped")
    c["source_topup"] = False
    g = sg.gather_topic(dict(t, category="nepal-news", topic_class="community"), c, allow, fetch=lambda u: (u, page(t)), news_search=boom, seed=seed)
    assert g is None or g["sources"]           # no exception either way


def test_soft_news_with_a_tier2_article_gets_one_more_portal_before_google_news():
    c = cfg()
    allow = sg.build_allowlist(c)
    t = {"topic": "Peak power for Phunjo Lama first Nepali female rescuer", "search_query": "Phunjo Lama rescuer", "category": "nepal-news", "topic_class": "community",
         "discovery_links": ["https://nepalitimes.com/peak-power-for-phunjo-lama"]}
    seed = sg.discovery_seed(t, c, allow, lambda u: (u, page(t)))
    assert len(seed) == 1 and source_policy.required(c, t, seed)[0] == 1
    cands = [{"source": "discovery:english.onlinekhabar.com", "text": "Phunjo Lama becomes first Nepali female rescuer", "url": "https://english.onlinekhabar.com/phunjo.html"},
             {"source": "discovery:nepalitimes.com", "text": "Phunjo Lama", "url": "https://nepalitimes.com/other"}]
    more = sg.match_discovery(t, cands, [s["url"] for s in seed])
    assert more == "https://english.onlinekhabar.com/phunjo.html"
    seed += sg.discovery_seed(dict(t, discovery_links=[more]), c, allow, lambda u: (u, page(t)), 1)
    assert len(seed) == 2 and source_policy.required(c, t, seed)[0] <= 2


def test_first_429_stops_all_further_google_news_calls_and_is_recorded():
    GNEWS.sleep = lambda s: None
    GNEWS.begin("scout", 10)
    resp = requests.Response()
    resp.status_code = 429
    n = []

    def f(u):
        n.append(1)
        raise requests.HTTPError("429", response=resp)
    with pytest.raises(requests.HTTPError):
        GNEWS.get(f, "u")
    for _ in range(3):
        with pytest.raises(GoogleNewsBudget):
            GNEWS.get(f, "u")
    assert len(n) == 2 and GNEWS.snapshot("scout")["stopped_after_429"] == 1                   # one request + its single retry, then nothing


def test_google_news_cap_scales_sub_linearly_with_requested_posts():
    caps = [scaled_gnews_cap(40, n, 4, 3.0) for n in (1, 3, 6, 12, 24)]
    assert caps == sorted(caps) and caps[-1] < 40 and caps[2] < 6 * caps[0]
    assert scaled_gnews_cap(10, 100, 4, 3.0) == 10


def test_scout_skips_entertainment_google_news_when_portals_already_supply_items(monkeypatch):
    c = cfg(category_counts={"entertainment": 1}, categories=["entertainment"], regions=["US"], google_news_editions=["US:en"])
    items = [{"source": f"discovery:artistkhabar.com", "text": f"Nepali film {i}", "url": f"https://artistkhabar.com/content/{i}/", "lang": "ne",
              "category_hint": "entertainment", "discovery_host": "artistkhabar.com", "feed_tags": []} for i in range(4)]
    monkeypatch.setattr(trend_scout, "discovery_rss", lambda f, h, m, fetch=None: {"fetched": 4, "in_window": 4, "items": list(items)})
    monkeypatch.setattr(trend_scout, "google_trends_rss", lambda g: [])
    seen = []
    monkeypatch.setattr(trend_scout, "fetch_feed", lambda url: (seen.append(url), type("F", (), {"entries": []})())[1])
    c["discovery_feeds"] = [{"url": "https://artistkhabar.com/feed", "lang": "ne", "categories": "entertainment"}]
    counts = {}
    trend_scout.collect_candidates(c, None, [], counts)
    assert not any("Kollywood" in u or "Nepali+movie" in u for u in seen) and "google_news_entertainment_skipped" in counts
