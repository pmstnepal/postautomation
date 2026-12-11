"""Fetch retries, non-article filter, source top-up, replacement topics, category fit, shortfall explanation (offline)."""
import json
import sys
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, shortfall, source_gatherer as sg, trend_scout  # noqa: E402
from pipeline import run as runmod  # noqa: E402
from pipeline.common import RunContext  # noqa: E402


def cfg(**o):
    return cfgmod.load_config(None, o, env={})


# ---- 1. transient retry ------------------------------------------------------------------------------------------------

@pytest.fixture
def sleeps(monkeypatch):
    got = []
    monkeypatch.setattr(sg.time, "sleep", lambda s: got.append(s))
    sg.configure_fetch(cfg())
    return got


def _http_error(code):
    r = requests.Response()
    r.status_code = code
    return requests.HTTPError(f"{code}", response=r)


def test_retry_recovers_after_connection_errors_with_backoff(monkeypatch, sleeps):
    calls = []

    def once(url, timeout=15, max_redirects=5):
        calls.append(url)
        if len(calls) < 3:
            raise requests.ConnectionError("reset")
        return url, "<html/>"
    monkeypatch.setattr(sg, "_fetch_html_once", once)
    assert sg.fetch_html("https://www.washingtonpost.com/a") == ("https://www.washingtonpost.com/a", "<html/>")
    assert len(calls) == 3 and sleeps == [1.0, 3.0]
    assert sg.FETCH_RETRIES["retries"] == 2 and sg.FETCH_RETRIES["recovered"] == 1


@pytest.mark.parametrize("exc,expect_calls", [(requests.Timeout("t"), 3), (_http_error(503), 3), (_http_error(429), 3),
                                              (_http_error(403), 1), (_http_error(404), 1), (ValueError("x"), 1),
                                              (sg.UnsafeURL("private"), 1)])
def test_retry_only_transient_errors(monkeypatch, sleeps, exc, expect_calls):
    n = []
    monkeypatch.setattr(sg, "_fetch_html_once", lambda *a, **k: (n.append(1), (_ for _ in ()).throw(exc))[1])
    with pytest.raises(type(exc)):
        sg.fetch_html("https://www.washingtonpost.com/a")
    assert len(n) == expect_calls
    if expect_calls == 3:
        assert sg.FETCH_RETRIES["gave_up"][-1]["tries"] == 3 and sg.FETCH_RETRIES["gave_up"][-1]["host"] == "washingtonpost.com"


def test_ssrf_guard_runs_on_every_attempt(monkeypatch, sleeps):
    checked, state = [], {"n": 0}
    monkeypatch.setattr(sg, "assert_safe_url", lambda u: checked.append(u))

    class Resp:
        is_redirect, status_code, headers, encoding = False, 200, {"Content-Type": "text/html"}, "utf-8"

        def raise_for_status(self):
            pass

        def iter_content(self, n):
            return [b"<html>ok</html>"]

        def close(self):
            pass

    def get(url, **k):
        state["n"] += 1
        if state["n"] < 3:
            raise requests.exceptions.SSLError("tls")
        return Resp()
    monkeypatch.setattr(sg.requests, "get", get)
    assert sg.fetch_html("https://example.com/a")[1] == "<html>ok</html>"
    assert len(checked) == 3


# ---- 2. non-article filter -----------------------------------------------------------------------------------------------

ENTRY = {"link": "https://news.google.com/rss/articles/x", "title": "Nepal flood survivors seethe - AP News",
         "source": {"title": "AP News", "href": "https://apnews.com"}}


class FakeIndex:
    def __init__(self, url=None):
        self.url = url

    def lookup(self, domain, title):
        return self.url


def test_video_page_is_skipped_and_counted():
    c = cfg()
    stats, seen = sg.new_resolve_stats(), []
    r = sg.resolve_entry(ENTRY, sg.build_allowlist(c), 2, stats, FakeIndex(), lambda l: "https://apnews.com/video/nepal-flood-b5b1",
                         seen=seen, non_article=sg.non_article_patterns(c))
    assert r is None and stats["skipped_non_article"] == 1
    assert seen[-1]["result"] == "skipped_non_article" and seen[-1]["page"] == "video"


@pytest.mark.parametrize("path", ["gallery/x", "live/x", "podcasts/x", "hub/nepal", "video/x"])
def test_default_patterns_cover_non_article_paths(path):
    assert sg.non_article_kind(f"https://apnews.com/{path}", sg.non_article_patterns(cfg()))
    assert sg.non_article_kind("https://apnews.com/article/nepal-flood-1234", sg.non_article_patterns(cfg())) is None


def test_publisher_article_replaces_video_link():
    c = cfg()
    stats = sg.new_resolve_stats()
    r = sg.resolve_entry(ENTRY, sg.build_allowlist(c), 2, stats, FakeIndex("https://apnews.com/article/nepal-flood-1"),
                         lambda l: "https://apnews.com/video/nepal-flood-b5b1", non_article=sg.non_article_patterns(c))
    assert r and r[1] == "https://apnews.com/article/nepal-flood-1" and stats["resolved_publisher_feed"] == 1


