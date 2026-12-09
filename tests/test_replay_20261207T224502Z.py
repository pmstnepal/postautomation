"""Replay of the owner's dry run 20261207T224502Z (real saved draft + source text; no network, no LLM): the deterministic facts
checks must no longer produce the two false name mismatches that failed verification."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, core_facts as cf, shortfall, verifier  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "replay_20261207T224502Z"
ART = json.loads((FIX / "article.json").read_text(encoding="utf-8"))
C = cfgmod.load_config(None, {}, env={})


def test_saved_draft_has_no_false_name_mismatch():
    corpus = cf.corpus_for_topic(ART["topic"], C)
    findings = cf.check_fields(cf.draft_fields(ART["draft"]), corpus, include_dates=True)
    assert [f for f in findings if f["severity"] != "translated"] == [], findings
    assert cf.refusal_reason(findings) is None and not cf.unresolved(findings)


def test_role_and_organisation_prefix_is_trimmed():
    assert "Tripti Giri" in cf.extract_names("QFX General Manager Tripti Giri said the showtimes were reduced.")
    assert "Tripti Giri" in cf.extract_names("Tripti Giri, General Manager of QFX Cinemas, said so.")
    assert not any("QFX General" in n for n in cf.extract_names("QFX General Manager Tripti Giri said"))


def test_quote_styles_do_not_matter_for_titles():
    assert cf.extract_names("'Shree Bukuro' and ‘Shree Bukuro’ and \"Shree Bukuro\" opened") == ["Shree Bukuro"]
    c = cf.Corpus(["The film ‘Shree Bukuro’ was withdrawn."])
    assert cf.check_fields({"content": "<p>The film 'Shree Bukuro' was withdrawn.</p>"}, c, include_dates=False) == []
    assert cf.extract_names("Tripti Giri's statement") == ["Tripti Giri"]


def test_unclaimed_heuristic_ignores_trailing_apostrophe_and_roles():
    d = {"html": "<p>'Bigul', 'Shree Bukuro' and 'Shivansh' stopped screenings. QFX General Manager Tripti Giri spoke.</p>",
         "claims": [{"text": "Bigul Shree Bukuro Shivansh stopped screenings. Tripti Giri spoke", "source_idx": 0}]}
    assert not [u for u in verifier.find_unclaimed(d) if u.startswith("name")]


def test_deterministic_verifier_path_passes_for_the_saved_draft():
    """With an LLM that supports every claim and flags nothing, the saved draft verifies (the deterministic part holds)."""
    class L:
        def call_tool(self, *a, **k):
            n = len(ART["draft"]["claims"])
            return {"claims": [{"index": i, "verdict": "supported", "supporting_source_idx": [0], "note": ""} for i in range(n)],
                    "scores": {k_: 85 for k_ in verifier.LENSES}, "flags": [], "new_fact_checks": [], "repeated_fraction": None}
    import copy
    draft = copy.deepcopy(ART["draft"])
    v = verifier.verify_article(L(), C, ART["topic"], draft)
    assert not v["unclaimed"] and not [f for f in v["fact_findings"] if f["severity"] == "refuse"]
    assert v["claims_verified"] is True


# ---- audience fit is advisory; the blocking reason comes first -------------------------------------------------------------------------

LLM_FLAGS = ["Little relevance to Nepali diaspora in the US; no immigration or US angle",
             "Film-industry dispute is niche for the 25-45 diaspora audience"]


def test_audience_flags_never_block_verification():
    class L:
        def call_tool(self, *a, **k):
            n = len(ART["draft"]["claims"])
            return {"claims": [{"index": i, "verdict": "supported", "supporting_source_idx": [0], "note": ""} for i in range(n)],
                    "scores": {k_: 60 for k_ in verifier.LENSES}, "flags": LLM_FLAGS, "new_fact_checks": [], "repeated_fraction": None}
    import copy
    v = verifier.verify_article(L(), C, ART["topic"], copy.deepcopy(ART["draft"]))
    assert v["claims_verified"] is True and v["advisory_notes"] == LLM_FLAGS


def test_shortfall_lists_the_blocking_reason_before_audience_notes():
    v = {"claims_verified": False, "flags": LLM_FLAGS + ["facts: name 'X Y' in content is not in the sources"]}
    sf = shortfall.split_flags(v["flags"])
    assert sf["blocking"] == ["facts: name 'X Y' in content is not in the sources"] and sf["notes"] == LLM_FLAGS
    out = shortfall.build({"counts": {"entertainment": 1}}, {"topics": [{"topic": "T", "category": "entertainment"}]}, {"topics": [{"topic": "T", "category": "entertainment"}]},
                          {}, {"articles": [{"topic": {"topic": "T"}, "verification": v}]}, {"results": []})
    r = out["entertainment"]["reasons"][0]
    assert r["reason"].startswith("the fact check did not pass: facts: name 'X Y'") and "Little relevance" not in r["reason"]
    assert "Little relevance" in r["detail"]


# ---- contested statements stated as fact: one repair pass ---------------------------------------------------------------------------------

CONTESTED = ["Some contested statements (e.g., 'Most accusations target QFX') are stated as fact rather than attributed"]


class RepairLLM:
    def __init__(self, edits, flags_after):
        self.edits, self.flags_after, self.verifies, self.repairs = edits, flags_after, 0, 0

    def call_tool(self, model, system, user, tool, *a, **k):
        if tool == "repair_attribution":
            self.repairs += 1
            return {"edits": self.edits}
        self.verifies += 1
        n = len(ART["draft"]["claims"])
        return {"claims": [{"index": i, "verdict": "supported", "supporting_source_idx": [0], "note": ""} for i in range(n)],
                "scores": {k_: 85 for k_ in verifier.LENSES}, "flags": CONTESTED if self.verifies == 1 else self.flags_after,
                "new_fact_checks": [], "repeated_fraction": None}


SENT = "Most accusations target QFX Cinemas, Nepal's largest multiplex chain."


def _draft():
    import copy
    d = copy.deepcopy(ART["draft"])
    assert SENT in d["html"]
    return d


def test_contested_sentence_is_attributed_by_one_repair_pass():
    llm = RepairLLM([{"sentence": SENT, "action": "attribute", "replacement": "According to reports, most accusations target QFX Cinemas, Nepal's largest multiplex chain."}], [])
    d = _draft()
    v = verifier.verify_article(llm, C, ART["topic"], d)
    assert llm.repairs == 1 and llm.verifies == 2 and "According to reports, most accusations" in d["html"]
    assert v["claims_verified"] is True and v["attribution_repairs"][0]["action"] == "attribute"


def test_contested_sentence_can_be_removed_and_new_facts_are_rejected():
    d = _draft()
    v = verifier.verify_article(RepairLLM([{"sentence": SENT, "action": "remove", "replacement": ""}], []), C, ART["topic"], d)
    assert SENT not in d["html"] and v["claims_verified"] is True
    d2 = _draft()
    bad = RepairLLM([{"sentence": SENT, "action": "attribute", "replacement": "Reportedly, QFX Cinemas lost 40 million rupees this year."}], CONTESTED)
    v2 = verifier.verify_article(bad, C, ART["topic"], d2)
    assert SENT in d2["html"] and v2["attribution_repairs"] == []           # invented facts are never applied
    assert v2["claims_verified"] is False and any("still unattributed after the repair pass" in f for f in v2["flags"])


def test_still_contested_after_the_pass_is_refused():
    llm = RepairLLM([{"sentence": SENT, "action": "attribute", "replacement": "According to reports, " + SENT[0].lower() + SENT[1:]}], CONTESTED)
    v = verifier.verify_article(llm, C, ART["topic"], _draft())
    assert v["claims_verified"] is False and any("still unattributed" in f for f in v["flags"])
