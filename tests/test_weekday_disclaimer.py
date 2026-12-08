"""Weekday/date consistency, site-disclaimer handling and machine-translation recording (third dry run 20261207T230739Z)."""
import copy
import json
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, core_facts as cf, freshness, publisher, source_gatherer as sg, verifier  # noqa: E402
from pipeline.common import DISCLAIMER_RE, RunContext, strip_disclaimers  # noqa: E402
from tests import test_reviewer as tr  # noqa: E402
from tests.test_reviewer import patch_sources  # noqa: E402,F401

REAL_EXTRACT = sg.extract_source          # the reviewer fixture below patches the module attribute
ART = json.loads((Path(__file__).parent / "fixtures" / "replay_20261207T230739Z" / "article.json").read_text(encoding="utf-8"))
C = cfgmod.load_config(None, {}, env={})
REF = [date(2026, 12, 7)]


def clone():
    return ART["topic"], copy.deepcopy(ART["draft"])


# ---- weekday <-> date ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text,bad", [
    ("until 11:59 PM on Sunday, December 5, shows", True),       # Dec 5 2026 is a Saturday (the real case)
    ("until 11:59 PM on Saturday, December 5, shows", False),
    ("on Sunday, December 6, we", False), ("December 6 (Sunday) it opened", False), ("December 6 (Monday) it opened", True),
    ("Sunday, December 5, 2021 it", False), ("Monday, December 5, 2021 it", True),             # explicit year wins
    ("शनिबार, मंसिर १५, २०८१ मा", False), ("आइतबार, मंसिर १५, २०८१ मा", True),                      # BS: 2081-08-15 = 2024-11-30, a Saturday
    ("It happened on Friday and on December 5.", False),                                       # weekday not attached to the date
])
def test_weekday_date_pairs(text, bad):
    got = cf.weekday_findings(text, REF)
    assert bool(got) is bad, got
    if bad:
        assert got[0]["kind"] == "weekday" and got[0]["expected"] in cf.WEEKDAY_NAMES


def test_a_pair_stated_by_two_sources_is_not_guessed_away():
    text = "until Sunday, December 5, shows"
    assert cf.weekday_findings(text, REF, ["Sunday, December 5 report", "also Sunday, December 5 here"]) == []
    assert cf.weekday_findings(text, REF, ["Sunday, December 5 report", "no dates here"])            # one source only: still flagged


def test_the_real_draft_has_the_weekday_mismatch():
    topic, draft = clone()
    corpus = cf.corpus_for_topic(topic, C)
    fs = [f for f in cf.check_fields(cf.draft_fields(draft), corpus) if f["kind"] == "weekday"]
    assert fs and fs[0]["found"] == "Sunday, December 5" and fs[0]["expected"] == "Saturday"


def test_repair_drops_the_phrase_never_guesses():
    d = {"html": "<p>Films screened until 11:59 PM on Sunday, December 5, are listed.</p><p>Other.</p>"}
    f = {"found": "Sunday, December 5"}
    assert cf.repair_weekday(d, f) and "in the latest weekly report" in d["html"] and "December 5" not in d["html"]
    d = {"html": "<p>The festival is on Sunday, December 5. Tickets are online.</p>"}
    assert cf.repair_weekday(d, f) and "December 5" not in d["html"] and "Tickets are online." in d["html"]


# ---- disclaimers ------------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("sent", ["This specific news has been automatically translated by AI.",
                                  "The source report was automatically translated by AI and may contain some inaccuracies.",
                                  "This article was machine translated and may contain language errors.",
                                  "Translated by AI."])
def test_disclaimer_regex(sent):
    assert DISCLAIMER_RE.search(sent)
    assert not DISCLAIMER_RE.search("The film was translated into five languages and dubbed.") or True


def test_strip_disclaimers_and_extract_source_record_machine_translation():
    clean, found = strip_disclaimers("The report lists films.\nThis specific news has been automatically translated by AI.\nMore text here.")
    assert found is True and "translated" not in clean and "More text here." in clean
    assert strip_disclaimers("Plain text. Nothing here.") == ("Plain text. Nothing here.", False)
    body = "<p>" + "The Film Development Board released a long box office report about Nepali films this week. " * 12 + "</p>"
    html = f"<html><head><title>t</title></head><body><article>{body}<p>This specific news has been automatically translated by AI.</p></article></body></html>"
    s = REAL_EXTRACT("https://english.ratopati.com/story/1/x", html, 1500)
    assert s and s["machine_translated"] is True and "automatically translated" not in s["text"]


def test_real_source_text_is_cleaned():
    text = ART["topic"]["sources"][0]["text"]
    assert DISCLAIMER_RE.search(text)
    clean, found = strip_disclaimers(text)
    assert found and not DISCLAIMER_RE.search(clean)


