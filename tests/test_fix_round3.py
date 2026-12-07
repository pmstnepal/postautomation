"""Fix round 3: history-based flag state, fallback reasons, parse_line, lock refresh, PUT fields, publisher names,
--categories/--per-category. Offline."""
import json
from datetime import timedelta
import os
import sys
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import publisher  # noqa: E402
from pipeline import review as rv  # noqa: E402
from pipeline import run as runmod  # noqa: E402
from tests.test_reviewer import (NOW, bot_article, bot_llm, corroboration, cfg, human_article, human_llm,  # noqa: E402,F401
                                 make_env, seed_pipeline)

PROBE = "Review: Kabaddi 5 — a fun ride"


def test_review_excerpt_of_human_film_review_is_not_a_flag(cfg, tmp_path, corroboration):
    art = human_article(excerpt=PROBE)
    env, api = make_env(cfg, tmp_path, [art], human_llm("corroborated"), enforce=True)
    rep = rv.review_article(env, "h1")
    assert rep["published"] is True and api.arts["h1"]["excerpt"] == PROBE
    assert not any(g["name"] == "flag_marker" and not g["ok"] for g in rep["gates"])


def test_flag_text_never_splits_author_text():
    nt, ne, ot, oe = rv.flag_text("Film", PROBE, ["x"])
    assert oe == PROBE and ne.endswith(" — " + PROBE)
    # re-flag: only an excerpt that is exactly what we wrote is restored from history
    entry = {"flagged": True, "flag_log": [{"original_excerpt": PROBE, "new_excerpt": ne}]}
    assert rv.flag_text(nt, ne, ["y"], entry)[3] == PROBE
    assert rv.flag_text(nt, PROBE, ["y"], entry)[3] == PROBE      # author changed it back: untouched


def test_reasons_never_empty():
    assert rv.flag_reasons([rv.gate("claims", False, "x")], {})
    assert rv.flag_reasons([rv.gate("weird", False, "x")], {})
    assert rv.flag_reasons([], {}) == [rv.FALLBACK_REASON]
    ne = rv.flag_text("T", "Ex", [])[1]
    assert "Review:  — " not in ne and ne.startswith("Review: ") and rv.FALLBACK_REASON in ne


def test_record_review_dedupes_flag_log(cfg, tmp_path):
    env, _ = make_env(cfg, tmp_path, [human_article()], human_llm("corroborated"), enforce=True)
    rep = {"decision": "flag_for_author", "flag": {"at": "t1", "run_id": "r", "hash_after": "h"}, "flag_count": 1}
    rv.record_review(env, "h1", rep)
    rv.record_review(env, "h1", rep)
    assert len(env.hist["reviewed"]["h1"]["flag_log"]) == 1


def test_parse_line_publisher_with_photo_in_name():
    html = ('<p class="pmst-sources-line"><small>Sources: <a href="https://a.com/x">AP Photo Service</a> · '
            '<a href="https://b.com/y">B</a> · Photo: Reuters – <a href="https://c.org/l">CC BY</a></small></p>')
    links, credit = publisher.parse_line(BeautifulSoup(html, "lxml").p)
    assert [l[1] for l in links] == ["AP Photo Service", "B"]
    assert credit == {"text": "Photo: Reuters", "url": "https://c.org/l", "label": "CC BY"}
    html2 = '<p class="pmst-sources-line">Sources: <a href="https://a.com/x">AP</a> · <a href="https://b.com/y">B</a></p>'
    assert publisher.parse_line(BeautifulSoup(html2, "lxml").p)[1] is None


def test_ai_line_check_only_inside_sources_section(cfg):
    sec = ('<section class="pmst-sources"><p class="pmst-sources-line"><small>Sources: <a href="https://kathmandupost.com/a">'
           'The Kathmandu Post</a> · <a href="https://reuters.com/b">Reuters</a></small></p></section>')
    body = "<p>Experts discuss AI assistance in schools.</p>"
    assert "old-style" not in (publisher.footer_check(cfg, body + sec, {}, 2) or "")


def test_lock_touch_and_unreadable(tmp_path):
    lk = rv.ReviewLock(tmp_path, now=1000.0).acquire()
    lk.clock = 1000.0 + 6 * 60
    lk.touch()
    assert json.loads(lk.path.read_text())["ts"] == 1000.0 + 6 * 60
    other = rv.ReviewLock(tmp_path, now=1000.0 + 25 * 60 + 6 * 60 + 100)
    with pytest.raises(rv.ReviewLocked):
        other.acquire()                       # refreshed, so not stale
    lk.release()
    lk.path.write_text("{garbage", encoding="utf-8")
    t = lk.path.stat().st_mtime
    with pytest.raises(rv.ReviewLocked):
        rv.ReviewLock(tmp_path, now=t + 10).acquire()     # unreadable: held within 60 s
    rv.ReviewLock(tmp_path, now=t + 120).acquire()        # then stale


def test_put_fields_list_actual_changes(cfg, tmp_path, corroboration):
    env, api = make_env(cfg, tmp_path, [human_article()], human_llm("uncorroborated"), enforce=True)
    rep = rv.review_article(env, "h1")
    put = [a for a in rep["actions"] if a["op"] == "PUT"][0]
    assert put["fields"] == ["excerpt", "title"]


