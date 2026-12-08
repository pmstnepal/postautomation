"""Replay of review_20261207T235238Z (Kabaddi 5): the reviewer model called a correctly DERIVED date a contradiction."""
import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, core_facts as cf, verifier  # noqa: E402
from tests import test_reviewer as tr  # noqa: E402
from tests.test_reviewer import patch_sources  # noqa: E402,F401

FIX = json.loads((Path(__file__).parent / "fixtures" / "replay_20261207T235238Z" / "run.json").read_text(encoding="utf-8"))
ART, REV = FIX["article"], FIX["review"]
SRC = ART["topic"]["sources"][0]
SENT = next(c["sentence"] for c in REV["model"]["claims"] if c["verdict"] == "contradicted")
CFG = cfgmod.load_config(None, {})
CFG["review"]["min_age_minutes"] = 0


def srcs():
    return [dict(SRC, loaded=True)]


def api_article():
    return tr.bot_article("kb", slug=REV["slug"], title=REV["title"], createdAt=REV["created_at"][:19],
                          content=ART["draft"]["html"] + tr.FOOTER, category="entertainment", excerpt=ART["draft"]["excerpt"],
                          seoTitle=ART["draft"]["seo"]["title"], seoDescription=ART["draft"]["seo"]["description"],
                          seoFocusKeyword=ART["draft"]["seo"]["focus_keyword"], tags=ART["draft"]["seo"]["keywords"])


class ModelLLM:
    """The real (saved) reviewer model answer: the date sentence 'contradicted', everything else as recorded."""

    def __init__(self, claims=None, flags=None):
        self.claims = claims if claims is not None else REV["model"]["claims"]
        self.flags = flags if flags is not None else REV["model"]["flags"]
        self.seen_user = ""

    def call_tool(self, model, system, user, tool, *a, **k):
        self.seen_user = user
        return {"claims": [{"sentence": c["sentence"], "verdict": c["verdict"], "supporting_source_idx": c["supporting_source_idx"], "note": c["note"]}
                           for c in self.claims], "topic_class": "none", "flags": self.flags}


def env_for(tmp_path, llm):
    env, api = tr.make_env(CFG, tmp_path, [api_article()], llm, enforce=False)
    return env, api


def check(tmp_path, llm):
    env, _ = env_for(tmp_path, llm)
    return tr.rv.bot_model_check(env, api_article(), srcs()), llm


# ---- 1. the model is told the pipeline's date context -----------------------------------------------------------------------------------------

def test_reviewer_model_gets_the_date_context(tmp_path):
    model, llm = check(tmp_path, ModelLLM())
    assert "<date_context" in llm.seen_user.replace("src_", "") or "date_context" in llm.seen_user
    assert "source publication dates: 2026-12-07 (Monday)" in llm.seen_user
    assert "relative phrase resolved by code: &quot;on Monday&quot; in a source = Monday, December 7" in llm.seen_user
    assert "source date problem" in llm.seen_user and "Sunday, December 5" in llm.seen_user        # the source's own inconsistency
    assert "SUPPORTED" in llm.seen_user
    assert model["date_context"]


# ---- 2. deterministic downgrade of a date-only contradiction ---------------------------------------------------------------------------------------

def test_the_real_false_contradiction_is_downgraded_to_a_date_note(tmp_path):
    model, _ = check(tmp_path, ModelLLM())
    c = next(x for x in model["claims"] if x["sentence"] == SENT)
    assert c["verdict"] == "supported" and c["original_verdict"] == "contradicted" and "date wording only" in c["downgraded"]
    assert model["date_downgrades"] == [SENT]
    g = tr.rv.claims_gate_bot(model)
    assert g["ok"] is True


def test_numbers_or_names_still_contradict_exactly(tmp_path):
    claims = copy.deepcopy(REV["model"]["claims"])
    for c in claims:
        if c["verdict"] == "contradicted":
            c["sentence"] = c["sentence"].replace("425,671", "425,000")             # a wrong figure: NOT date-only
    art = api_article()
    art["content"] = art["content"].replace("425,671 tickets sold, according", "425,000 tickets sold, according")
    env, _ = tr.make_env(CFG, tmp_path, [art], ModelLLM(claims), enforce=False)
    model = tr.rv.bot_model_check(env, art, srcs())
    bad = [c for c in model["claims"] if c["verdict"] == "contradicted"]
    assert len(bad) == 1 and "downgraded" not in bad[0] and not bad[0].get("date_only")
    assert tr.rv.claims_gate_bot(model)["ok"] is False