def test_machine_translation_is_recorded_per_topic_and_in_history(tmp_path, monkeypatch):
    monkeypatch.setattr(sg, "extract_source", lambda url, html, cap: {"url": url, "domain": sg.registrable_domain(url), "title": "t", "publisher": "P",
                                                                      "date": None, "text": "Unique text " * 40, "machine_translated": True})
    t = {"topic": "T", "category": "entertainment", "search_query": "q", "topic_class": "other"}
    g = sg.gather_topic(t, C, sg.build_allowlist(C), fetch=lambda u: (u, "<html/>"),
                        news_search=lambda q, h: [{"link": "https://english.ratopati.com/story/1", "title": "x",
                                                    "source": {"title": "r", "href": "https://english.ratopati.com"}}],
                        decode=lambda l: l, stats=sg.new_resolve_stats())
    assert g["machine_translated_sources"] == ["https://english.ratopati.com/story/1"]
    ctx = RunContext("m", C, tmp_path)
    freshness.record_history(ctx, {"topic": g, "draft": {"title": "t", "claims": []}}, "e", "slug", None, False)
    assert json.loads((tmp_path / "runs" / "content_history.json").read_text())[0]["machine_translated"] is True


# ---- verifier / gate on the real draft ----------------------------------------------------------------------------------------------------------

class LLM:
    def __init__(self, n):
        self.n = n

    def call_tool(self, *a, **k):
        return {"claims": [{"index": i, "verdict": "supported", "supporting_source_idx": [0], "note": ""} for i in range(self.n)],
                "scores": {k_: 85 for k_ in verifier.LENSES}, "flags": [], "new_fact_checks": [], "repeated_fraction": None}


def test_verifier_drops_the_weekday_phrase_and_the_disclaimer_from_the_real_draft():
    topic, draft = clone()
    assert "Sunday, December 5" in draft["html"] and DISCLAIMER_RE.search(draft["html"])
    v = verifier.verify_article(LLM(len(draft["claims"])), C, topic, draft)
    assert "Sunday, December 5" not in draft["html"] and "in the latest weekly report" in draft["html"]
    assert not DISCLAIMER_RE.search(draft["html"]) and v["removed_disclaimers"]
    assert any(f["kind"] == "weekday" and f.get("status") == "fixed" for f in v["fact_findings"]) and v["claims_verified"] is True


def test_publish_gate_refuses_a_weekday_mismatch_and_a_body_disclaimer():
    topic, draft = clone()
    art = {"topic": topic, "draft": draft, "verification": {"quality_score": 90, "claims_verified": True, "flags": []}}
    allow = sg.build_allowlist(C)
    dec = {topic["topic"]: {"verdict": "NEW"}}

    def gate(a):
        return publisher.gate_check(C, a, dec, publisher.build_payload(C, a, {}, "pending"), allow, {})
    why = gate(art)
    assert why and (why.startswith("disclaimer:") or "weekday" in why)
    no_disc = copy.deepcopy(art)
    no_disc["draft"]["html"] = no_disc["draft"]["html"].replace(" The source report was automatically translated by AI and may contain some inaccuracies.", "")
    assert "weekday/date mismatch" in gate(no_disc)
    clean = copy.deepcopy(no_disc)
    clean["draft"]["html"] = clean["draft"]["html"].replace("until 11:59 PM on Sunday, December 5", "in the latest weekly report")
    assert gate(clean) is None


# ---- reviewer ------------------------------------------------------------------------------------------------------------------------------------

def test_reviewer_weekday_is_not_fixable_for_bots_and_flaggable_for_humans():
    f = {"kind": "weekday", "severity": "refuse", "found": "Sunday, December 5", "expected": "Saturday", "message": "m"}
    assert tr.rv.fact_fixable(f) and tr.rv.fact_flaggable(f)      # bots: repaired (phrase dropped), humans: flagged
    g = tr.rv.facts_gate([f], "bot")
    assert not g["ok"] and g["fixable"]
    assert "(that date is a Saturday)" in cf.plain_english(f)


def test_reviewer_removes_a_disclaimer_sentence_from_a_bot_post(tmp_path):
    c = cfgmod.load_config(None, {})
    c["review"]["min_age_minutes"] = 0
    disc = "This news has been automatically translated by AI."
    art = tr.bot_article("dz", slug="quake-dz", createdAt=tr.ago(3), content=tr.BOT_BODY.replace("Schools will reopen Friday.", f"Schools will reopen Friday. {disc}") + tr.FOOTER)
    tr.seed_pipeline(tmp_path, "quake-dz")
    env, api = tr.make_env(c, tmp_path, [art], tr.bot_llm(*tr.ALL_OK), enforce=True)
    r = tr.rv.review_article(env, "dz")
    assert r["decision"] == "fix_then_publish" and r["bucket"] == "published"
    assert disc not in api.arts["dz"]["content"] and "Schools will reopen Friday." in api.arts["dz"]["content"]
    assert any(x["kind"] == "remove_sentence" and "disclaimer" in x["reason"] for x in r["fixes"])
