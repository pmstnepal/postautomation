"""Opus-review fixes round + flag-for-author rule for the reviewer. Offline."""
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import nepali_dates  # noqa: E402
from pipeline import review as rv  # noqa: E402
from tests.test_reviewer import (ALL_OK, BOT_BODY, BOT_ID, FOOTER, NOW, FakeLLM, ago, bot_article, bot_llm,  # noqa: E402,F401
                                 corroboration, cfg, human_article, human_llm, make_env, patch_sources, seed_pipeline)

REMOVE = ("supported", "supported", "unsupported", "supported")


# ---- 1. lost update -------------------------------------------------------------------------------------------

def test_edit_between_review_and_put_stops_without_writing(cfg, tmp_path):
    seed_pipeline(tmp_path, "quake-b1")
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*REMOVE), enforce=True)
    api.edit_on_get = 2                  # GET #1 review, GET #2 = the one right before the PUT
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and rep["stopped"] is True and rep["record"] is True
    assert not api.ops("PUT") and not api.ops("PATCH")


def test_put_body_built_from_fresh_get_and_verified(cfg, tmp_path):
    seed_pipeline(tmp_path, "quake-b1")
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*REMOVE), enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["published"] is True
    names = [c[0] for c in api.calls]
    assert names[names.index("PUT") - 1] == "GET"        # fresh GET right before the PUT


# ---- 2. whole sentence only ------------------------------------------------------------------------------------

def test_fragment_removal_refused_probe():
    html = "<p>the suspect was not released on bail. Others agreed.</p>"
    assert rv.find_remove(html, "released on bail.") is None
    assert rv.find_remove(html, "the suspect was not released on bail.") == "<p>Others agreed.</p>"


def test_removal_requires_terminator_boundaries_and_single_occurrence():
    assert rv.find_remove("<p>One. Two thing</p>", "Two thing") is None            # no terminator at the end
    assert rv.find_remove("<p>Dr. Smith spoke. Yes.</p>", "Smith spoke.") is None   # abbreviation, not a sentence start
    assert rv.find_remove("<p>A b. C d.</p><p>C d.</p>", "C d.") is None            # twice
    assert rv.find_remove('<p>He said "Go." Then left.</p>', 'He said "Go."') == "<p>Then left.</p>"


def test_removal_drops_empty_blocks_and_ignores_footer():
    html = "<ul><li>Keep this.</li><li>Gone now.</li></ul><blockquote><p>Only quote.</p></blockquote><p>Tail.</p>" + FOOTER
    out = rv.find_remove(html, "Gone now.")
    assert "<li></li>" not in out and "Keep this." in out
    out = rv.find_remove(html, "Only quote.")
    assert "blockquote" not in out and "Tail." in out
    assert rv.find_remove(html, "Compiled with AI assistance from the sources below.") is None   # footer text is not body


# ---- 3. identity ---------------------------------------------------------------------------------------------------

def test_human_named_like_bot_goes_human_path(cfg, tmp_path, corroboration):
    art = human_article(authorName="PMST US-Nepal")
    env, api = make_env(cfg, tmp_path, [art], human_llm(), enforce=True)
    assert rv.review_article(env, "h1")["author_type"] == "human"
    env, api = make_env(cfg, tmp_path, [bot_article(authorId="someone-else")], bot_llm(*ALL_OK), enforce=True)
    assert rv.review_article(env, "b1")["author_type"] == "human"


# ---- 4. human claim coverage ---------------------------------------------------------------------------------------

def test_claim_quote_must_be_in_body_and_coverage_needed(cfg, tmp_path, corroboration):
    env, api = make_env(cfg, tmp_path, [human_article()], human_llm(quote="A sentence that is not in the article."), enforce=False)
    rep = rv.review_article(env, "h1")
    assert rep["decision"] == "flag_for_author" and "insufficient claim coverage" in rep["decision_reason"]
    assert rep["model"]["unquoted_claims"]