def test_display_names():
    names = {"kathmandupost.com": "The Kathmandu Post", "english.nepalnews.com": "Nepal News"}
    assert publisher.display_name("https://www.kathmandupost.com/a", "kp", names) == "The Kathmandu Post"
    assert publisher.display_name("https://english.nepalnews.com/a", None, names) == "Nepal News"
    assert publisher.display_name("https://x.example.org/a", "Daily Example", names) == "Daily Example"
    assert "." not in publisher.display_name("https://dawn.com/a", "dawn.com", {})
    c = publisher.sources_footer([{"url": "https://reuters.com/a", "domain": "reuters.com", "publisher": "reuters.com"}],
                                 names={"reuters.com": "Reuters"})
    assert ">Reuters<" in c


def test_normalize_footer_uses_names():
    old = ('<p>x</p><section class="pmst-sources"><h3>Sources</h3><ol><li><a href="https://thehimalayantimes.com/a">'
           'thehimalayantimes.com – Title</a></li></ol><p>Photo: Reuters</p><p class="pmst-ai-disclosure">Compiled with AI assistance from the sources below.</p></section>')
    out = rv.normalize_footer(old, {"thehimalayantimes.com": "The Himalayan Times"})
    assert out and ">The Himalayan Times<" in out and "AI assistance" not in out


def test_resolve_request():
    r = runmod.resolve_request("sports,entertainment", 3)
    assert r == {"categories": ["sports", "entertainment"], "per_category": 3, "cap": 6}
    assert runmod.resolve_request(None, 2, 4)["cap"] == 4
    for bad in [("food", 1), ("sports", 0), ("sports", 6)]:
        with pytest.raises(ValueError):
            runmod.resolve_request(*bad)
    with pytest.raises(SystemExit) as e:
        runmod.main(["--categories", "food"])
    assert e.value.code == 2


def test_category_counts():
    req = {"categories": ["sports", "nepal-news"], "per_category": 1}
    gather = {"topics": [{"topic": "a", "category": "sports"}, {"topic": "b", "category": "nepal-news"}]}
    write = {"articles": [{"topic": {"topic": "a"}}, {"topic": {"topic": "b"}}], "refused": []}
    publish = {"results": [{"topic": "a", "result": "posted"}, {"topic": "b", "result": "refused"}]}
    c = runmod.category_counts(req, gather, write, publish)
    assert c["sports"] == {"written": 1, "posted": 1, "refused": 0} and c["nepal-news"]["refused"] == 1


def _flagged(cfg, tmp_path, corroboration):
    env, api = make_env(cfg, tmp_path, [human_article()], human_llm("uncorroborated"), enforce=True)
    rep = rv.review_article(env, "h1")
    rv.record_review(env, "h1", rep)
    return env, api, human_article()


def _second(cfg, api, tmp_path, env):
    e2 = rv.ReviewEnv(cfg, api, human_llm("corroborated"), tmp_path, "t2", True, "u", now=NOW,
                      fetch=lambda u: (u, "<html/>"), search_fn=lambda b, q: [])
    e2.hist = env.hist
    return e2


def _after_wait(e2, aid="h1"):
    """Re-entry after a flag defers until the changed hash was first seen >= min_age ago: first sighting, then age it."""
    rep = rv.review_article(e2, aid)
    assert rep["deferred"]
    e2.hist["reviewed"][aid]["changed_seen"]["at"] = (NOW - timedelta(minutes=45)).isoformat()


def test_title_cleared_note_kept_restores_excerpt_then_publishes(cfg, tmp_path, corroboration):
    env, api, orig = _flagged(cfg, tmp_path, corroboration)
    assert api.arts["h1"]["excerpt"].startswith("Review: ")
    api.arts["h1"]["title"] = orig["title"]
    e2 = _second(cfg, api, tmp_path, env)
    _after_wait(e2)
    rep = rv.review_article(e2, "h1")
    assert rep["published"] is True and api.arts["h1"]["excerpt"] == orig["excerpt"]
    assert any(f["kind"] == "review_note" for f in rep["fixes"])


def test_both_cleared_publishes_as_edited(cfg, tmp_path, corroboration):
    env, api, orig = _flagged(cfg, tmp_path, corroboration)
    api.arts["h1"].update(title=orig["title"], excerpt="Author rewrote this excerpt.")
    e2 = _second(cfg, api, tmp_path, env)
    _after_wait(e2)
    rep = rv.review_article(e2, "h1")
    assert rep["published"] is True and api.arts["h1"]["excerpt"] == "Author rewrote this excerpt."
    assert not any(f["kind"] == "review_note" for f in rep["fixes"])


def test_note_excerpt_never_published_without_restore(cfg, tmp_path, corroboration):
    env, api, orig = _flagged(cfg, tmp_path, corroboration)
    note = api.arts["h1"]["excerpt"]
    assert rv.is_marked({"title": "x", "excerpt": note}, env.hist["reviewed"]["h1"])
    assert not rv.is_marked({"title": "x", "excerpt": "Review: Kabaddi"}, env.hist["reviewed"]["h1"])
    api.arts["h1"]["title"] = orig["title"]
    e2 = _second(cfg, api, tmp_path, env)
    _after_wait(e2)
    rv.review_article(e2, "h1")
    assert api.arts["h1"]["excerpt"] != note     # published only after the restore PUT


def test_reasons_have_no_gate_identifiers():
    names = ["category", "seo", "sources_footer", "footer_format", "weird_internal_gate", "excerpt_note", "image_credit"]
    txt = " ".join(rv.flag_reasons([rv.gate(n, False, "d") for n in names], {}))
    for n in ("sources_footer", "footer_format", "weird_internal_gate", "excerpt_note", "image_credit"):
        assert n not in txt
