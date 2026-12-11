from pipeline.trend_scout import apply_category_share, item_category

TM = {"sports": ["cricket"], "entertainment": ["film"]}


def mk(n, host, hint, prefix):
    return [{"text": f"{prefix}{host}{i}", "discovery_host": host, "category_hint": hint, "source": host} for i in range(n)]


def run(out, limits, total=45):
    rep = {}
    return apply_category_share(out, {}, limits, TM, total, rep), rep


def test_entertainment_reserve_with_google_flood():
    gn = mk(22, "gn", None, "g")
    ent = mk(20, "cinepati", "entertainment", "e") + mk(10, "thuloparda", "entertainment", "e") + mk(8, "dc", "entertainment", "e")
    res, rep = run(gn + ent, {"entertainment": 2, "nepal-news": 2, "sports": 1})
    got = sum(1 for c in res if item_category(c, TM) == "entertainment")
    assert got >= 8 and len(res) <= 45
    assert rep["category_share"]["entertainment"]["filled"] == 8


def test_single_feed_cap_within_reserve():
    out = mk(30, "cinepati", "entertainment", "a") + mk(5, "thuloparda", "entertainment", "b")
    res, rep = run(out, {"entertainment": 3}, total=14)  # reserve 12, per-feed 8
    assert rep["category_share"]["entertainment"]["reserved"] == 12
    assert sum(1 for c in res if c["discovery_host"] == "thuloparda") == 4
    assert len(res) <= 14


def test_unrequested_no_reserve_and_cap():
    out = mk(30, "x", "entertainment", "a") + mk(30, "y", "mixed", "b")
    res, rep = run(out, {"nepal-news": 1}, total=20)
    assert set(rep["category_share"]) == {"nepal-news"}
    assert len(res) == 20


def test_mixed_by_keywords_and_no_limits():
    assert item_category({"text": "Nepal cricket win", "category_hint": "mixed"}, TM) == "sports"
    assert item_category({"text": "budget", "category_hint": "mixed"}, TM) == "nepal-news"
    out = mk(10, "x", None, "a")
    assert len(run(out, None, 5)[0]) == 5