def test_claims_are_inside_the_random_data_tag(cfg, tmp_path, corroboration):
    llm = human_llm()
    seen = {}
    llm.handlers["review_human_judge"] = lambda user: (seen.setdefault("u", user), {"verdicts": [
        {"index": 0, "verdict": "corroborated", "supporting_source_idx": [0], "note": ""}]})[1]
    env, api = make_env(cfg, tmp_path, [human_article()], llm, enforce=False)
    rv.review_article(env, "h1")
    assert 'kind="claims"' in seen["u"] and "Claims:\n" not in seen["u"]


# ---- 5. removals need agreement ---------------------------------------------------------------------------------------

def test_removal_without_pipeline_record_holds(cfg, tmp_path):
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*REMOVE), enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and "pipeline record" in rep["decision_reason"] and not api.ops("PUT")


def test_removal_blocked_when_verifier_claims_cover_sentence(cfg, tmp_path):
    seed_pipeline(tmp_path, "quake-b1", claims=["The quake cost 500 million dollars."], unclaimed=[])
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*REMOVE), enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and "not confirmed" in rep["decision_reason"] and not api.ops("PUT")


def test_removal_agreed_when_verifier_flagged_unclaimed_number(cfg, tmp_path):
    seed_pipeline(tmp_path, "quake-b1", claims=["The quake cost 500 million dollars."], unclaimed=["number 500 million"])
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*REMOVE), enforce=True)
    assert rv.review_article(env, "b1")["decision"] == "fix_then_publish"


# ---- 6. network errors on writes ------------------------------------------------------------------------------------------

def test_network_error_on_put_is_recorded_as_reviewed(cfg, tmp_path):
    seed_pipeline(tmp_path, "quake-b1")
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*REMOVE), enforce=True)

    def boom(i, body):
        raise requests.ConnectionError("down")
    api.put_article = boom
    doc = rv.run_review(env, None, 48, 20, "local", tmp_path / "runs" / "review_t1")
    assert doc["articles"][0]["decision"] == "hold" and not api.ops("PATCH")
    assert "b1" in json.loads((tmp_path / "runs" / "review_history.json").read_text())["reviewed"]


def test_network_error_on_patch_is_recorded_as_reviewed(cfg, tmp_path):
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*ALL_OK), enforce=True)
    api.patch_error = requests.Timeout("slow")
    doc = rv.run_review(env, None, 48, 20, "local", tmp_path / "runs" / "review_t1")
    assert doc["articles"][0]["stopped"] is True and len(api.ops("PATCH")) == 1
    assert "b1" in json.loads((tmp_path / "runs" / "review_history.json").read_text())["reviewed"]


# ---- 7. lock + merged history --------------------------------------------------------------------------------------------

def test_lock_exclusive_and_stale_replaced(tmp_path):
    a = rv.ReviewLock(tmp_path).acquire()
    with pytest.raises(rv.ReviewLocked):
        rv.ReviewLock(tmp_path).acquire()
    a.release()
    assert not (tmp_path / "runs" / "review.lock").exists()
    (tmp_path / "runs").mkdir(exist_ok=True)
    (tmp_path / "runs" / "review.lock").write_text(json.dumps({"pid": 1, "ts": 1000.0}))
    b = rv.ReviewLock(tmp_path, now=1000.0 + 31 * 60).acquire()     # 31 min old -> stale
    b.release()
    (tmp_path / "runs" / "review.lock").write_text(json.dumps({"pid": 1, "ts": 1000.0}))
    with pytest.raises(rv.ReviewLocked):
        rv.ReviewLock(tmp_path, now=1000.0 + 5 * 60).acquire()


def test_run_review_refuses_when_locked_and_releases(cfg, tmp_path):
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*ALL_OK), enforce=False)
    held = rv.ReviewLock(tmp_path).acquire()
    with pytest.raises(rv.ReviewLocked):
        rv.run_review(env, None, 48, 20, "local", tmp_path / "runs" / "r")
    held.release()
    rv.run_review(env, None, 48, 20, "local", tmp_path / "runs" / "r")
    assert not (tmp_path / "runs" / "review.lock").exists()


