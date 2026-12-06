import copy

import pytest

from pipeline import publisher, verifier, writer
from pipeline.common import RunContext
from pipeline.llm import BudgetExceeded
from tests.seo_fixture import GOOD_SEO
from tests.test_fixes import GATHER_TOPIC, cfg

HTML = "<p>Kathmandu quake: Quake killed 12 people in Kathmandu.</p>"


def draft(title, excerpt):
    return {"title": title, "excerpt": excerpt, "html": HTML,
            "claims": [{"text": "Quake killed 12 people in Kathmandu.", "source_idx": 0}],
            "seo": copy.deepcopy(GOOD_SEO), "tags": list(GOOD_SEO["keywords"]), "confidence": 0.9}


BAD = ("Strong tremor hits capital", "Officials respond.")
GOOD = ("Kathmandu quake kills 12", "A Kathmandu quake killed 12 people.")


class L:
    def __init__(self, writes, fail_after=None):
        self.writes, self.n, self.users, self.verified = list(writes), 0, [], []
        self.fail_after = fail_after

    def call_tool(self, model, system, user, tool, *a, **k):
        if tool == "write_article":
            if self.fail_after is not None and self.n >= self.fail_after:
                raise BudgetExceeded("over")
            d = draft(*self.writes[min(self.n, len(self.writes) - 1)])
            self.n += 1
            self.users.append(user)
            return d
        self.verified.append(user)
        return {"claims": [{"index": 0, "verdict": "supported", "supporting_source_idx": [0], "note": "ok"}],
                "scores": {k: 90 for k in verifier.LENSES}, "flags": []}


def test_passing_draft_no_retry():
    llm = L([GOOD])
    d = writer.write_article(llm, cfg(), GATHER_TOPIC)
    assert llm.n == 1 and d["seo_retry"] == "none"


def test_failing_then_fixed_one_extra_call():
    llm = L([BAD, GOOD])
    d = writer.write_article(llm, cfg(), GATHER_TOPIC)
    assert llm.n == 2 and d["seo_retry"] == "fixed" and d["title"] == GOOD[0]
    assert "focus keyword not in headline or excerpt" in llm.users[1] and "SEO SELF-CHECK" not in llm.users[0]
    assert d["seo_reasons"]


def test_failing_twice_marked_failed_and_gate_refuses():
    llm = L([BAD, BAD])
    d = writer.write_article(llm, cfg(), GATHER_TOPIC)
    assert llm.n == 2 and d["seo_retry"] == "failed"  # exactly one retry
    art = {"topic": GATHER_TOPIC, "draft": d}
    payload = publisher.build_payload(cfg(), art, {}, "pending")
    assert "focus keyword" in publisher.seo_check(payload, raw_tags=d["tags"])


def test_retry_respects_budget():
    llm = L([BAD], fail_after=1)
    d = writer.write_article(llm, cfg(), GATHER_TOPIC)
    assert llm.n == 1 and d["seo_retry"] == "failed" and "budget" in d["seo_reasons"][-1]


def test_verify_runs_on_retried_draft(tmp_path):
    llm = L([BAD, GOOD])
    ctx = RunContext("sr", cfg(), tmp_path, llm=llm)
    ctx.write("gather", {"topics": [dict(GATHER_TOPIC)]})
    ctx.write("freshness", {"decisions": {"T": {"verdict": "NEW"}}})
    verifier.write_run(ctx)
    assert llm.verified == []
    verifier.verify_run(ctx)
    assert len(llm.verified) == 1
    assert ctx.read("write")["articles"][0]["draft"]["seo_retry"] == "fixed"
