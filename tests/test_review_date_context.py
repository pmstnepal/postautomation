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
CFG["review"]["repair_images"] = False


def srcs():
    return [dict(SRC, loaded=True)]


def api_article():
    return tr.bot_article("kb", slug=REV["slug"], title=REV["title"], createdAt=tr.ago(3),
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

def _enforce_env(tmp_path, art, claims, monkeypatch, flags=None, extra=None):
    tr.seed_pipeline(tmp_path, art["slug"], claims=[c["sentence"] for c in claims if c["verdict"] != "contradicted"], unclaimed=[])   # the record does not cover what the model contradicts
    handlers = {"review_bot_claims": ModelLLM(claims, flags).call_tool(None, None, "", "x") | {"topic_class": "none"}, "judge_freshness": {}}
    handlers.update(extra or {})
    env, api = tr.make_env(CFG, tmp_path, [art], tr.FakeLLM(**handlers), enforce=True)
    monkeypatch.setattr(tr.rv.source_gatherer, "extract_source", lambda url, html, cap: dict(SRC, url=url))
    monkeypatch.setattr(tr.rv, "load_footer_sources", lambda env_, foot, cat=None: srcs())
    return env, api


def test_replayed_review_is_now_fixed_and_published(tmp_path, monkeypatch):
    art = api_article()
    env, api = _enforce_env(tmp_path, art, REV["model"]["claims"], monkeypatch)
    r = tr.rv.review_article(env, "kb")
    assert r["decision"] == "fix_then_publish" and r["published"] is True and r["bucket"] == "published", r["decision_reason"]
    assert r["model"]["date_downgrades"] == [SENT]
    put = api.ops("PUT")[0][2]["content"]
    assert "cutoff day" not in put and "in its latest weekly report" in put                       # the filler was rephrased
    assert "13 crore 2 lakh 84 thousand 227 rupees from 425,671 tickets" in put                    # the main figure is untouched
    assert any(f["kind"] == "rephrase" for f in r["fixes"]) and api.ops("PATCH")


def test_a_wrong_main_figure_still_holds(tmp_path, monkeypatch):
    claims = copy.deepcopy(REV["model"]["claims"])
    for c in claims:
        if c["verdict"] == "contradicted":
            c["sentence"] = c["sentence"].replace("13 crore 2 lakh", "11 crore 2 lakh")
            c["note"] = "the source says 13 crore, the article says 11 crore"
    art = api_article()
    art["content"] = art["content"].replace("13 crore 2 lakh", "11 crore 2 lakh")
    env, api = _enforce_env(tmp_path, art, claims, monkeypatch, flags=["Figure error: 11 crore vs 13 crore"])
    r = tr.rv.review_article(env, "kb")
    assert r["decision"] == "hold" and r["bucket"] == "not_recommended" and not api.ops("PUT") and not api.ops("PATCH")


def test_a_date_only_problem_is_fixed_by_dropping_the_date_phrase(tmp_path, monkeypatch):
    claims = copy.deepcopy(REV["model"]["claims"])
    for c in claims:
        if c["verdict"] == "contradicted":
            c["sentence"] = c["sentence"].replace("Monday, December 7", "Monday, December 9")
    art = api_article()
    art["content"] = art["content"].replace("Monday, December 7", "Monday, December 9")
    env, api = _enforce_env(tmp_path, art, claims, monkeypatch)
    r = tr.rv.review_article(env, "kb")
    assert r["decision"] == "fix_then_publish" and r["published"] is True, r["decision_reason"]
    put = api.ops("PUT")[0][2]["content"]
    assert "December 9" not in put and "released on Monday" not in put
    assert "13 crore 2 lakh 84 thousand 227 rupees from 425,671 tickets sold" in put and any(f["kind"] == "date" for f in r["fixes"])


def test_a_contradicted_non_core_sentence_is_removed_and_the_post_published(tmp_path, monkeypatch):
    claims = copy.deepcopy(REV["model"]["claims"])
    tail = next(c for c in claims if "Aabaat Aama 2 is also described" in c["sentence"])
    tail.update(verdict="contradicted", note="the source never says Aabaat Aama 2 shows a strong presence")
    art = api_article()
    env, api = _enforce_env(tmp_path, art, claims, monkeypatch)
    r = tr.rv.review_article(env, "kb")
    assert r["decision"] == "fix_then_publish" and r["published"] is True, r["decision_reason"]
    assert "Aabaat Aama 2 is also described" not in api.ops("PUT")[0][2]["content"]
    assert any(f["kind"] == "remove_sentence" and "NOT a core" in f["reason"] for f in r["fixes"])


def test_removing_more_than_the_allowed_fraction_holds(tmp_path, monkeypatch):
    claims = copy.deepcopy(REV["model"]["claims"])
    n = 0
    for c in claims:
        if c["verdict"] == "supported" and "lakh" in c["sentence"] and "crore" not in c["sentence"] and c["sentence"].split(":")[0] in ("Jalaki", "Kakakiki", "Himalayan Gold", "Sarathi"):
            c.update(verdict="contradicted", note="mismatch")
            n += 1
    assert n >= 3
    art = api_article()
    env, api = _enforce_env(tmp_path, art, claims, monkeypatch)
    r = tr.rv.review_article(env, "kb")
    assert r["decision"] == "hold" and ("delete" in r["decision_reason"] or "removal not confirmed" in r["decision_reason"]) and not api.ops("PATCH")


def test_a_repair_that_fails_re_verification_holds(tmp_path, monkeypatch):
    claims = copy.deepcopy(REV["model"]["claims"])
    tail = next(c for c in claims if "Aabaat Aama 2 is also described" in c["sentence"])
    tail.update(verdict="contradicted", note="not in the source")
    art = api_article()
    env, api = _enforce_env(tmp_path, art, claims, monkeypatch)
    real = tr.rv.bot_model_check
    calls = []

    def second_pass_still_flags(env_, art_, srcs_, mode="bot_claims", rec=None):
        out = real(env_, art_, srcs_, mode, rec)
        calls.append(1)
        if len(calls) > 1:   # after the fix the model still objects to a sentence that is in the body
            first = next(c for c in out["claims"] if c["in_body"])
            first.update(verdict="unsupported")
        return out
    monkeypatch.setattr(tr.rv, "bot_model_check", second_pass_still_flags)
    r = tr.rv.review_article(env, "kb")
    assert r["decision"] == "hold" and "re-verification" in r["decision_reason"] and not api.ops("PATCH")


def test_contested_statement_is_attributed_by_the_pipelines_repair_pass(tmp_path, monkeypatch):
    claims = copy.deepcopy(REV["model"]["claims"])
    lead = next(c["sentence"] for c in claims if "Pension Patta and Batulo June hold" in c["sentence"])
    art = api_article()
    edit = {"sentence": lead, "action": "attribute", "replacement": "According to reports, " + lead[0].lower() + lead[1:]}
    env, api = _enforce_env(tmp_path, art, claims, monkeypatch, flags=["Contested statement stated as fact rather than attributed"],
                            extra={"repair_attribution": {"edits": [edit], "uncovered": []}})
    r = tr.rv.review_article(env, "kb")
    assert r["decision"] == "fix_then_publish" and any(f["kind"] == "attribution" for f in r["fixes"]), r["decision_reason"]
    assert "according to reports, pension patta" in api.ops("PUT")[0][2]["content"].lower()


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


# ---- Opus review repros (A1-A3) --------------------------------------------------------------------------------------------------------------------------

def test_a1_long_sentence_carrying_the_headline_fact_is_core_by_containment():
    art = {"title": "Nepal win the final", "excerpt": "Nepal beat India 35-30 in the final", "seoDescription": "Nepal beat India 35-30 in the final on Sunday.",
           "content": "<p>Nepal won the title on Sunday.</p><p>The team beat India 35-30 in a tense final watched by thousands of fans in Kathmandu.</p><p>Fans celebrated.</p>"}
    sent = "The team beat India 35-30 in a tense final watched by thousands of fans in Kathmandu."
    assert tr.rv.is_core_sentence(art, sent) is True
    assert tr.rv.is_core_sentence(art, "Fans celebrated across the city for hours.") is False
    nums, names = tr.rv.core_figures(art)
    assert {"35", "30"} <= nums


def test_a1_a_contradicted_headline_sentence_holds_even_when_long(tmp_path):
    cfg_ = cfgmod.load_config(None, {})
    cfg_["review"]["min_age_minutes"] = 0
    body = ("<p>Nepal won the title on Sunday, officials said.</p><p>The team beat India 35-30 in a tense final watched by thousands of fans.</p>"
            "<p>Schools will reopen Friday.</p>")
    art = tr.bot_article("cx", slug="cx-1", createdAt=tr.ago(3), content=body + tr.FOOTER, title="Nepal win the title", category="sports",
                         excerpt="Nepal beat India 35-30 in the final", seoFocusKeyword="Nepal title", seoTitle="Nepal win the title",
                         seoDescription="Nepal beat India 35-30 in the final on Sunday, officials said, as thousands of fans celebrated the national title win.",
                         tags=["Nepal", "India", "final", "title", "sports"])
    tr.seed_pipeline(tmp_path, "cx-1", claims=["Nepal won the title on Sunday, officials said.", "Schools will reopen Friday."], unclaimed=[])
    llm = tr.FakeLLM(review_bot_claims={"claims": [
        {"sentence": "Nepal won the title on Sunday, officials said.", "verdict": "supported", "supporting_source_idx": [0], "note": ""},
        {"sentence": "The team beat India 35-30 in a tense final watched by thousands of fans.", "verdict": "contradicted",
         "supporting_source_idx": [], "note": "the source says 35-33"},
        {"sentence": "Schools will reopen Friday.", "verdict": "supported", "supporting_source_idx": [0], "note": ""}],
        "topic_class": "none", "flags": []}, judge_freshness={})
    env, api = tr.make_env(cfg_, tmp_path, [art], llm, enforce=True)
    r = tr.rv.review_article(env, "cx")
    assert r["decision"] == "hold" and "core" in r["decision_reason"] and not api.ops("PUT") and not api.ops("PATCH")


@pytest.mark.parametrize("html,phrase,expect", [
    ("<p>The shops remain closed until December 15.</p>", "December 15", None),                         # deadline
    ("<p>The ban stays through Friday, December 12.</p>", "Friday, December 12", None),
    ("<p>The gym will open from December 9 to 20.</p>", "December 9", None),                          # range
    ("<p>The deadline is on December 12.</p>", "December 12", None),                                  # date is the object
    ("<p>The report covers films screened until 11:59 PM on Sunday, December 5.</p>", "Sunday, December 5",
     "<p>The report covers films screened in its latest weekly report.</p>"),                          # the exact pipeline filler
    ("<p>Shops stay shut until 11:59 PM on December 5.</p>", "December 5", None),                      # time pattern but no report wording
    ("<p>The report was released on Monday, December 9.</p>", "Monday, December 9", "<p>The report was released.</p>"),
])
def test_a2_date_phrases_are_only_dropped_when_the_result_is_grammatical(html, phrase, expect):
    assert tr.rv.drop_date_phrase(html, phrase) == expect


def test_a3_hedged_or_negated_sentences_are_never_removed_and_the_record_must_agree(tmp_path):
    art = {"title": "T", "content": "<p>Lead sentence here.</p><p>The minister denied that talks had collapsed.</p><p>Other filler text goes here today.</p>"}
    cfg_ = cfgmod.load_config(None, {})
    env, _ = tr.make_env(cfg_, tmp_path, [], tr.FakeLLM(), enforce=False)
    model = {"claims": [{"sentence": "The minister denied that talks had collapsed.", "verdict": "contradicted", "in_body": True,
                         "supporting_source_idx": [], "note": "x"}]}
    tr.seed_pipeline(tmp_path, "s", claims=[], unclaimed=[])
    art["slug"] = "s"
    _c, _r, problem = tr.rv.plan_sentence_removal(env, art, model)
    assert problem and "negation/denial/hedge" in problem
    model2 = {"claims": [{"sentence": "Other filler text goes here today.", "verdict": "contradicted", "in_body": True, "supporting_source_idx": [], "note": "x"}]}
    tr.seed_pipeline(tmp_path, "s", claims=["Other filler text goes here today."], unclaimed=[])
    _c, _r, problem2 = tr.rv.plan_sentence_removal(env, art, model2)
    assert problem2 and "removal not confirmed" in problem2          # the pipeline's own record covers the sentence: no removal on the model's word
