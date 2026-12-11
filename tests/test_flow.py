from seo_fixture import GOOD_SEO
"""Mandatory step flow, publish gates and single-source trust (offline)."""
import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline import config as cfgmod, flow, freshness, media, publisher, run as runmod  # noqa: E402
from pipeline import source_gatherer as sg, trend_scout, verifier  # noqa: E402
from pipeline.common import RunContext  # noqa: E402

SRC = [{"publisher": "Reuters", "title": "A", "url": "https://reuters.com/a", "domain": "reuters.com",
        "date": "2026-12-05T10:00", "text": "Quake killed 12 people in Kathmandu."},
       {"publisher": "BBC", "title": "B", "url": "https://bbc.com/b", "domain": "bbc.com", "date": None,
        "text": "Quake killed 12 people in Kathmandu."}]
TOPIC = {"topic": "T", "focus_keyword": "k", "category": "nepal-news", "search_query": "q", "sources": SRC,
         "independent_groups": 2}


def cfg(**o):
    return cfgmod.load_config(None, o, env={})


class FakeLLM:
    spent = 0.0

    def __init__(self, *a, **k):
        pass

    def call_tool(self, model, system, user, tool, *a, **k):
        if tool == "write_article":
            return {"title": "Quake in Kathmandu", "excerpt": "Kathmandu quake", "html": "<p>Kathmandu quake: Quake killed 12 people in Kathmandu.</p>",
                    "claims": [{"text": "Quake killed 12 people in Kathmandu.", "source_idx": 0}],
                    "seo": dict(GOOD_SEO), "tags": list(GOOD_SEO["keywords"]), "confidence": 0.9}
        return {"claims": [{"index": 0, "verdict": "supported", "supporting_source_idx": [0], "note": "ok"}],
                "scores": {k: 90 for k in verifier.LENSES}, "flags": []}


def article(**v):
    return {"topic": copy.deepcopy(TOPIC),
            "draft": {"title": "Kathmandu quake kills 12", "excerpt": "e", "html": "<p>The Kathmandu quake was strong.</p>", "problems": [],
                      "seo": dict(GOOD_SEO), "tags": list(GOOD_SEO["keywords"])},
            "verification": {"quality_score": 99, "claims_verified": True, "flags": [], **v}}


def publish(tmp_path, art, decisions="NEW"):
    ctx = RunContext("p", cfg(), tmp_path)
    ctx.write("write", {"articles": [art]})
    if decisions:
        ctx.write("freshness", {"decisions": {"T": {"verdict": decisions}}})
    ctx.write("media", {"items": []})
    return publisher.publish_all(ctx, None, env={})


# ---- allowlist: single source of trust --------------------------------------------

def test_allowlist_is_campaign_yaml_only():
    allow = sg.build_allowlist(cfgmod.load_config("test", env={}))
    assert sg.tier_for("https://www.onlinekhabar.com/a", allow, 2) is None
    assert sg.tier_for("https://english.onlinekhabar.com/a", allow, 2) == 2
    assert sg.tier_for("https://ekantipur.com/a", allow, 2) is None
    assert sg.tier_for("https://setopati.com/a", allow, 2) is None
    assert sg.tier_for("https://ratopati.com/a", allow, 2) is None
    assert sg.tier_for("https://thehimalayantimes.com/a", allow, 2) == 2
    assert "trust_tier" not in (ROOT / "config" / "sources.json").read_text(encoding="utf-8")


# ---- flow definition / resume -----------------------------------------------------

def test_stage_list():
    assert flow.STAGES == ["scout", "gather", "freshness", "write", "verify", "media", "publish"]


def test_resume_at_write_without_freshness_exits_1(tmp_path, monkeypatch):
    monkeypatch.setattr(runmod, "ROOT", tmp_path)
    monkeypatch.setattr(publisher, "automation_enabled", lambda env=None: True)
    monkeypatch.setattr(runmod, "in_experiment_window", lambda c: True)
    monkeypatch.setattr(runmod, "LLM", FakeLLM)
    ctx = RunContext("r1", cfg(), tmp_path)
    ctx.write("scout", {"topics": [TOPIC]})
    ctx.write("gather", {"topics": [TOPIC]})
    assert runmod.main(["--run-id", "r1", "--stage", "4", "--dry-run"]) == 1
    assert json.loads((tmp_path / "runs" / "r1" / "summary.json").read_text())["exit_code"] == 1


def test_invalid_stage_file_blocks_resume(tmp_path):
    ctx = RunContext("r2", cfg(), tmp_path)
    ctx.write("scout", {"topics": []})
    ctx.write("gather", {"nope": 1})
    with pytest.raises(flow.FlowError, match="invalid"):
        flow.check_inputs(ctx, 3)


def test_write_stage_refuses_topic_without_verdict(tmp_path):
    ctx = RunContext("r3", cfg(), tmp_path, llm=FakeLLM())
    ctx.write("gather", {"topics": [TOPIC]})
    with pytest.raises(flow.FlowError):
        verifier.write_run(ctx)
    ctx.write("freshness", {"decisions": {}})
    out = verifier.write_run(ctx)
    assert out["articles"] == [] and out["refused"][0]["topic"] == "T"


# ---- publisher gates --------------------------------------------------------------