# ---- 3. top-up ----------------------------------------------------------------------------------------------------------------

def _entry(dom, title="Flood remains returned"):
    return {"link": f"https://{dom}/a", "title": f"{title} - {dom}", "source": {"title": dom, "href": f"https://{dom}"}}


@pytest.fixture
def texts(monkeypatch):
    monkeypatch.setattr(sg, "extract_source", lambda url, html, cap: {
        "url": url, "domain": sg.registrable_domain(url), "title": url, "publisher": sg.registrable_domain(url),
        "date": None, "text": f"Flood remains returned: unique story text about {url} " * 20 + url})


def test_topup_runs_once_for_one_source_and_adds_a_second(texts):
    c = cfg(source_policy=None, min_sources=2)      # Flow v3 default needs 1 source: force a 2-source policy to exercise the top-up
    queries = []

    def search(q, h):
        queries.append(q)
        return [_entry("thehimalayantimes.com")] if len(queries) == 1 else [_entry("kathmandupost.com")]
    stats, diag = sg.new_resolve_stats(), {}
    g = sg.gather_topic({"topic": "Flood remains returned", "search_query": "flood"}, c, sg.build_allowlist(c),
                        fetch=lambda u: (u, "<html/>"), news_search=search, stats=stats, decode=lambda l: l, diag=diag)
    assert g and len(g["sources"]) == 2 and len(queries) == 2 and "site:" in queries[1] and "Flood remains returned" in queries[1]
    assert stats["topup_attempts"] == 1 and stats["topup_successes"] == 1 and diag["topup"] == {"attempted": True, "added": 1}


def test_no_topup_without_a_first_source_and_failure_is_diagnosed(texts):
    c = cfg(source_policy=None, min_sources=2)
    calls = []
    diag = {}
    g = sg.gather_topic({"topic": "T", "search_query": "q"}, c, sg.build_allowlist(c), fetch=lambda u: (u, "<html/>"),
                        news_search=lambda q, h: calls.append(q) or [], stats=sg.new_resolve_stats(), diag=diag)
    assert g is None and len(calls) == 1 and diag["topup"]["attempted"] is False
    calls.clear()
    g = sg.gather_topic({"topic": "T", "search_query": "q"}, c, sg.build_allowlist(c), fetch=lambda u: (u, "<html/>"),
                        news_search=lambda q, h: calls.append(q) or [_entry("thehimalayantimes.com")], decode=lambda l: l,
                        stats=sg.new_resolve_stats(), diag=diag)
    assert g is None and len(calls) == 2 and diag["usable"] == ["thehimalayantimes.com"] and diag["topup"]["added"] == 0


def test_topup_can_be_switched_off(texts):
    c = cfg(source_topup=False, source_policy=None, min_sources=2)
    calls = []
    sg.gather_topic({"topic": "T", "search_query": "q"}, c, sg.build_allowlist(c), fetch=lambda u: (u, "<html/>"),
                    news_search=lambda q, h: calls.append(q) or [_entry("thehimalayantimes.com")], decode=lambda l: l,
                    stats=sg.new_resolve_stats())
    assert len(calls) == 1


# ---- 4/5. scout: replacements and category fit ------------------------------------------------------------------------------

class ScoutLLM:
    def __init__(self, topics):
        self.topics, self.user, self.max_tokens = topics, None, None

    def call_tool(self, model, system, user, tool, desc, schema, max_tokens=0, **k):
        self.user, self.max_tokens = user, max_tokens
        return {"topics": self.topics}


def _t(i, cat, score, fit=0.9):
    return {"topic": f"{cat} {i}", "search_query": "Nepal q", "focus_keyword": "k", "tags": [], "category": cat, "category_fit": fit,
            "score": score, "youtube_video_id": None, "reason": "r"}


def test_scout_returns_three_candidates_per_requested_count_and_excludes_low_fit():
    c = cfg(category_counts={"sports": 1, "entertainment": 2}, categories=["sports", "entertainment"], max_articles_per_run=3)
    raw = [_t(i, "sports", 90 - i) for i in range(6)] + [_t(i, "entertainment", 80 - i) for i in range(9)]
    raw.append(_t(99, "entertainment", 100, fit=0.2))        # a fact-check forced into entertainment
    llm, excluded = ScoutLLM(raw), []
    out = trend_scout.score_candidates(llm, c, [{"source": "s", "text": "x"}], excluded)
    cats = [t["category"] for t in out]
    assert cats.count("sports") == 3 and cats.count("entertainment") == 6      # 3 x N each
    assert [e["topic"] for e in excluded] == ["entertainment 99"] and excluded[0]["min_fit"] == 0.6
    assert all(t["topic"] != "entertainment 99" for t in out)
    assert "category_fit" in llm.user and "sports: 3" in llm.user and llm.max_tokens >= 6000


