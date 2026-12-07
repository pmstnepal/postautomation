import json
from pathlib import Path

from pipeline import config as cfgmod, publisher, verifier
from pipeline.common import RunContext

SRC = [{"url": "https://www.kathmandupost.com/a", "domain": "kathmandupost.com", "publisher": "The Kathmandu Post", "text": "t 10 men 20 women"},
       {"url": "https://www.bbc.com/b", "domain": "bbc.com", "publisher": "BBC", "text": "t"}]


def c(i, v, idx=(0,), note="n"):
    return {"index": i, "verdict": v, "supporting_source_idx": list(idx), "note": note}


def test_schema_verdict_enum_and_fields():
    item = verifier.VERIFY_SCHEMA["properties"]["claims"]["items"]
    assert item["properties"]["verdict"]["enum"] == ["supported", "supported_other_source", "unsupported", "contradicted"]
    assert item["required"][0:2] == ["index", "verdict"] and "note" in item["required"]
    assert "supported" not in item["properties"]


def test_aggregation():
    ok, minor, bad = verifier.aggregate_claims([c(0, "supported"), c(1, "supported_other_source", (1, 2))], 2)
    assert ok and not bad and "claim 1" in minor[0]
    ok, _, bad = verifier.aggregate_claims([c(0, "supported"), c(1, "contradicted")], 2)
    assert not ok and bad[0]["verdict"] == "contradicted"
    assert not verifier.aggregate_claims([c(0, "supported"), c(1, "unsupported")], 2)[0]
    assert not verifier.aggregate_claims([c(0, "supported")], 2)[0]          # missing verdict fails closed
    assert not verifier.aggregate_claims([c(0, "maybe")], 1)[0]
    assert not verifier.aggregate_claims([], 0)[0]


def test_heuristic_exclusions():
    d = {"html": "<p>Nepal won, said The Kathmandu Post and Kathmandu Post. A Left-arm spinner took wickets. "
                 "PMST US-Nepal reports. Opener Maya Gurung scored 55 runs off 40 balls.</p>",
         "claims": [{"text": "Nepal won.", "source_idx": 0}]}
    found = verifier.find_unclaimed(d, "", verifier.outlet_keys(SRC))
    assert not any("Kathmandu" in f or "Left" in f or "PMST" in f for f in found)
    assert "name Maya Gurung" in found and sum(f.startswith("number") for f in found) == 2
    d["claims"].append({"text": "Maya Gurung scored 55 runs", "source_idx": 0})
    found = verifier.find_unclaimed(d, "", verifier.outlet_keys(SRC))
    assert not any("Gurung" in f or "55" in f for f in found)


def _llm(verdicts):
    class L:
        def call_tool(self, *a, **k):
            return {"claims": verdicts, "scores": {k_: 90 for k_ in verifier.LENSES}, "flags": []}
    return L()


def _topic():
    return {"topic": "T", "focus_keyword": "k", "category": "news", "sources": SRC}


def test_numeric_threshold_and_minor_flags():
    cfg = cfgmod.load_config(None, {}, env={})
    draft = {"title": "T", "html": "<p>Fact one. 10 men, 20 women, 30 kids.</p>",
             "claims": [{"text": "Fact one.", "source_idx": 0}], "problems": []}
    v = verifier.verify_article(_llm([c(0, "supported_other_source", (1,))]), cfg, _topic(), draft)
    assert v["claims_verified"] is False and v["unclaimed"]          # 3 numbers > 2
    assert any("citation mismatch" in f for f in v["flags"])
    draft["html"] = "<p>Fact one. 10 men, 20 women.</p>"
    v = verifier.verify_article(_llm([c(0, "supported_other_source", (1,))]), cfg, _topic(), draft)
    assert v["claims_verified"] is True      # numbers that ARE in the source are not "unclaimed" defects (checked directly against it)
    v = verifier.verify_article(_llm([c(0, "contradicted")]), cfg, _topic(), draft)
    assert v["claims_verified"] is False and v["failing_claims"]


def test_refused_preview_in_dry_run(tmp_path):
    cfg = cfgmod.load_config(None, {}, env={})
    ctx = RunContext("d", cfg, tmp_path)
    art = {"topic": {"topic": "T", "category": "news", "sources": SRC},
           "draft": {"title": "Hello World", "excerpt": "e", "html": "<p>x</p>", "problems": [],
                     "seo": {"title": "t", "description": "d", "focus_keyword": "k"}},
           "verification": {"quality_score": 50, "claims_verified": False, "flags": ["bad thing"],
                            "failing_claims": [{"index": 3, "verdict": "unsupported", "note": "nope"}]}}
    ctx.write("write", {"articles": [art]})
    ctx.write("freshness", {"decisions": {"T": {"verdict": "NEW"}}})
    ctx.write("media", {"items": []})
    out = publisher.publish_all(ctx, api=None, env={})
    assert out["results"][0]["result"] == "refused"
    html = next(ctx.run_dir.glob("preview_*.html")).read_text(encoding="utf-8")
    assert "REFUSED" in html and "not publishable" in html and "claim 3" in html and "bad thing" in html


def test_refused_never_posted_live(tmp_path):
    cfg = cfgmod.load_config(None, {"dry_run": False}, env={}) if False else cfgmod.load_config(None, {}, env={})
    cfg["dry_run"] = False
    ctx = RunContext("d", cfg, tmp_path)
    art = {"topic": {"topic": "T", "category": "news", "sources": SRC},
           "draft": {"title": "Hello", "excerpt": "e", "html": "<p>x</p>", "problems": [],
                     "seo": {"title": "t", "description": "d", "focus_keyword": "k"}},
           "verification": {"quality_score": 50, "claims_verified": False, "flags": []}}
    ctx.write("write", {"articles": [art]})
    ctx.write("freshness", {"decisions": {"T": {"verdict": "NEW"}}})
    ctx.write("media", {"items": []})
    out = publisher.publish_all(ctx, api=None, env={})   # api=None would crash if a post was attempted
    assert out["results"][0]["result"] == "refused"
    assert not list(ctx.run_dir.glob("preview_*.html"))
