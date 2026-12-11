"""Replay of BOTH owner dry runs (20261207T224502Z, 20261207T225910Z): real saved drafts + source text, mocked verdicts, no network."""
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, core_facts as cf, verifier  # noqa: E402
from pipeline.common import RunContext  # noqa: E402

FIX = Path(__file__).parent / "fixtures"
RUNS = {r: json.loads((FIX / f"replay_{r}" / "article.json").read_text(encoding="utf-8")) for r in ("20261207T224502Z", "20261207T225910Z")}
C = cfgmod.load_config(None, {}, env={})


def clone(run):
    a = RUNS[run]
    return a["topic"], copy.deepcopy(a["draft"])


class LLM:
    """Mocked Haiku: every claim supported; `flags` first time; the repair tool answers from `uncovered_verdict`."""

    def __init__(self, n_claims, flags=(), uncovered_verdict="supported", edits=()):
        self.n, self.flags, self.uv, self.edits = n_claims, list(flags), uncovered_verdict, list(edits)
        self.verifies = self.repairs = 0
        self.repair_user = ""

    def call_tool(self, model, system, user, tool, *a, **k):
        if tool == "repair_attribution":
            self.repairs += 1
            self.repair_user = user
            lines = [l[2:].strip() for l in user.split('kind="uncovered">')[-1].splitlines() if l.startswith("- ")]
            return {"edits": self.edits, "uncovered": [{"sentence": s, "verdict": self.uv} for s in lines]}
        self.verifies += 1
        return {"claims": [{"index": i, "verdict": "supported", "supporting_source_idx": [0], "note": ""} for i in range(self.n)],
                "scores": {k_: 80 for k_ in verifier.LENSES}, "flags": self.flags if self.verifies == 1 else [], "new_fact_checks": [],
                "repeated_fraction": None}


@pytest.mark.parametrize("run", list(RUNS))
def test_no_false_name_or_headline_findings(run):
    topic, draft = clone(run)
    corpus = cf.corpus_for_topic(topic, C)
    findings = cf.check_fields(cf.draft_fields(draft), corpus, include_dates=True)
    assert [f for f in findings if f["severity"] != "translated"] == [], findings
    assert not [f for f in findings if f["where"] in ("title", "seoTitle") and f["kind"] == "name"]


def test_title_case_headline_is_never_name_checked_but_numbers_still_are():
    c = cf.Corpus(["Films pulled from theaters amidst show disputes."])
    assert cf.check_fields({"title": "Films Pulled From Theaters Amid Show Disputes"}, c, include_dates=False) == []
    bad = cf.check_fields({"title": "Films Pulled After 45 Shows"}, c, include_dates=False)
    assert [f["kind"] for f in bad] == ["number"]
    body_name = cf.check_fields({"content": "<p>Hari Prasad Sharma resigned.</p>"}, c, include_dates=False)
    assert body_name and body_name[0]["kind"] == "name"                           # names are still checked in the body


# ---- the second run's three "unclaimed" flags: supported by the source -> pass, no edit ----------------------------------------------------

UNCLAIMED = ["unclaimed: lead's producers-vs-theater-operators framing has no matching claim",
             "unclaimed: blockquote quote 'There were only five to ten people in the shows' has no matching claim",
             "unclaimed: 'three films ... with a re-release announced' detail is not covered by claim 4"]


def test_second_run_draft_passes_with_unclaimed_but_supported_sentences():
    topic, draft = clone("20261207T225910Z")
    llm = LLM(len(draft["claims"]), UNCLAIMED + ["audience_fit: little tie to Nepali diaspora in the US"])
    v = verifier.verify_article(llm, C, topic, draft)
    assert v["claims_verified"] is True and llm.repairs == 1 and llm.verifies == 1          # repair pass ran; no edit -> no re-verify
    assert v["sentence_verdicts"] and all(s["verdict"] == "supported" for s in v["sentence_verdicts"])
    assert v["advisory_notes"] and not [f for f in v["fact_findings"] if f["severity"] == "refuse"]