def test_unfilled_category_is_fine_and_fit_threshold_is_configurable():
    c = cfg(category_counts={"entertainment": 1}, categories=["entertainment"], max_articles_per_run=1, scout_min_category_fit=0.95)
    out = trend_scout.score_candidates(ScoutLLM([_t(1, "entertainment", 50, fit=0.9)]), c, [{"source": "s", "text": "x"}], [])
    assert out == []


def test_gather_walks_candidates_until_n_per_category_are_gathered(tmp_path, monkeypatch):
    c = cfg(category_counts={"entertainment": 1}, categories=["entertainment"], max_articles_per_run=1)
    ctx = RunContext("w", c, tmp_path)
    ctx.write("scout", {"topics": [{"topic": f"E{i}", "search_query": "q", "category": "entertainment"} for i in range(3)]})
    calls = []

    def stub(t, *a, **k):
        calls.append(t["topic"])
        return dict(t, sources=[{"url": "https://a.com/x", "domain": "a.com"}]) if t["topic"] == "E2" else None
    monkeypatch.setattr(sg, "gather_topic", stub)
    out = sg.run(ctx)
    assert [t["topic"] for t in out["topics"]] == ["E2"] and calls == ["E0", "E1", "E2"]
    assert [d["topic"] for d in out["dropped"]] == ["E0", "E1"] and "fetch_retries" in out


# ---- 6. shortfall -------------------------------------------------------------------------------------------------------------------

SCOUT = {"topics": [{"topic": "Flood survivors", "category": "nepal-news"}, {"topic": "Flood remains", "category": "nepal-news"},
                    {"topic": "ID card fact check", "category": "entertainment"}],
         "excluded_low_fit": [{"topic": "Viral claim", "category": "entertainment", "category_fit": 0.2, "min_fit": 0.6}]}
GATHER = {"topics": [], "dropped": [
    {"topic": "Flood survivors", "category": "nepal-news", "reason": "fewer than min_sources",
     "detail": {"usable": ["thehimalayantimes.com"], "non_article": [{"domain": "apnews.com", "page": "video"}],
                "fetch_failures": [{"domain": "washingtonpost.com", "error": "connection failed", "tries": 3}],
                "topup": {"attempted": True, "added": 0}}},
    {"topic": "ID card fact check", "category": "entertainment", "reason": "x", "detail": {"usable": [], "not_allowlisted": 1}}]}


def test_shortfall_plain_english():
    sf = shortfall.build({"counts": {"nepal-news": 1, "entertainment": 1}}, SCOUT, GATHER, {}, {}, {"results": []})
    msg = sf["nepal-news"]["reasons"][0]["reason"]
    assert "only 1 trusted source (thehimalayantimes.com)" in msg and "apnews.com link was a video page" in msg
    assert "washingtonpost.com connection failed after 3 tries" in msg
    ent = [r["reason"] for r in sf["entertainment"]["reasons"]]
    assert any("category fit 0.20 is below 0.6" in r for r in ent) and any("not on the trusted list" in r for r in ent)
    assert sf["nepal-news"]["requested"] == 1 and sf["nepal-news"]["posted"] == 0
    lines = shortfall.log_lines(sf)
    assert lines[0].startswith("SHORTFALL") and any("[gather]" in l for l in lines)


def test_summary_has_shortfall_and_why_nothing_posted_on_live_run(tmp_path, caplog):
    ctx = RunContext("s", cfg(dry_run=False), tmp_path)
    ctx.write("scout", SCOUT)
    ctx.write("gather", dict(GATHER, fetch_retries={"retries": 2, "recovered": 0, "gave_up": []}))
    ctx.write("publish", {"results": []})

    class L:
        spent = 0.0
    with caplog.at_level("INFO"):
        runmod.write_summary(ctx, L(), 0, "prod", [], runmod.parse_counts("entertainment=1,nepal-news=1"))
    doc = json.loads((ctx.run_dir / "summary.json").read_text())
    assert doc["why_nothing_posted"].startswith("Nothing was posted") and doc["fetch_retries"]["retries"] == 2
    assert doc["shortfall"]["nepal-news"]["reasons"] and "SHORTFALL nepal-news" in caplog.text


def test_dry_run_has_no_why_nothing_posted(tmp_path):
    ctx = RunContext("d", cfg(), tmp_path)

    class L:
        spent = 0.0
    runmod.write_summary(ctx, L(), 0, "local", [], None)
    assert "why_nothing_posted" not in json.loads((ctx.run_dir / "summary.json").read_text())


# ---- config keys ----------------------------------------------------------------------------------------------------------------------

def test_new_config_defaults():
    c = cfg()
    assert c["fetch_max_retries"] == 2 and list(c["fetch_retry_backoff_s"]) == [1, 3] and c["source_topup"] is True
    assert c["scout_min_category_fit"] == 0.6 and isinstance(c["non_article_path_patterns"], list) and c["non_article_path_patterns"]
    assert c["min_sources"] == 1 and c["max_trust_tier"] == 2     # Flow v3: one allowlisted source minimum; tiers untouched