def test_history_merge_and_cap_from_merged_history(cfg, tmp_path):
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*ALL_OK), enforce=True)
    other = {"reviewed": {f"o{i}": {"at": NOW.isoformat(), "published": True} for i in range(5)}, "advisory": []}
    rv.save_review_history(tmp_path, other)               # a concurrent run published 5 meanwhile
    rep = rv.review_article(env, "b1")
    assert rep["deferred"] and not api.ops("PATCH")
    env.hist["reviewed"]["mine"] = {"at": "x"}
    env.save_history()
    assert {"o0", "mine"} <= set(rv.load_review_history(tmp_path)["reviewed"])


# ---- 8. human image credit adjacency --------------------------------------------------------------------------------------

def _img(extra):
    return ('<p>The Nepali film festival opens in Dallas on Saturday with 20 films.</p>'
            '<p><img src="https://images.example.org/p.jpg"></p>' + extra)


def test_inline_image_notes_missing_adjacent_credit(cfg, tmp_path, corroboration):
    far = _img("<p>Tickets are sold online.</p><p>More text here.</p><p>Photo: Ram Thapa</p>")
    near = _img("<p>Photo: Ram Thapa</p><p>Tickets are sold online.</p>")
    bare = _img("<p>Photo:</p>")
    for content, missing_credit in [(far, True), (near, False), (bare, True)]:
        env, _ = make_env(cfg, tmp_path, [human_article(content=content)], human_llm(), enforce=False)
        rep = rv.review_article(env, "h1")
        assert rep["decision"] != "flag_for_author"
        image_gate = next(g for g in rep["gates"] if g["name"] == "image_credit")
        assert image_gate["ok"] and image_gate["warn"] == missing_credit
        assert ("without a credit line" in image_gate["detail"]) == missing_credit


# ---- LOW -----------------------------------------------------------------------------------------------------------------

def test_ids_respect_lookback_unless_ignored(cfg, tmp_path):
    env, api = make_env(cfg, tmp_path, [bot_article("old", 100), bot_article("new", 2)], FakeLLM())
    ids, skipped = rv.select_scope(env, 48, 20, ["old", "new"])
    assert ids == ["new"] and "lookback" in skipped[0]["reason"]
    assert rv.select_scope(env, 48, 20, ["old", "new"], ignore_lookback=True)[0] == ["old", "new"]


def test_human_min_age_default_30_bot_0(cfg, tmp_path, corroboration):
    assert cfg["review"]["min_age_minutes_human"] == 30 and cfg["review"]["min_age_minutes"] == 0
    art = human_article(createdAt=(NOW - timedelta(minutes=10)).replace(tzinfo=None).isoformat())
    env, api = make_env(cfg, tmp_path, [art], human_llm(), enforce=True)
    rep = rv.review_article(env, "h1")
    assert rep["deferred"] and rep["record"] is False and not api.ops("PUT")


def test_advisory_history_trimmed():
    merged = rv.merge_history({"advisory": [{"i": i} for i in range(400)]}, {"advisory": [{"i": i} for i in range(400, 700)]}, 500)
    assert len(merged["advisory"]) == 500 and merged["advisory"][-1] == {"i": 699}


def test_devanagari_month_word_boundaries():
    assert all(d["m"] is None for d in nepali_dates.detect_dates("२० पुस्तक २०८१"))
    assert any(d["m"] == 9 for d in nepali_dates.detect_dates("२० पुस २०८१"))
    assert nepali_dates.detect_dates("२० पौष २०८१ मा")


# ---- flag for author -------------------------------------------------------------------------------------------------------

def _flag_env(cfg, tmp_path, corroboration_verdict="uncorroborated", **kw):
    return make_env(cfg, tmp_path, [human_article(**kw)], human_llm(corroboration_verdict), enforce=True)