def test_first_run_draft_passes_the_mocked_path_too():
    topic, draft = clone("20261207T224502Z")
    v = verifier.verify_article(LLM(len(draft["claims"]), ["audience_fit: niche"]), C, topic, draft)
    assert v["claims_verified"] is True


# ---- fabricated content still fails ----------------------------------------------------------------------------------------------------------------------

def test_fabricated_number_sentence_is_removed_not_fatal_when_unsupported():
    """Flow v3: an unclaimed name/number sentence goes through the sentence check; unsupported -> removed (body, not lead), post survives."""
    topic, draft = clone("20261207T225910Z")
    draft["html"] += "<p>QFX Cinemas lost 40 million rupees and fired its manager last week.</p>"
    v = verifier.verify_article(LLM(len(draft["claims"]), uncovered_verdict="unsupported"), C, topic, draft)
    assert "40 million" not in draft["html"] and v["claims_verified"] is True


def test_fabricated_number_sentence_contradicted_still_fails():
    topic, draft = clone("20261207T225910Z")
    draft["html"] += "<p>QFX Cinemas lost 40 million rupees and fired its manager last week.</p>"
    v = verifier.verify_article(LLM(len(draft["claims"]), uncovered_verdict="contradicted"), C, topic, draft)
    assert v["claims_verified"] is False


def test_fabricated_plain_sentence_is_removed_when_the_model_says_unsupported():
    topic, draft = clone("20261207T225910Z")
    fab = "QFX Cinemas bosses secretly plotted to silence the producers."
    draft["html"] += f"<p>{fab}</p>"
    llm = LLM(len(draft["claims"]), ["unclaimed: the QFX plot sentence has no matching claim"], uncovered_verdict="unsupported")
    v = verifier.verify_article(llm, C, topic, draft)
    assert fab not in draft["html"] and llm.verifies == 2 and v["claims_verified"] is True        # removed, then re-verified once
    assert any(r["action"] == "remove" and fab in r["before"] for r in v["attribution_repairs"])


def test_fabricated_contradicted_sentence_fails():
    topic, draft = clone("20261207T225910Z")
    fab = "QFX Cinemas bosses secretly plotted to silence the producers."
    draft["html"] += f"<p>{fab}</p>"
    v = verifier.verify_article(LLM(len(draft["claims"]), ["unclaimed: x"], uncovered_verdict="contradicted"), C, topic, draft)
    assert v["claims_verified"] is False and any("claim contradicted" in f for f in v["flags"])


def test_altered_quote_fails_verbatim_check():
    topic, draft = clone("20261207T225910Z")
    assert "only five to ten people" in draft["html"]
    draft["html"] = draft["html"].replace("only five to ten people", "only fifteen people")
    v = verifier.verify_article(LLM(len(draft["claims"])), C, topic, draft)
    assert v["claims_verified"] is False and any(f["kind"] in ("quote", "number") for f in v["fact_findings"])


# ---- replacement write ------------------------------------------------------------------------------------------------------------------------------------

def _ctx(tmp_path, topics, decisions):
    ctx = RunContext("r", cfgmod.load_config(None, {"category_counts": {"entertainment": 1}, "categories": ["entertainment"]}, env={}),
                     tmp_path, llm=SimpleNamespace(spent=0.0))
    ctx.write("gather", {"topics": topics})
    ctx.write("freshness", {"decisions": decisions})
    return ctx


def _topic(name):
    return {"topic": name, "category": "entertainment", "sources": [{"url": f"https://a.com/{name}", "domain": "a.com", "text": "x"}]}