def test_publisher_accepts_complete_draft(tmp_path):
    assert publish(tmp_path, article())["results"][0]["result"] == "dry_run"


def test_publisher_refuses_missing_freshness(tmp_path):
    out = publish(tmp_path, article(), decisions=None)
    assert out["results"][0]["result"] == "refused" and "freshness" in out["gate_refusals"][0]["reason"]


def test_publisher_refuses_duplicate_verdict(tmp_path):
    assert publish(tmp_path, article(), decisions="DUPLICATE")["gate_refusals"]


def test_publisher_refuses_failed_verifier(tmp_path):
    out = publish(tmp_path, article(claims_verified=False))
    assert "verifier" in out["gate_refusals"][0]["reason"]
    a = article()
    del a["verification"]
    assert "verifier" in publish(tmp_path, a)["gate_refusals"][0]["reason"]


def test_publisher_refuses_one_syndication_group_and_unlisted_domain(tmp_path):
    a = article()
    a["topic"]["independent_groups"] = 0
    assert "syndication" in publish(tmp_path, a)["gate_refusals"][0]["reason"]
    b = article()
    b["topic"]["sources"][1] = dict(SRC[1], url="https://ekantipur.com/x", domain="ekantipur.com")
    assert "allowlist" in publish(tmp_path, b)["gate_refusals"][0]["reason"]


def test_gate_refuses_missing_footer_and_non_pending():
    c = cfg()
    allow = sg.build_allowlist(c)
    a, dec = article(), {"T": {"verdict": "NEW"}}
    good = publisher.build_payload(c, a, {}, "pending")
    assert publisher.gate_check(c, a, dec, good, allow) is None
    assert "footer" in publisher.gate_check(c, a, dec, dict(good, content="<p>x</p>"), allow)
    assert "pending" in publisher.gate_check(c, a, dec, dict(good, status="published"), allow)


# ---- full fake run records all 7 stages --------------------------------------------

def test_full_fake_run_records_all_stages(tmp_path, monkeypatch):
    monkeypatch.setattr(runmod, "ROOT", tmp_path)
    monkeypatch.setattr(publisher, "automation_enabled", lambda env=None: True)
    monkeypatch.setattr(runmod, "in_experiment_window", lambda c: True)
    monkeypatch.setattr(runmod, "LLM", FakeLLM)
    monkeypatch.setattr(freshness, "search_site", lambda *a, **k: [])
    monkeypatch.setattr(trend_scout, "run", lambda ctx, key=None: ctx.write("scout", {"topics": [TOPIC]}))
    monkeypatch.setattr(sg, "run", lambda ctx: ctx.write("gather", {"topics": [TOPIC]}))
    monkeypatch.setattr(media, "run", lambda ctx, api=None, cdn=None, yt=None: ctx.write("media", {"items": []}))
    assert runmod.main(["--run-id", "full", "--dry-run"]) == 0
    s = json.loads((tmp_path / "runs" / "full" / "summary.json").read_text())
    assert [r["stage"] for r in s["flow"]] == flow.STAGES
    assert all(r["status"] == "ran" and r["started"] and r["ended"] for r in s["flow"])
    assert s["gate_refusals"] == []
    pub = json.loads((tmp_path / "runs" / "full" / "publish.json").read_text())
    assert pub["results"][0]["result"] == "dry_run"


# ---- SEO gate ---------------------------------------------------------------------
def _seo_gate(mutate):
    c = cfg()
    allow = sg.build_allowlist(c)
    a, dec = article(), {"T": {"verdict": "NEW"}}
    good = publisher.build_payload(c, a, {}, "pending")
    return publisher.gate_check(c, a, dec, mutate(dict(good)), allow)


def test_payload_has_seo_and_tags():
    p = publisher.build_payload(cfg(), article(), {}, "pending")
    assert p["tags"] == GOOD_SEO["keywords"] and p["seoFocusKeyword"] == "Kathmandu quake"
    assert p["seoTitle"] and p["seoDescription"]
    assert _seo_gate(lambda p: p) is None


@pytest.mark.parametrize("mutate", [
    lambda p: dict(p, seoTitle="x" * 61),
    lambda p: dict(p, seoDescription="d" * 100),
    lambda p: dict(p, content='<p>Nothing relevant.</p>' + p["content"]),
    lambda p: dict(p, tags=["aa", "bb", "cc", "dd"]),
    lambda p: dict(p, tags=["tag%d" % i for i in range(9)]),
    lambda p: dict(p, seoFocusKeyword=""),
    lambda p: dict(p, excerpt=""),
])
def test_seo_gate_refuses(mutate):
    assert str(_seo_gate(mutate)).startswith("seo:")


def test_preview_has_seo_box():
    p = publisher.build_payload(cfg(), article(), {}, "pending")
    h = publisher.preview_html(p, {})
    assert "<b>SEO</b>" in h and f"Title ({len(p['seoTitle'])})" in h and "Kathmandu quake" in h
    assert f"https://pmstusnepal.com/news/{p['slug']}" in h


def test_writer_schema_requires_seo_and_tags():
    from pipeline import writer
    assert "tags" in writer.WRITER_SCHEMA["required"]
    assert "keywords" in writer.WRITER_SCHEMA["properties"]["seo"]["required"]