def test_human_failure_flags_title_and_excerpt_body_untouched(cfg, tmp_path, corroboration):
    art = human_article()
    env, api = make_env(cfg, tmp_path, [art], human_llm("uncorroborated"), enforce=True)
    rep = rv.review_article(env, "h1")
    assert rep["decision"] == "flag_for_author" and rep["flagged"] and not api.ops("PATCH")
    now = api.arts["h1"]
    assert now["title"] == "[Needs update] " + art["title"] and now["title"].count("[Needs update]") == 1
    assert now["excerpt"].startswith("Review: ") and now["excerpt"].endswith(" — " + art["excerpt"])
    assert len(now["excerpt"]) - len(art["excerpt"]) <= 280 and "<" not in now["excerpt"]
    assert now["content"] == art["content"] and now["tags"] == art["tags"] and now["seoTitle"] == art["seoTitle"]
    assert now["status"] == "pending"
    rv.record_review(env, "h1", rep)
    e = env.hist["reviewed"]["h1"]
    assert e["flagged"] and e["flag_count"] == 1 and e["flag_log"][0]["original_title"] == art["title"]
    assert e["flag_log"][0]["original_excerpt"] == art["excerpt"] and e["flag_log"][0]["reasons"]


def test_flag_text_idempotent_and_title_limit():
    t, e = "Some title", "An excerpt."
    nt, ne, ot, oe = rv.flag_text(t, e, ["a problem"])
    entry = {"flagged": True, "flag_log": [{"original_title": t, "original_excerpt": e, "new_excerpt": ne}]}
    nt2, ne2, ot2, oe2 = rv.flag_text(nt, ne, ["a problem"], entry)
    assert (nt2, ne2, ot2, oe2) == (nt, ne, t, e)
    nt3, *_ = rv.flag_text("x" * 600, e, ["r"])
    assert len(nt3) <= 500 and nt3.endswith("…") and nt3.startswith("[Needs update] ")
    assert len(rv.flag_text(t, e, ["r" * 400])[1]) - len(e) <= 280


def test_flagged_post_not_eligible_until_author_edits_and_clears_marker(cfg, tmp_path, corroboration):
    env, api = _flag_env(cfg, tmp_path)
    doc = rv.run_review(env, None, 48, 20, "local", tmp_path / "runs" / "r1")
    assert doc["articles"][0]["decision"] == "flag_for_author"
    puts = len(api.ops("PUT"))
    env2 = rv.ReviewEnv(cfg, api, human_llm("uncorroborated"), tmp_path, "t2", True, "u", now=NOW,
                        fetch=lambda u: (u, "<html/>"), search_fn=lambda b, q: [])
    assert rv.select_scope(env2, 48, 20, None)[0] == []                     # unchanged: waiting for the author
    api.arts["h1"]["content"] += "<p>Added line by the author.</p>"          # edited but marker kept
    assert rv.select_scope(env2, 48, 20, None)[0] == []
    api.arts["h1"]["title"] = api.arts["h1"]["title"].replace("[Needs update] ", "")   # marker cleared
    assert rv.select_scope(env2, 48, 20, None)[0] == ["h1"]
    assert len(api.ops("PUT")) == puts and not api.ops("PATCH")


def test_old_flagged_post_eligible_regardless_of_age_but_not_after_30_days(cfg, tmp_path, corroboration):
    env, api = _flag_env(cfg, tmp_path, createdAt=ago(24 * 20))
    rv.run_review(env, None, 24 * 30, 20, "local", tmp_path / "runs" / "r1")
    api.arts["h1"]["title"] = api.arts["h1"]["title"].replace("[Needs update] ", "") + "!"
    assert rv.select_scope(env, 48, 20, None)[0] == ["h1"]                  # created 20 days ago, outside the 48 h window
    env.hist["reviewed"]["h1"]["flagged_at"] = (NOW - timedelta(days=31)).isoformat()
    assert rv.select_scope(env, 48, 20, None)[0] == []


def test_third_flag_holds_for_human_moderator(cfg, tmp_path, corroboration):
    env, api = _flag_env(cfg, tmp_path)
    env.hist["reviewed"]["h1"] = {"flagged": True, "flag_count": 2, "flag_hash": "old", "flagged_at": NOW.isoformat()}
    rep = rv.review_article(env, "h1")
    assert rep["decision"] == "hold" and rep["escalated"] and "human moderator" in rep["decision_reason"]
    assert not api.ops("PUT") and not api.ops("PATCH")
    rv.record_review(env, "h1", rep)
    assert not rv.flag_eligible(env.hist["reviewed"]["h1"], {"status": "pending", "reviewHash": "new", "title": "x"}, NOW)