def test_failed_category_gets_exactly_one_replacement_write_with_cost_logged(tmp_path, monkeypatch):
    from pipeline import writer
    topics = [_topic("A"), _topic("B"), _topic("C")]
    ctx = _ctx(tmp_path, topics, {t["topic"]: {"verdict": "NEW"} for t in topics})
    ctx.write("write", {"articles": [{"topic": topics[0], "draft": {"title": "A", "claims": [], "problems": []}}], "failures": [], "refused": []})
    wrote = []

    def fake_write(llm, cfg, topic):
        wrote.append(topic["topic"])
        llm.spent += 0.0301
        return {"title": topic["topic"], "claims": [], "problems": []}
    monkeypatch.setattr(writer, "write_article", fake_write)
    monkeypatch.setattr(verifier, "verify_article", lambda llm, cfg, t, d: {"claims_verified": False, "quality_score": 50, "flags": ["x"]})
    out = verifier.verify_run(ctx)
    wr = ctx.read("write")
    assert wrote == ["B"]                                                        # one extra write, never C
    assert wr["replacements"][0]["topic"] == "B" and wr["replacements"][0]["cost_usd"] == 0.0301 and wr["replacements"][0]["verified"] is False
    assert [r["topic"] for r in out["results"]] == ["A", "B"]


def test_replacement_that_verifies_is_kept_and_a_good_first_draft_is_never_replaced(tmp_path, monkeypatch):
    from pipeline import writer
    topics = [_topic("A"), _topic("B")]
    ctx = _ctx(tmp_path, topics, {t["topic"]: {"verdict": "NEW"} for t in topics})
    ctx.write("write", {"articles": [{"topic": topics[0], "draft": {"title": "A", "claims": [], "problems": []}}], "failures": [], "refused": []})
    monkeypatch.setattr(writer, "write_article", lambda llm, cfg, t: {"title": t["topic"], "claims": [], "problems": []})
    monkeypatch.setattr(verifier, "verify_article", lambda llm, cfg, t, d: {"claims_verified": t["topic"] == "B", "quality_score": 80, "flags": []})
    verifier.verify_run(ctx)
    wr = ctx.read("write")
    assert [a["topic"]["topic"] for a in wr["articles"]] == ["A", "B"] and wr["replacements"][0]["verified"] is True
    ctx2 = _ctx(tmp_path / "x", topics, {t["topic"]: {"verdict": "NEW"} for t in topics})
    ctx2.write("write", {"articles": [{"topic": topics[0], "draft": {"title": "A", "claims": [], "problems": []}}], "failures": [], "refused": []})
    monkeypatch.setattr(verifier, "verify_article", lambda llm, cfg, t, d: {"claims_verified": True, "quality_score": 80, "flags": []})
    verifier.verify_run(ctx2)
    assert ctx2.read("write").get("replacements") == []


def test_no_replacement_candidate_or_duplicate_verdict_is_recorded(tmp_path, monkeypatch):
    topics = [_topic("A"), _topic("B")]
    ctx = _ctx(tmp_path, topics, {"A": {"verdict": "NEW"}, "B": {"verdict": "DUPLICATE"}})
    ctx.write("write", {"articles": [{"topic": topics[0], "draft": {"title": "A", "claims": [], "problems": []}}], "failures": [], "refused": []})
    monkeypatch.setattr(verifier, "verify_article", lambda llm, cfg, t, d: {"claims_verified": False, "quality_score": 50, "flags": []})
    verifier.verify_run(ctx)
    rec = ctx.read("write")["replacements"][0]
    assert rec["topic"] is None and "no further" in rec["result"]


def test_shortfall_records_the_replacement():
    from pipeline import shortfall
    wr = {"articles": [], "replacements": [{"category": "entertainment", "replaced": ["A"], "topic": "B", "result": "also failed verification", "cost_usd": 0.03}]}
    sf = shortfall.build({"counts": {"entertainment": 1}}, {"topics": [{"topic": "A", "category": "entertainment"}]},
                         {"topics": [{"topic": "A", "category": "entertainment"}]}, {}, wr, {"results": []})
    assert any("replacement draft" in r["reason"] and "$0.0300" in r["reason"] for r in sf["entertainment"]["reasons"])
