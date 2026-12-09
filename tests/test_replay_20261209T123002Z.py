"""Replay of run 20261209T123002Z (Google News 429, nothing posted): Nepali-language portal seeds, trusted-feed matching, 429 cooldown."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, source_gatherer as sg  # noqa: E402
from pipeline.common import GNEWS  # noqa: E402

FIX = json.loads((Path(__file__).parent / "fixtures" / "replay_20261209T123002Z" / "scout.json").read_text(encoding="utf-8"))


class _T(dict):
    def __getitem__(self, k):
        return next(t for t in FIX["topics"] if t["topic"].startswith(k))


TOPICS = _T()


def cfg(**o):
    return cfgmod.load_config(None, o, env={})


@pytest.fixture(autouse=True)
def fresh_limiter():
    GNEWS.__init__()
    yield
    GNEWS.__init__()


def nepali_page(title):
    body = "यो चलचित्र आज प्रदर्शनमा आयो र दर्शकको भिड लाग्यो। निर्माताले टिकट बुकिङ सुरु भएको जानकारी दिए। " * 12
    return f"<html><head><title>{title}</title></head><body><article><p>{body}</p></article></body></html>"


@pytest.mark.parametrize("key", ["Nepal Tunnel 26 disaster", "Nepali movie Sindure Jat", "Nepali actor Prabhat Pal"])
def test_entertainment_topics_are_seeded_from_nepali_portal_articles(key):
    c = cfg()
    allow = sg.build_allowlist(c)
    t = TOPICS[key]
    seed = sg.discovery_seed(t, c, allow, lambda u: (u, nepali_page("टनेल २६")))
    assert len(seed) == 1 and seed[0]["from_discovery"]          # one tier-3 source is enough: no Google News needed


def test_devanagari_bypass_only_for_the_scouts_own_link():
    c = cfg()
    allow = sg.build_allowlist(c)
    t = dict(TOPICS["Nepal Tunnel 26 disaster"])
    assert sg.discovery_seed(dict(t, own_links=["https://artistkhabar.com/content/1/"]), c, allow, lambda u: (u, nepali_page("x"))) == []


def test_tier3_portal_cannot_source_news_and_trusted_feed_item_is_matched():
    c = cfg()
    allow = sg.build_allowlist(c)
    t = TOPICS["Balendra Shah meets Indian"]
    assert sg.discovery_seed(t, c, allow, lambda u: (u, nepali_page("x"))) == []
    pool = [{"source": "discovery:kathmandupost.com", "text": "Prime Minister Balendra Shah meets Indian minister Gadkari on ties",
             "url": "https://kathmandupost.com/national/2026/12/09/shah-meets-gadkari"},
            {"source": "discovery:thuloparda.com", "text": "Balendra Shah meets Gadkari ties", "url": "https://www.thuloparda.com/x/"},
            {"source": "discovery:kathmandupost.com", "text": "Two men killed in wall collapse in Dolakha",
             "url": "https://kathmandupost.com/national/2026/12/09/wall"}]
    assert sg.feed_matches(t, pool, c, allow) == ["https://kathmandupost.com/national/2026/12/09/shah-meets-gadkari"]


def test_429_cooldown_persists_across_runs(tmp_path):
    state = tmp_path / "runs" / "google_news_state.json"
    c = cfg()
    assert c["google_news_cooldown_minutes"] == 180
    GNEWS.configure(c, state)
    assert not GNEWS.stopped
    GNEWS._save_429()
    GNEWS.configure(c, state)                                    # next run, 10 s later
    assert GNEWS.stopped and GNEWS.snapshot("scout")["cooldown"]["active"]
    state.write_text(json.dumps({"last_429": (datetime.now(timezone.utc) - timedelta(minutes=181)).isoformat()}))
    GNEWS.configure(c, state)
    assert not GNEWS.stopped
    state.write_text("garbage")
    GNEWS.configure(c, state)
    assert not GNEWS.stopped