def test_flagged_or_marked_post_is_never_published(cfg, tmp_path, corroboration):
    art = human_article(title="[Needs update] Nepali film festival opens in Dallas")
    env, api = make_env(cfg, tmp_path, [art], human_llm("corroborated"), enforce=True)
    rep = rv.review_article(env, "h1")
    assert rep["decision"] != "publish" and not api.ops("PATCH") and rep.get("published") is not True
    b = bot_article(title="[Needs update] Kathmandu quake rattles the valley")
    env, api = make_env(cfg, tmp_path, [b], bot_llm(*ALL_OK), enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and not api.ops("PATCH") and not api.ops("PUT")


def test_bot_posts_are_never_flagged(cfg, tmp_path):
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm("contradicted", "supported", "supported", "supported"), enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "hold" and not api.ops("PUT") and "flag" not in rep


def test_human_seo_only_issue_is_published_unchanged(cfg, tmp_path, corroboration):
    env, api = make_env(cfg, tmp_path, [human_article()], human_llm("corroborated"), enforce=True)
    rep = rv.review_article(env, "h1")
    assert rep["decision"] == "publish" and rep["published"] is True and not api.ops("PUT")
    assert not api.arts["h1"]["title"].startswith("[Needs update]")


def test_flag_advisory_writes_nothing_and_reports_plan(cfg, tmp_path, corroboration):
    env, api = make_env(cfg, tmp_path, [human_article()], human_llm("uncorroborated"), enforce=False)
    doc = rv.run_review(env, None, 48, 20, "local", tmp_path / "runs" / "r1")
    assert not api.ops("PUT") and not api.ops("PATCH")
    a = doc["articles"][0]
    assert a["decision"] == "flag_for_author" and a["flag_plan"]["new_title"].startswith("[Needs update] ")
    assert "Flag for author" in (tmp_path / "runs" / "r1" / "report.md").read_text(encoding="utf-8")


def test_flag_stops_when_author_edits_during_review(cfg, tmp_path, corroboration):
    env, api = make_env(cfg, tmp_path, [human_article()], human_llm("uncorroborated"), enforce=True)
    api.edit_on_get = 2
    rep = rv.review_article(env, "h1")
    assert rep["stopped"] and not api.ops("PUT")


# ---- compact sources line (owner decision 2026-12-06) ---------------------------------------------------------------------

from pipeline import publisher, source_gatherer  # noqa: E402
from pipeline import config as cfgmod  # noqa: E402
from tests.test_reviewer import OLD_FOOTER  # noqa: E402


def test_new_footer_shape_survives_bleach_and_has_no_ai_text():
    srcs = [{"url": "https://kathmandupost.com/a", "publisher": "Kathmandu Post", "domain": "kathmandupost.com", "title": "Long title", "date": "2026-12-07"},
            {"url": "https://apnews.com/b", "publisher": "AP", "domain": "apnews.com", "title": "t"}]
    html = publisher.build_content("<p>Body.</p>", srcs, "Photo: Wikimedia Commons", "https://commons.wikimedia.org/wiki/File:X.jpg")
    assert '<section class="pmst-sources"><p class="pmst-sources-line"><small>Sources: ' in html
    assert "AI assistance" not in html and "Long title" not in html and "2026" not in html
    foot = rv.parse_footer(html)
    assert not foot["legacy"] and [s["url"] for s in foot["sources"]] == ["https://kathmandupost.com/a", "https://apnews.com/b"]
    assert foot["image_credit"] == "Photo: Wikimedia Commons"


def test_publish_gate_compact_line_missing_links_and_old_disclosure():
    c = cfgmod.load_config(None, {})
    allow = source_gatherer.build_allowlist(c)
    ok = publisher.build_content("<p>x</p>", [{"url": "https://kathmandupost.com/a", "publisher": "KP", "domain": "kathmandupost.com"},
                                              {"url": "https://apnews.com/b", "publisher": "AP", "domain": "apnews.com"}])
    mt = int(c["max_trust_tier"])
    assert publisher.footer_check(c, ok, allow, mt) is None
    one = publisher.build_content("<p>x</p>", [{"url": "https://apnews.com/b", "publisher": "AP", "domain": "apnews.com"}])
    assert publisher.footer_check(c, one, allow, mt) is None      # Flow v3: one allowlisted link is enough
    assert "missing" in publisher.footer_check(c, "<p>x</p>", allow, mt)
    assert "AI disclosure" in publisher.footer_check(c, "<p>x</p>" + OLD_FOOTER, allow, mt)
    evil = ok.replace("kathmandupost.com", "evil.example")
    assert "allowlist" in publisher.footer_check(c, evil, allow, mt)
    assert publisher.footer_check(c, ok, allow, mt, {"image_credit": "Photo: X"}) is None


def test_reviewer_normalizes_old_bot_footer_with_identical_links(cfg, tmp_path):
    art = bot_article(content=BOT_BODY + OLD_FOOTER, imageKey="media/u/x")
    seed_pipeline(tmp_path, "quake-b1")
    env, api = make_env(cfg, tmp_path, [art], bot_llm(*ALL_OK), enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "fix_then_publish" and rep["published"] is True
    assert [f["kind"] for f in rep["fixes"]] == ["footer"]
    assert "owner decision 2026-12-06" in rep["fixes"][0]["reason"]
    new = api.arts["b1"]["content"]
    assert new.startswith(BOT_BODY) and "AI assistance" not in new and "<ol>" not in new
    before, after = rv.parse_footer(OLD_FOOTER), rv.parse_footer(new)
    assert [s["url"] for s in before["sources"]] == [s["url"] for s in after["sources"]]
    assert after["credit"]["url"] == before["credit"]["url"] and after["image_credit"] == "Photo: Wikimedia Commons"
    assert [s["label"] for s in after["sources"]] == ["The Kathmandu Post", "AP"]
    assert rv.normalize_footer(new) is None                                  # idempotent: nothing to rewrite


def test_human_post_footer_never_touched(cfg, tmp_path, corroboration):
    art = human_article(content=human_article()["content"] + OLD_FOOTER)
    env, api = make_env(cfg, tmp_path, [art], human_llm("corroborated"), enforce=True)
    rep = rv.review_article(env, "h1")
    assert all(f["kind"] != "footer" for f in rep["fixes"])
    assert OLD_FOOTER in api.arts["h1"]["content"]


def test_bot_with_legacy_footer_but_no_links_holds(cfg, tmp_path):
    art = bot_article(content=BOT_BODY + '<section class="pmst-sources"><h3>Sources</h3><ol></ol></section>')
    env, api = make_env(cfg, tmp_path, [art], bot_llm(*ALL_OK), enforce=True)
    assert rv.review_article(env, "b1")["decision"] == "hold" and not api.ops("PATCH")


def test_removal_falls_back_to_live_run_files_for_old_history(cfg, tmp_path):
    """History entry without claims/unclaimed (pre-change post) -> use the live run's write.json verification."""
    hist = tmp_path / "runs" / "content_history.json"
    hist.parent.mkdir(parents=True, exist_ok=True)
    hist.write_text(json.dumps([{"external_id": "ext1", "slug": "quake-b1", "dry_run": False, "posted_at": ago(1.5), "title": "t"}]))

    def run(name, dry, slug="quake-b1"):
        d = tmp_path / "runs" / name
        d.mkdir()
        (d / "summary.json").write_text(json.dumps({"run_id": name, "dry_run": dry}))
        (d / "publish.json").write_text(json.dumps({"results": [{"topic": "T", "result": "posted", "slug": slug, "id": "b1",
                                                                  "external_id": "ext1", "status": "pending"}]}))
        (d / "write.json").write_text(json.dumps({"articles": [{"topic": {"topic": "T"}, "draft": {"claims": [
            {"text": "Rescue teams searched buildings."}]}, "verification": {"unclaimed": ["number 500 million"],
            "flags": ["unclaimed: 'For Nepali fans in the US...'"]}}]}))
    run("20261206T000000Z", True)                      # a dry run is ignored
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*REMOVE), enforce=True)
    assert rv.review_article(env, "b1")["decision"] == "hold"          # only a dry run exists -> no record
    run("20261206T232838Z", False)
    before = (tmp_path / "runs" / "20261206T232838Z" / "write.json").read_text()
    env, api = make_env(cfg, tmp_path, [bot_article()], bot_llm(*REMOVE), enforce=True)
    rep = rv.review_article(env, "b1")
    assert rep["decision"] == "fix_then_publish" and rep["published"] is True
    assert (tmp_path / "runs" / "20261206T232838Z" / "write.json").read_text() == before     # read-only


