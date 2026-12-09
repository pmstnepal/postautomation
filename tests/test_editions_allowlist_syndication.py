"""Offline tests: Google News editions, allowlist subdomain/suffix rules, syndication grouping (2026-12-06)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline import common, publisher, source_gatherer as sg, syndication, trend_scout as ts  # noqa: E402
from pipeline import config as cfgmod  # noqa: E402

ALLOW = sg.build_allowlist(cfgmod.load_config("test", env={}))


# ---- editions --------------------------------------------------------------------

def test_nepal_edition_url_params():
    gl, lang = ts.edition_params("NP:en")
    url = ts.google_news_rss_url("Nepal", 48, ts.hl_for(gl, lang), gl, f"{gl}:{lang}")
    assert "hl=en&gl=NP&ceid=NP:en" in url
    gl, lang = ts.edition_params("US:en")
    assert "hl=en-US&gl=US&ceid=US:en" in ts.google_news_rss_url("x", 1, ts.hl_for(gl, lang), gl, "US:en")
    with pytest.raises(ValueError):
        ts.edition_params("nope")


def test_both_editions_fetched_and_counted(monkeypatch):
    c = cfgmod.load_config("test", env={})
    c["youtube"] = dict(c.get("youtube", {}), enabled=False)
    assert c["google_news_editions"] == ["US:en", "NP:en"]
    calls = []

    def fake(kw, h, ed="US:en"):
        calls.append((kw, ed))
        return [{"source": "n", "text": "shared story", "url": ""}, {"source": "n", "text": f"{kw} {ed}", "url": ""}]
    monkeypatch.setattr(ts, "google_news_rss", fake)
    monkeypatch.setattr(ts, "google_trends_rss", lambda g: [])
    counts = {}
    ts.collect_candidates(c, None, [], counts)
    kw = c["include_keywords"][0]
    assert (kw, "US:en") in calls and (kw, "NP:en") in calls
    assert counts[f"google_news:{kw}:US:en"] == {"fetched": 2, "new_after_edition_dedupe": 2}
    assert counts[f"google_news:{kw}:NP:en"] == {"fetched": 2, "new_after_edition_dedupe": 1}  # shared story deduped


def test_search_editions_merges_and_dedupes(monkeypatch):
    urls = []

    class Feed:
        def __init__(self, entries):
            self.entries = entries

    def fake_feed(url):
        urls.append(url)
        return Feed([{"link": "L1", "title": "a"}, {"link": "L-NP" if "gl=NP" in url else "L-US", "title": "b"}])
    monkeypatch.setattr(sg, "fetch_feed", fake_feed)
    out = sg.search_editions("Nepal", 48, ["US:en", "NP:en"])
    assert [e["link"] for e in out] == ["L1", "L-US", "L-NP"]
    assert any("gl=US" in u for u in urls) and any("hl=en&gl=NP&ceid=NP:en" in u for u in urls)


# ---- allowlist -------------------------------------------------------------------

def test_allowlist_additions_and_tiers():
    for host, tier in [("https://www.thehimalayantimes.com/x", 2), ("https://risingnepaldaily.com/a", 2),
                       ("https://english.nepalnews.com/a", 2), ("https://www.washingtonpost.com/a", 1),
                       ("https://abcnews.go.com/a", 1), ("https://nzherald.co.nz/a", 2),
                       ("https://www.uscis.gov/a", 1), ("https://travel.state.gov/a", 1),
                       ("https://np.usembassy.gov/a", 1), ("https://www.mofa.gov.np/a", 1),
                       ("https://moha.gov.np/a", 1), ("https://x.y.gov.np/a", 1)]:
        assert sg.tier_for(host, ALLOW, 2) == tier, host
    assert ALLOW["apnews.com"] == 1 and ALLOW["kathmandupost.com"] == 1  # existing kept
    assert sg.build_allowlist(cfgmod.load_config("test", env={}))["english.onlinekhabar.com"] == 2


def test_subdomain_entry_does_not_open_whole_domain():
    allow = {"english.onlinekhabar.com": 2, "np.usembassy.gov": 1}
    assert sg.tier_for("https://english.onlinekhabar.com/a", allow, 2) == 2
    assert sg.tier_for("https://cdn.english.onlinekhabar.com/a", allow, 2) == 2
    assert sg.tier_for("https://www.onlinekhabar.com/a", allow, 2) is None
    assert sg.tier_for("https://nepali.onlinekhabar.com/a", allow, 2) is None
    assert sg.tier_for("https://fr.usembassy.gov/a", allow, 2) is None
    assert sg.tier_for("https://evilenglish.onlinekhabar.com/a", allow, 2) is None


@pytest.mark.parametrize("url,ok", [
    ("https://mofa.gov.np/a", True), ("https://a.b.gov.np/a", True), ("https://MOHA.GOV.NP./a", True),
    ("https://evilgov.np/a", False), ("https://gov.np.evil.com/a", False), ("https://gov.np/a", False),
    ("https://mofa.gov.np.evil.com/a", False), ("https://evil.com/?u=mofa.gov.np", False),
    ("https://mofa.gov.np@evil.com/a", False), ("https://notgov.np/a", False)])
def test_gov_np_suffix_rule(url, ok):
    allow = {"*.gov.np": 1}
    assert (sg.tier_for(url, allow, 2) == 1) is ok


def test_gov_np_registrable_domain_multilabel():
    assert common.registrable_domain("https://www.mofa.gov.np/a") == "mofa.gov.np"
    assert common.registrable_domain("https://a.mofa.gov.np/a") == "mofa.gov.np"
    assert common.registrable_domain("https://np.usembassy.gov/a") == "usembassy.gov"


def test_resolve_entry_accepts_subdomain_source():
    allow = {"english.onlinekhabar.com": 2}
    entry = {"link": "https://english.onlinekhabar.com/a-1", "title": "T - Onlinekhabar",
             "source": {"href": "https://english.onlinekhabar.com", "title": "Onlinekhabar English"}}
    stats = sg.new_resolve_stats()
    assert sg.resolve_entry(entry, allow, 2, stats, decode=lambda l: l)[:2] == (2, "https://english.onlinekhabar.com/a-1")
    entry["source"] = {"href": "https://www.onlinekhabar.com", "title": "Onlinekhabar"}
    assert sg.resolve_entry(entry, allow, 2, stats, decode=lambda l: l) is None


# ---- syndication -----------------------------------------------------------------

STORY = ("KATHMANDU, Nepal (AP) — Nepal returned the remains of ten flood victims to their families on Friday "
         "after DNA tests confirmed their identities, officials said, as rescue teams continued searching the "
         "swollen rivers of the western districts where heavy monsoon rain triggered landslides earlier this week "
         "and cut roads to dozens of villages leaving thousands stranded without food or clean drinking water. ") * 2


def src(domain, text, title, tier=1, **kw):
    return dict(url=f"https://{domain}/a", domain=domain, title=title, tier=tier, text=text, publisher=domain, **kw)


def test_ap_copies_on_three_domains_are_one_group():
    srcs = [src("washingtonpost.com", STORY + "WaPo footer.", "Nepal returns remains of 10 flood victims"),
            src("abcnews.com", "Intro. " + STORY, "Nepal returns remains of 10 flood victims - ABC News", 1),
            src("apnews.com", STORY, "Nepal returns remains of flood victims", 1),
            src("smallpaper.com", STORY, "Nepal flood remains returned", 2)]
    groups = syndication.group_sources(srcs)
    assert len(groups) == 1 and len(groups[0]["members"]) == 4
    assert groups[0]["kept"]["domain"] == "apnews.com" and groups[0]["wire"] == "AP"
    assert syndication.describe(groups)[0]["kept"] == "https://apnews.com/a"


def test_wire_marker_plus_title_without_text_overlap():
    a = src("abcnews.com", "By The Associated Press. " + "Alpha beta gamma delta. " * 40, "Nepal flood victims returned")
    b = src("nzherald.co.nz", "Associated Press report. " + "Totally different words here today. " * 40,
            "Nepal flood victims returned - NZ Herald", 2)
    assert len(syndication.group_sources([a, b])) == 1
    c = src("nzherald.co.nz", "Associated Press report. " + "Totally different words here today. " * 40,
            "Parliament passes budget", 2)
    assert len(syndication.group_sources([a, c])) == 2  # same wire, different title -> not merged


def test_two_genuinely_different_reports_stay_two_groups():
    a = src("kathmandupost.com", "Residents of Melamchi described the flood. " * 40, "Melamchi flood survivors speak")
    b = src("thehimalayantimes.com", "The government announced relief funds for districts. " * 40,
            "Relief fund announced", 2)
    assert len(syndication.group_sources([a, b])) == 2


def _cfg(**o):
    c = cfgmod.load_config("test", env={})
    c.update(o)
    return c


def _gather(sources, min_sources=2, **o):
    by_url = {s["url"]: s for s in sources}
    entries = [{"link": s["url"], "title": s["title"], "source": {"href": "https://" + s["domain"]}} for s in sources]
    allow = {s["domain"]: s["tier"] for s in sources}
    c = _cfg(min_sources=min_sources, **o)
    import pipeline.source_gatherer as g
    orig = g.extract_source
    g.extract_source = lambda url, html, cap: dict(by_url[url])
    try:
        return g.gather_topic({"topic": "t", "search_query": "q"}, c, allow, fetch=lambda u: (u, "<html>"),
                              news_search=lambda q, h: entries, decode=lambda l: l)
    finally:
        g.extract_source = orig


def test_min_sources_counts_groups_not_copies():
    copies = [src(d, STORY, "Nepal returns remains of 10 flood victims", 1) for d in ("abcnews.com", "washingtonpost.com", "theguardian.com")]
    assert _gather(copies, min_sources=2) is None            # 3 domains, 1 story
    out = _gather(copies, min_sources=1)
    assert out and len(out["sources"]) == 1 and out["independent_groups"] == 1
    assert out["syndication_groups"][0]["members"].__len__() == 3
    other = src("kathmandupost.com", "Local officials in Dhading described the response. " * 40, "Dhading response", 1)
    out2 = _gather(copies + [other], min_sources=2)
    assert out2 and len(out2["sources"]) == 2


def test_footer_cites_kept_member_only_with_via():
    a = src("abcnews.com", STORY, "T", 1, via="AP")
    html = publisher.sources_footer([a])
    assert "abcnews.com" in html and html.count("<a ") == 1 and "<li>" not in html   # kept member only; compact line
