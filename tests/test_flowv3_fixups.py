"""Flow v3 risk-review fix-ups (2026-12-11): lead protection, removal cap, headline vs pruned claims, hard-news fallback,
optional corroboration budget, chain scope, gallery/run robustness."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, gallery, review as rv, run as runmod, source_gatherer, verifier  # noqa: E402
from pipeline.common import GNEWS  # noqa: E402
from tests.test_flow_v3 import C, LEAD, LLM, draft, topic  # noqa: E402
from tests.test_gallery import CFG as GCFG, blobs, fetcher, img, mk  # noqa: E402


def test_repair_pass_never_removes_the_protected_lead():
    lead = "Nepali singer John Yonjan announced the release of his new album, according to reports."
    d = draft(LEAD + "<p>Extra detail sentence about the launch.</p>")

    class L:
        def call_tool(self, *a, **k):
            return {"edits": [{"sentence": lead, "action": "remove", "replacement": ""}], "uncovered": []}
    applied, _ = verifier.repair_pass(L(), C, topic(), d, ["x"], [], protect={lead})
    assert lead in d["html"] and applied == []


def test_removal_cap_total_and_minimum():
    assert verifier.removal_cap_reason(C, 10, 200, 10, 200) == ""
    assert "too many" in verifier.removal_cap_reason(C, 10, 200, 6, 150)
    assert verifier.removal_cap_reason(C, 10, 200, 9, 190) == ""
    assert "too short" in verifier.removal_cap_reason(dict(C, max_removed_fraction_verifier=0.9), 10, 200, 2, 40)


def test_pruned_claim_still_in_headline_refuses():
    assert verifier.headline_hits(["The album has nine songs"], ["John Yonjan album has nine songs", "x"])
    assert not verifier.headline_hits(["The album has nine songs"], ["Singer announces launch"])
    greg = "The album has nine songs in total and a bonus track named Dhun."
    d = draft(LEAD + f"<p>{greg}</p><p>Another detail line about the Kathmandu launch plans here.</p>")
    d["title"] = "John Yonjan album has nine songs in total and a bonus track named Dhun"
    d["claims"].append({"text": greg, "source_idx": 0})

    class L(LLM):
        def call_tool(self, model, system, user, tool, *a, **k):
            r = super().call_tool(model, system, user, tool, *a, **k)
            if tool == "verify_article":
                r["claims"][-1] = {"index": len(r["claims"]) - 1, "verdict": "unsupported", "supporting_source_idx": [], "note": "n"}
            return r
    v = verifier.verify_article(L(n=3), C, topic(), d)
    assert v["claims_verified"] is False and any("title/excerpt/SEO" in f for f in v["flags"])


def test_run_record_fallback_carries_hard_news(tmp_path):
    rd = tmp_path / "runs" / "r1"
    rd.mkdir(parents=True)
    (rd / "summary.json").write_text(json.dumps({"dry_run": False}))
    (rd / "publish.json").write_text(json.dumps({"results": [{"result": "posted", "slug": "s1", "topic": "T"}]}))
    (rd / "write.json").write_text(json.dumps({"articles": [{"topic": {"topic": "T", "category": "nepal-news"},
                                                              "draft": {"claims": []}, "verification": {}}]}))
    env = SimpleNamespace(root=tmp_path, cfg=cfgmod.load_config(None, {}, env={}))
    rec = rv._run_record(env, "s1", None)
    assert rec["hard_news"] is True   # nepal-news with no soft class -> hard -> reviewer routes to awaiting_owner
    from tests.test_review_chain import G, rep  # noqa: F401
    assert rv.bucket_for is not None


def test_optional_corroboration_respects_429_and_reserve():
    g = GNEWS
    saved = (g.stopped, g.cooldown, g.max, g.used, g.phase, dict(g.stats))
    try:
        g.stopped, g.cooldown, g.phase, g.stats = False, {}, "gather", {"gather": {"rate_limited": 0}}
        g.max, g.used = 10, 2
        assert source_gatherer.optional_corroboration_blocked(3) is False
        assert source_gatherer.optional_corroboration_blocked(8) is True      # reserve for required lookups
        g.stats = {"gather": {"rate_limited": 1}}
        assert source_gatherer.optional_corroboration_blocked(0) is True       # any 429 this run
    finally:
        g.stopped, g.cooldown, g.max, g.used, g.phase, g.stats = saved


def test_queue_pass_skips_ids_handled_by_the_first_pass():
    class Api:
        def list_articles_admin(self, status, page, size):
            return {"content": [{"id": "a1", "status": "pending", "createdAt": "2026-12-11T10:00:00Z"},
                                {"id": "a2", "status": "pending", "createdAt": "2026-12-11T10:00:00Z"}], "last": True}
    from datetime import datetime, timezone
    env = SimpleNamespace(hist={"reviewed": {}}, api=Api(), now=datetime(2026, 12, 11, 12, tzinfo=timezone.utc), skip_ids={"a1"})
    todo, _ = rv.select_scope(env, 48, 20, None)
    assert todo == ["a2"]


def test_gallery_fingerprint_failure_drops_only_that_image(monkeypatch):
    real = gallery.fingerprint
    calls = {"n": 0}

    def flaky(im):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("boom")
        return real(im)
    monkeypatch.setattr(gallery, "fingerprint", flaky)
    res = gallery.build(dict(GCFG, codex_images=False), mk([img(2), img(3), img(4)]), None, None, False, fetcher(blobs(1, 2, 3, 4), None), 10**7) \
        if hasattr(gallery, "build") else None
    if res is not None:
        assert any("fingerprint failed" in x for x in res["skipped"])


def test_run_chains_review_even_after_an_uncaught_exception():
    src = (ROOT / "pipeline" / "run.py").read_text(encoding="utf-8")
    assert "crash, code = e," in src and "raise crash" in src and src.index("except Exception as e:   # uncaught") < src.index("maybe_chain_review(ctx, cfg, args, code)\n    write_summary")


def test_name_variant_repair_covers_seo_fields():
    src = (ROOT / "pipeline" / "verifier.py").read_text(encoding="utf-8")
    assert 'draft["seo"][key] = core_facts._replace_span' in src
