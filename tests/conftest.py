"""Offline guard: topic-discovery feeds never hit the network in tests (tests that need feed data patch this themselves)."""
import pytest


@pytest.fixture(autouse=True)
def _no_network_discovery(monkeypatch):
    from pipeline import trend_scout
    monkeypatch.setattr(trend_scout, "discovery_rss", lambda feed, hours, max_items, fetch=None: {"fetched": 0, "in_window": 0, "items": []})
