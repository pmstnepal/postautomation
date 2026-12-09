"""Offline guard: topic-discovery feeds never hit the network in tests (tests that need feed data patch this themselves)."""
import pytest


@pytest.fixture(autouse=True)
def _no_network_discovery(monkeypatch):
    from pipeline import trend_scout
    monkeypatch.setattr(trend_scout, "discovery_rss", lambda feed, hours, max_items, fetch=None: {"fetched": 0, "in_window": 0, "items": []})


# The never-auto term list grew on 2026-12-07 (flood, quake, rescue, fire ...): older fixtures talk about "Kathmandu quake" and
# "rescue teams", so they run with the previous list unless a test is marked `real_terms` (the new tests use the real config).
NEW_NEVER_AUTO_TERMS = {"avalanche", "flood", "landslide", "earthquake", "quake", "missing", "detained", "fire", "wildfire", "blaze",
                        "collapse", "rescue", "stranded", "evacuat", "storm", "drown", "stampede", "explosion",
                        "बाढी", "पहिरो", "भूकम्प", "हिमपहिरो", "बेपत्ता", "आगलागी", "उद्धार", "हिरासत"}


def pytest_configure(config):
    config.addinivalue_line("markers", "real_terms: run with the full never_auto_terms list")
    config.addinivalue_line("markers", "real_codex: run with codex_images enabled (subprocess mocked)")
    config.addinivalue_line("markers", "real_images: run with review.repair_images enabled")


@pytest.fixture(autouse=True)
def _legacy_never_auto_terms(request, monkeypatch):
    if request.node.get_closest_marker("real_terms"):
        return
    from pipeline import config as cfgmod
    real = cfgmod.load_config

    def wrapped(*a, **k):
        c = real(*a, **k)
        rv = c.get("review") or {}
        if rv.get("never_auto_terms"):
            rv["never_auto_terms"] = [t for t in rv["never_auto_terms"] if t not in NEW_NEVER_AUTO_TERMS]
        if not request.node.get_closest_marker("real_images") and "repair_images" in rv:
            rv["repair_images"] = False   # older reviewer fixtures have no image/upload plumbing; tests marked `real_images` use the real default
        return c
    monkeypatch.setattr(cfgmod, "load_config", wrapped)


@pytest.fixture(autouse=True)
def _article_date_is_the_source_date(request, monkeypatch):
    """Fixtures carry fixed source dates: unless a test sets `article_date` itself the article is 'published' on the source date, so
    the relative-date check does not depend on the real clock."""
    if request.node.get_closest_marker("real_clock"):
        return
    from pipeline import core_facts
    monkeypatch.setattr(core_facts, "default_article_date", lambda pubs: max(pubs) if pubs else core_facts.datetime.now(core_facts.timezone.utc).date())


@pytest.fixture(autouse=True)
def _never_start_the_real_codex(request, monkeypatch):
    """No test may launch the real Codex CLI: it is switched off in every loaded config unless the test is marked `real_codex` (which mocks the subprocess)."""
    if request.node.get_closest_marker("real_codex"):
        return
    from pipeline import config as cfgmod
    inner = cfgmod.load_config

    def wrapped(*a, **k):
        c = inner(*a, **k)
        if "codex_images" in c:
            c["codex_images"] = False
        return c
    monkeypatch.setattr(cfgmod, "load_config", wrapped)
    from pipeline import codex_images
    monkeypatch.setattr(codex_images, "find_codex", lambda: None)
