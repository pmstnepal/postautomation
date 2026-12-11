"""Regression for the first real discovery run (20261207T173100Z): Tamil 'Kollywood' topics, discovery items lost in the
merge, Google News 429 storms (offline)."""
import sys
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import common, config as cfgmod, shortfall, source_gatherer as sg, trend_scout  # noqa: E402
from pipeline.common import GNEWS, GoogleNewsBudget  # noqa: E402


def cfg(**o):
    return cfgmod.load_config(None, o, env={})


@pytest.fixture(autouse=True)
def fresh_limiter():
    GNEWS.__init__()
    yield
    GNEWS.__init__()


def topic(title, query, cat="entertainment", fit=0.8, **kw):
    t = {"topic": title, "search_query": query, "focus_keyword": "k", "tags": [], "category": cat, "category_fit": fit,
         "source_indexes": [], "score": 70, "youtube_video_id": None, "reason": "r"}
    t.update(kw)
    return t


class L:
    def __init__(self, topics):
        self.topics, self.user = topics, None

    def call_tool(self, model, system, user, *a, **k):
        self.user = user
        return {"topics": self.topics}


# ---- (a) relevance -------------------------------------------------------------------------------------------------------------

TAMIL = [topic("Dhanush's OM trailer gains fast online traction among 2026 Kollywood trailers", "Dhanush OM trailer Kollywood", fit=0.8),
         topic("Censor board muting Ambedkar's name in Makkal Kaavalan film sparks row", "Makkal Kaavalan censor", fit=0.7),
         topic("Manikandan praised for supporting cast-based films at Makkal Kaavalan event", "Manikandan Makkal Kaavalan", fit=0.7)]


def test_the_three_tamil_topics_are_excluded():
    c = cfg(category_counts={"entertainment": 1}, categories=["entertainment"], max_articles_per_run=1)
    excluded = []
    out = trend_scout.score_candidates(L(TAMIL), c, [{"source": "google_news", "text": "x"}], excluded)
    assert out == [] and len(excluded) == 3 and all("reason" in e and "category_fit" not in e for e in excluded)
    assert excluded[0]["reason"].startswith("foreign film") and "not about Nepal" in excluded[1]["reason"]


def test_nepali_topics_and_nepali_site_topics_pass_but_foreign_headline_needs_the_marker_in_the_headline():
    c = cfg()
    ok, _ = trend_scout.nepal_relevance(topic("Nepali singer releases new song", "Nepali song"), c)
    assert ok
    assert trend_scout.nepal_relevance(topic("Bollywood star visits Kathmandu", "Bollywood Kathmandu"), c)[0]       # Nepal angle in headline
    assert not trend_scout.nepal_relevance(topic("Tamil star film row", "Tamil film Nepal"), c)[0]                  # marker only in the query
    assert trend_scout.nepal_relevance(topic("Flood relief delayed", "flood relief", discovered_via=["setopati.com"]), c)[0]
    assert "Nepali Kollywood" in c["category_search_terms"]["entertainment"] and "Kollywood" not in c["category_search_terms"]["entertainment"]


# ---- (b) discovery reaches the scout call -------------------------------------------------------------------------------------------------

def _disc(host, n, trusted=False, ne=True):
    return [{"source": f"discovery:{host}", "text": (f"नेपाल समाचार {host} {i}" if ne else f"English story {host} {i}") +
             (" obituary" if i == 3 else ""), "url": f"https://{host}/a{i}", "lang": "ne" if ne else "en",
             "category_hint": "mixed", "discovery_host": host, "feed_tags": []} for i in range(n)]


def test_discovery_items_reach_the_scout_prompt_and_trusted_links_come_first(monkeypatch):
    c = cfg(max_candidates=20, category_counts={"entertainment": 1}, categories=["entertainment"], regions=["US"],
            discovery_feeds=[{"url": f"https://{h}/feed", "lang": "ne", "categories": "mixed"}
                             for h in ("www.setopati.com", "english.onlinekhabar.com", "www.dcnepal.com", "baahrakhari.com")])
    feeds = {"www.setopati.com": _disc("setopati.com", 6), "english.onlinekhabar.com": _disc("english.onlinekhabar.com", 6, ne=False),
             "www.dcnepal.com": _disc("dcnepal.com", 6), "baahrakhari.com": _disc("baahrakhari.com", 6)}
    monkeypatch.setattr(trend_scout, "discovery_rss", lambda f, h, m, fetch=None: {
        "fetched": 6, "in_window": 6, "items": feeds[f["url"].split("/")[2]]})
    monkeypatch.setattr(trend_scout, "google_trends_rss", lambda g: [])
    monkeypatch.setattr(trend_scout, "google_news_rss", lambda q, h, ed="US:en": [{"source": "google_news", "text": f"{q} {i}"} for i in range(12)])
    disc = {}
    out = trend_scout.collect_candidates(c, None, [], {}, disc)
    d = [x for x in out if x["source"].startswith("discovery:")]
    assert len(out) <= 20 and len(d) >= 8                                                  # a real share of the call, not 6/18
    assert any("नेपाल" in x["text"] and "Nepal" not in x["text"] for x in d)              # Devanagari items bypass include_keywords
    assert not any("obituary" in x["text"] for x in out)                                  # exclude_keywords still apply
    assert d[0]["trusted_link"] is True and d[0]["discovery_host"] == "english.onlinekhabar.com"
    llm = L([topic("Flood relief in Kathmandu", "Nepal flood relief", cat="nepal-news", source_indexes=[out.index(d[0])])])
    res = trend_scout.score_candidates(llm, cfg(), out)
    assert "[link already trusted]" in llm.user and "[lang=ne]" in llm.user and "Prefer topics" in llm.user
    assert res[0]["discovered_via"] == ["english.onlinekhabar.com"] and res[0]["discovery_links"] == [d[0]["url"]]