# ---- never-auto floor (stems + Devanagari), unknown age, flagged re-entry -----------------------------------

@pytest.mark.parametrize("text", [
    "Actor killed in road accident", "Singer found dead at home", "Police arrested two men", "Court hears fraud case",
    "Minister opens hospital", "Bandh called in Kathmandu", "Protesters gather", "Covid vaccine drive", "Drugs smuggling ring",
    "सडक दुर्घटनामा अभिनेताको मृत्यु", "गायकको हत्या", "प्रहरीले पक्राउ गर्‍यो", "सरकारले चुनाव घोषणा गर्‍यो",
    "अस्पतालमा उपचार", "खोपको अभियान", "घाइतेहरू अस्पताल पुर्‍याइए"])
def test_never_auto_floor_matches(text):
    terms = cfgmod_terms()
    assert any(rv._has_never_term(text, t) for t in terms), text


def test_never_auto_floor_word_boundaries():
    terms = cfgmod_terms()
    assert not any(rv._has_never_term("Concert at the stadium delights fans", t) for t in terms)
    assert not any(rv._has_never_term("काठमाडौंमा नयाँ फिल्म रिलिज", t) for t in terms)
    assert rv._has_never_term("रोगहरू बढे", "रोग") and not rv._has_never_term("रोगन लगाइयो", "रोग")