def test_a_wrong_date_with_correct_facts_stays_a_hold_marked_date_only(tmp_path):
    claims = copy.deepcopy(REV["model"]["claims"])
    sent = SENT.replace("Monday, December 7", "Monday, December 9")                        # Dec 9 2026 is a Wednesday: the date is wrong
    for c in claims:
        if c["verdict"] == "contradicted":
            c["sentence"] = sent
    art = api_article()
    art["content"] = art["content"].replace("Monday, December 7", "Monday, December 9")
    env, _ = tr.make_env(CFG, tmp_path, [art], ModelLLM(claims), enforce=False)
    model = tr.rv.bot_model_check(env, art, srcs())
    c = next(x for x in model["claims"] if x["sentence"] == sent)
    assert c["verdict"] == "contradicted" and c.get("date_only") is True          # facts verified exactly; only the date wording is in doubt


def test_a_non_date_contradiction_is_never_downgraded(tmp_path):
    claims = [{"sentence": SENT, "verdict": "contradicted", "supporting_source_idx": [], "note": "the source says Pension Patta leads, not Kabaddi 5"}]
    model, _ = check(tmp_path, ModelLLM(claims, flags=["Wrong film leads"]))
    assert model["claims"][0]["verdict"] == "contradicted"
    assert "downgraded" not in model["claims"][0]


# ---- end to end through the reviewer: not held any more -----------------------------------------------------------------------------------------------

def test_replayed_review_no_longer_holds_the_post_for_the_date(tmp_path, monkeypatch):
    art = api_article()
    tr.seed_pipeline(tmp_path, art["slug"], claims=[c["sentence"] for c in REV["model"]["claims"]], unclaimed=[])
    env, api = tr.make_env(CFG, tmp_path, [art], tr.FakeLLM(review_bot_claims=ModelLLM().call_tool(None, None, "", "x") | {"topic_class": "none"},
                                                            judge_freshness={}), enforce=True)
    monkeypatch.setattr(tr.rv.source_gatherer, "extract_source", lambda url, html, cap: dict(SRC, url=url))
    monkeypatch.setattr(tr.rv, "load_footer_sources", lambda env_, foot, cat=None: srcs())
    r = tr.rv.review_article(env, "kb")
    assert "contradicted" not in r["decision_reason"] and r["model"]["date_downgrades"] == [SENT]


# ---- 4. wording of a date-only hold ------------------------------------------------------------------------------------------------------------------

def G(name, ok=False, detail="d"):
    return {"name": name, "ok": ok, "fixable": False, "detail": detail, "warn": False}


def test_date_only_holds_say_so_and_other_holds_do_not():
    rep = {"decision": "hold", "decision_reason": "claims", "author_type": "bot", "gates": [G("claims")],
           "model": {"claims": [{"sentence": "S. on Monday, December 9.", "verdict": "contradicted", "date_only": True},
                                {"sentence": "T.", "verdict": "supported"}]}}
    b, why = tr.rv.bucket_for(None, rep)
    assert b == "awaiting_owner" and why.startswith("date wording only - facts verified:")
    rep2 = copy.deepcopy(rep)
    rep2["model"]["claims"][0].pop("date_only")                                  # a real contradiction
    assert tr.rv.bucket_for(None, rep2)[0] == "not_recommended"
    rep3 = copy.deepcopy(rep)
    rep3["model"]["claims"].append({"sentence": "U.", "verdict": "unsupported"})
    assert tr.rv.bucket_for(None, rep3)[0] != "awaiting_owner" or "date wording only" not in tr.rv.bucket_for(None, rep3)[1]
    rep4 = {"decision": "hold", "decision_reason": "dates", "author_type": "bot", "gates": [G("dates", detail="wrong pair")], "model": {}}
    assert tr.rv.bucket_for(None, rep4)[0] == "not_recommended"                   # no sentence-level check ran: nothing was verified


# ---- 3. writer: no resolved dates where the source contradicts itself, no filler -----------------------------------------------------------------------

def test_facts_table_lists_the_source_date_problem_and_the_prompt_forbids_filler():
    t = cf.facts_table([SRC])
    assert "SOURCE DATE PROBLEMS" in t and "Sunday, December 5" in t and "that date is a Saturday" in t
    from pipeline.llm import load_prompt
    for name in ("writer", "followup"):
        p = load_prompt(name)
        assert "on the cutoff day" in p and "SOURCE DATE PROBLEMS" in p and "latest weekly report" in p


def test_filler_phrase_is_rephrased_by_the_verifier():
    d = {"html": "<p>The report covers films screened until 11:59 PM on the cutoff day, according to reports.</p>"}
    assert verifier.repair_filler(d) and "cutoff day" not in d["html"] and "in its latest weekly report" in d["html"]
    d2 = {"html": "<p>The report covers films screened on the same day.</p>"}
    assert verifier.repair_filler(d2) == []


def test_the_real_draft_filler_is_repaired():
    d = copy.deepcopy(ART["draft"])
    assert "cutoff day" in d["html"]
    verifier.repair_filler(d)
    assert "cutoff day" not in d["html"]