# ---- (c) Google News politeness ---------------------------------------------------------------------------------------------------------------

def _http_error(code, retry_after=None):
    r = requests.Response()
    r.status_code = code
    if retry_after is not None:
        r.headers["Retry-After"] = str(retry_after)
    return requests.HTTPError(str(code), response=r)


def test_limiter_spaces_requests_and_retries_429_once_with_retry_after():
    sleeps, t = [], {"now": 100.0}
    GNEWS.configure(cfg())
    GNEWS.begin("scout", 10)
    GNEWS.sleep, GNEWS.clock = lambda s: (sleeps.append(round(s, 2)), t.update(now=t["now"] + s)), lambda: t["now"]
    calls = []

    def fetch(url):
        calls.append(url)
        if len(calls) == 2:
            raise _http_error(429, retry_after=3)
        return "ok"
    assert GNEWS.get(fetch, "u1") == "ok"
    assert GNEWS.get(fetch, "u2") == "ok"                       # first try 429 -> waited Retry-After 3 s -> retried once
    assert 3.0 in sleeps and calls == ["u1", "u2", "u2"]
    st = GNEWS.snapshot("scout")
    assert st["rate_limited"] == 1 and st["retried"] == 1 and st["requests"] == 3
    assert any(1.0 <= s <= 1.5 for s in sleeps)                 # the 1.5 s minimum gap was enforced between requests


def test_second_429_raises_and_is_counted_and_other_errors_are_not_retried():
    GNEWS.sleep = lambda s: None
    GNEWS.begin("gather", 10)
    n = []
    with pytest.raises(requests.HTTPError):
        GNEWS.get(lambda u: (n.append(1), (_ for _ in ()).throw(_http_error(429)))[1], "u")
    assert len(n) == 2 and GNEWS.snapshot("gather")["rate_limited"] == 2
    assert GNEWS.stopped and GNEWS.snapshot("gather")["stopped_after_429"] == 1                  # the first 429 stops further Google News calls
    with pytest.raises(GoogleNewsBudget):
        GNEWS.get(lambda u: 1 / 0, "u")
    GNEWS.stopped = False
    n.clear()
    with pytest.raises(requests.HTTPError):
        GNEWS.get(lambda u: (n.append(1), (_ for _ in ()).throw(_http_error(500)))[1], "u")
    assert len(n) == 1


def test_budget_caps_queries_category_terms_first_and_never_fails_the_run(monkeypatch):
    c = cfg(category_counts={"entertainment": 1}, categories=["entertainment"], discovery_enabled=False, regions=["US"],
            google_news_editions=["US:en", "NP:en"], google_news_max_queries=3)
    GNEWS.begin("scout", 3)
    GNEWS.sleep = lambda s: None
    seen = []
    monkeypatch.setattr(trend_scout, "google_trends_rss", lambda g: [])
    monkeypatch.setattr(trend_scout, "fetch_feed", lambda url: (seen.append(url), type("F", (), {"entries": []})())[1])
    counts, errors = {}, []
    trend_scout.collect_candidates(c, None, errors, counts)
    assert len(seen) == 3 and "Nepali+Kollywood" in seen[0] and "Nepali+movie" in seen[1]      # category terms before shared keywords
    assert "budget" in counts["google_news_budget_exhausted"] and errors == []
    assert GNEWS.snapshot("scout")["over_cap_skipped"] == 1


def test_gather_search_shares_the_limiter(monkeypatch):
    GNEWS.sleep = lambda s: None
    GNEWS.begin("gather", 1)
    monkeypatch.setattr(sg, "fetch_feed", lambda url: type("F", (), {"entries": [{"link": url, "title": "t"}]})())
    out = sg.search_editions("q", 48, ["US:en", "NP:en"])
    assert len(out) == 1 and GNEWS.snapshot("gather")["requests"] == 1 and GNEWS.snapshot("gather")["over_cap_skipped"] == 1


def test_new_config_defaults():
    c = cfg()
    assert (c["google_news_min_interval_s"], c["google_news_max_queries"], c["google_news_max_gather_queries"],
            c["google_news_retry_after_cap_s"]) == (1.5, 16, 40, 10)
    assert "nepal" in c["nepal_relevance_terms"] and c["min_sources"] == 1 and c["max_trust_tier"] == 2


# ---- (d) shortfall wording --------------------------------------------------------------------------------------------------------------------

def test_shortfall_says_rate_limited_by_google_news():
    g = {"topics": [], "google_news": {"rate_limited": 4},
         "dropped": [{"topic": "Film news", "category": "entertainment",
                      "reason": "gather error: HTTPError: 429 Client Error: Too Many Requests for url: https://news.google.com/rss/search"}]}
    s = {"topics": [], "google_news": {"rate_limited": 3, "over_cap_skipped": 2}}
    sf = shortfall.build({"counts": {"entertainment": 1}}, s, g, {}, {}, {"results": []})
    rs = [r["reason"] for r in sf["entertainment"]["reasons"]]
    assert any(r.startswith("rate-limited by Google News (HTTP 429)") for r in rs)
    assert any("Google News rate-limited the scouting search" in r for r in rs)