def cfgmod_terms():
    from pipeline import config as cfgmod
    return cfgmod.load_config(None, {})["review"]["never_auto_terms"]


@pytest.mark.parametrize("kind", ["bot", "human"])
def test_keyword_hit_holds_and_never_publishes(cfg, tmp_path, corroboration, kind):
    if kind == "bot":
        art = bot_article(content=BOT_BODY.replace("Rescue teams", "An actor was killed in a crash. Rescue teams") + FOOTER)
        env, api = make_env(cfg, tmp_path, [art], bot_llm(*ALL_OK), enforce=True)
        rep = rv.review_article(env, "b1")
    else:
        art = human_article(title="सडक दुर्घटनामा अभिनेताको मृत्यु")
        env, api = make_env(cfg, tmp_path, [art], human_llm("corroborated"), enforce=True)
        rep = rv.review_article(env, "h1")
    assert rep["decision"] == "hold" and "never_auto" in rep["decision_reason"]
    assert not api.ops("PATCH") and not api.ops("PUT")


def test_unknown_age_holds(cfg, tmp_path, corroboration):
    art = human_article(createdAt="not-a-date")
    env, api = make_env(cfg, tmp_path, [art], human_llm("corroborated"), enforce=True)
    rep = rv.review_article(env, "h1")
    assert rep["decision"] == "hold" and "unknown age" in rep["decision_reason"] and not api.ops("PATCH")


def test_flagged_reentry_waits_min_age_after_first_seen_change(cfg, tmp_path, corroboration):
    env, api = _flag_env(cfg, tmp_path, createdAt=ago(24))
    rv.record_review(env, "h1", rv.review_article(env, "h1"))                 # flagged once
    api.arts["h1"]["title"] = api.arts["h1"]["title"].replace("[Needs update] ", "") + "!"
    rep = rv.review_article(env, "h1")                                         # first sighting of the change
    assert rep["deferred"] and rep["record"] is False and not api.ops("PATCH")
    assert env.hist["reviewed"]["h1"]["changed_seen"]["at"]
    rep = rv.review_article(env, "h1")                                         # seen just now: still waiting
    assert rep["deferred"] and not api.ops("PATCH")
    env.hist["reviewed"]["h1"]["changed_seen"]["at"] = (NOW - timedelta(minutes=45)).isoformat()
    rep = rv.review_article(env, "h1")
    assert not rep.get("deferred")
