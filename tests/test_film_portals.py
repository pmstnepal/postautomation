"""Owner decision 2026-12-07: Nepali film portals are entertainment-only tier 3 (exact host); general portals are discovery only."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, source_gatherer as sg, source_policy as sp, trend_scout  # noqa: E402
from tests.test_source_policy import FILM_PORTALS  # noqa: E402

C = cfgmod.load_config(None, {}, env={})
ALLOW = sg.build_allowlist(C)
GENERAL = ["khabarhub.com", "himalpress.com", "nepalsamaya.com", "nepalpress.com", "annapurnapost.com", "gorkhapatraonline.com"]
FEED_HOSTS = [f["url"].split("/")[2].removeprefix("www.") for f in C["discovery_feeds"]]


@pytest.mark.parametrize("host", FILM_PORTALS)
def test_film_portals_are_tier3_for_entertainment_only(host):
    for pre in ("https://", "https://www."):
        assert sp.evidence_tier(f"{pre}{host}/news/some-story-1", C, "entertainment", ALLOW) == 3
    assert sp.evidence_tier(f"https://news.{host}/story", C, "entertainment", ALLOW) is None            # exact host (+ www) only
    for cat in ("nepal-news", "sports", "housing-rental", None):
        assert sp.evidence_tier(f"https://www.{host}/news/some-story-1", C, cat, ALLOW) is None            # never news/sports
    assert host not in C["source_allowlist"]                                                               # not in the trusted (tier <= 2) list


@pytest.mark.parametrize("host", GENERAL)
def test_general_portals_are_never_evidence_anywhere(host):
    for cat in ("entertainment", "nepal-news", "sports"):
        assert sp.evidence_tier(f"https://www.{host}/2026/12/123/story", C, cat, ALLOW) is None
        assert sp.evidence_tier(f"https://{host}/entertainment/story", C, cat, ALLOW) is None             # no section rule: story URLs carry none
    assert host not in C["source_allowlist"]


def test_publisher_names_exist_for_every_new_portal():
    names = C["publisher_names"]
    for host in FILM_PORTALS + GENERAL:
        assert names.get(host), host
    assert names["thuloparda.com"] == "Thuloparda" and names["abfilmy.com"] == "AB Filmy" and names["lensnepal.com"] == "Lens Nepal"


def test_feeds_found_are_listed_and_the_rest_are_not():
    present = set(FEED_HOSTS)
    assert {"thuloparda.com", "artistkhabar.com", "abfilmy.com", "cinepati.com", "khabarhub.com", "english.khabarhub.com", "himalpress.com",
            "nepalsamaya.com", "annapurnapost.com", "gorkhapatraonline.com", "nepalpress.com"} <= present
    for no_feed in ("lensnepal.com", "thefilmnepal.com", "thecinemanepal.com", "nepalfilminsider.com", "filmykhabar.com", "cinepatra.com",
                    "merofilm.com", "cinemaghar.com"):
        assert no_feed not in present
    ent = {f["url"].split("/")[2].removeprefix("www."): f["categories"] for f in C["discovery_feeds"] if f["categories"] == "entertainment"}
    assert {"thuloparda.com", "artistkhabar.com", "abfilmy.com", "cinepati.com"} <= set(ent)
    assert all(f["lang"] in ("ne", "en") and f["url"].startswith("https://") for f in C["discovery_feeds"])


def test_the_trusted_allowlist_is_untouched_by_this_change():
    assert C["max_trust_tier"] == 2 and C["min_sources"] == 2 and "ratopati.com" not in C["source_allowlist"]


def test_many_feeds_are_interleaved_and_capped_so_the_scout_prompt_stays_bounded(monkeypatch):
    feeds = [{"url": f"https://f{i}.example/feed", "lang": "ne", "categories": "mixed"} for i in range(23)]
    c = cfgmod.load_config(None, {"discovery_feeds": feeds, "discovery_max_items_per_feed": 6, "max_candidates": 100, "regions": []}, env={})
    monkeypatch.setattr(trend_scout, "google_trends_rss", lambda g: [])
    monkeypatch.setattr(trend_scout, "google_news_rss", lambda *a, **k: [])
    monkeypatch.setattr(trend_scout, "discovery_rss", lambda f, h, m, fetch=None: {
        "fetched": 6, "in_window": 6, "items": [{"source": f"discovery:{f['url'].split('/')[2]}", "text": f"{f['url']} item {j}", "url": f"{f['url']}/{j}",
                                                  "lang": "ne", "category_hint": "mixed", "discovery_host": f["url"].split("/")[2],
                                                  "feed_tags": []} for j in range(6)]})
    out = trend_scout.collect_candidates(c, None, [], {}, {})
    hosts = {x["discovery_host"] for x in out if x["source"].startswith("discovery:")}
    assert len(out) <= 100 and len(hosts) == 23                                    # every feed is represented, none starved
    assert sum(1 for x in out if x["source"].startswith("discovery:")) <= 60        # discovery share capped at 60% of max_candidates
