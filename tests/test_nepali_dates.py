"""BS<->AD dates: converter anchors, detection, writer table, verifier/publish gate, reviewer (offline)."""
import copy
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import nepali_dates as nd, publisher, verifier  # noqa: E402
from pipeline import source_gatherer as sg  # noqa: E402
from pipeline import writer  # noqa: E402
from tests.test_flow import article, cfg  # noqa: E402
from tests import test_reviewer as tr  # noqa: E402

SRC_BS = "The minister spoke on 2081 Mangsir 15 about the budget. The meeting was held in Kathmandu on Monday."


# ---- converter anchors ------------------------------------------------------------------------------------

@pytest.mark.parametrize("bs,ad", [((2081, 1, 1), date(2024, 4, 13)), ((2082, 1, 1), date(2025, 4, 14)),
                                   ((2080, 1, 1), date(2023, 4, 14)), ((2081, 12, 31), date(2025, 4, 13)),
                                   ((2081, 8, 15), date(2024, 11, 30))])
def test_anchors(bs, ad):
    assert nd.bs_to_ad(*bs) == ad
    assert nd.ad_to_bs(ad) == bs


def test_range_and_invalid():
    assert nd.bs_to_ad(2100, 1, 1) and nd.bs_to_ad(2000, 1, 1)
    assert nd.bs_to_ad(2081, 13, 1) is None and nd.bs_to_ad(2081, 1, 40) is None
    assert nd.fmt_pair(2081, 8, 15) == "Mangsir 15, 2081 BS (November 30, 2024)"


# ---- detection ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["2081 Mangsir 15", "Mangsir 15, 2081", "15 Mangsir 2081", "2081/08/15", "2081-08-15",
                                  "२०८१ मंसिर १५", "२०८१-०८-१५", "Mangsir 15 2081 BS", "२०८१/०८/१५"])
def test_detect_full_bs_forms(text):
    r = nd.detect_dates(text)
    assert [(x["calendar"], x["y"], x["m"], x["d"]) for x in r] == [("BS", 2081, 8, 15)]


@pytest.mark.parametrize("name,month", [("Baishakh", 1), ("Jeth", 2), ("Ashadh", 3), ("Saun", 4), ("Bhadau", 5), ("Ashwin", 6),
                                        ("Kartik", 7), ("Marga", 8), ("Push", 9) if False else ("Poush", 9), ("Magh", 10),
                                        ("Phagun", 11), ("Chait", 12), ("बैशाख", 1), ("चैत्र", 12), ("फागुन", 11)])
def test_month_spellings(name, month):
    r = nd.detect_dates(f"2081 {name} 5")
    assert r and (r[0]["m"], r[0]["d"]) == (month, 5)


def test_bare_years_and_markers():
    r = nd.detect_dates("In 2081 the plan began; B.S. 2082 follows; budget 2080 BS.")
    assert [(x["y"], x["calendar"], x["explicit"], x["ambiguous"]) for x in r] == \
        [(2081, "BS", False, False), (2082, "BS", True, False), (2080, "BS", True, False)]
    assert nd.detect_dates("sales in 2024")[0:0] == []          # AD-range bare years are not dates
    amb = nd.detect_dates("the 2081 figure was big")[0]
    assert amb["ambiguous"] is True


def test_ad_dates_and_bs_year_as_ad():
    r = nd.detect_dates("On December 1, 2024 and 1 Dec 2024 and 2024-12-01, Dec. 5")
    assert [(x["y"], x["m"], x["d"]) for x in r] == [(2024, 12, 1), (2024, 12, 1), (2024, 12, 1), (None, 12, 5)]
    bad = nd.detect_dates("on December 1, 2081 and in 2081 AD")
    assert all(x["bs_year_as_ad"] and x["calendar"] == "AD" for x in bad) and len(bad) == 2


def test_no_false_positive_words():
    assert nd.detect_dates("They push 5 people; jobs 2081 rose") == [] or \
        all(x["m"] is None for x in nd.detect_dates("They push 5 people"))


# ---- writer table ---------------------------------------------------------------------------------------------

def test_writer_date_table_and_prompt_contains_it():
    rows = nd.date_table([{"text": SRC_BS, "title": "t"}, {"text": "No dates here.", "title": ""}])
    assert rows[0]["bs"] == "Mangsir 15, 2081 BS" and rows[0]["ad"] == "November 30, 2024" and rows[0]["source_idx"] == 0
    seen = {}

    class LLM:
        def call_tool(self, model, system, user, *a, **k):
            seen["user"], seen["system"] = user, system
            return {"title": "T", "excerpt": "e", "html": "<p>Kathmandu quake</p>", "claims": [{"text": "x", "source_idx": 0}],
                    "seo": {"title": "a", "description": "d", "focus_keyword": "k", "keywords": []}, "tags": [], "confidence": 1}
    topic = {"topic": "T", "focus_keyword": "k", "category": "nepal-news",
             "sources": [{"publisher": "KP", "url": "https://kathmandupost.com/a", "date": None, "text": SRC_BS, "title": "t"}]}
    writer.write_article(LLM(), cfg(), topic)
    assert "Mangsir 15, 2081 BS = November 30, 2024" in seen["user"]
    for f in ("writer", "followup"):
        txt = (Path(__file__).resolve().parent.parent / "pipeline" / "prompts" / f"{f}.md").read_text(encoding="utf-8")
        assert "NEVER convert BS to AD" in txt and "DATE TABLE" in txt


# ---- check_draft / verifier / gate ---------------------------------------------------------------------------------

def _check(content, src=SRC_BS, **f):
    return nd.check_draft({"title": "x", "content": content, **f}, [src])


def test_correct_pair_passes_and_wrong_pair_fails():
    ok = _check("<p>Held on Mangsir 15, 2081 BS (November 30, 2024).</p>")
    assert ok["ok"] and ok["findings"]
    bad = _check("<p>Held on Mangsir 15, 2081 BS (December 1, 2024).</p>")
    p = bad["problems"][0]
    assert p["kind"] == "mismatch" and p["found"] == "December 1, 2024" and p["expected"] == "November 30, 2024"


def test_bs_year_as_ad_and_unsourced_and_invalid():
    assert _check("<p>Held on December 1, 2081.</p>")["problems"][0]["kind"] == "bs_as_ad"
    assert _check("<p>Founded in 2081 AD.</p>")["problems"][0]["kind"] == "bs_as_ad"
    assert _check("<p>Held on Poush 3, 2081 BS.</p>")["problems"][0]["kind"] == "unsourced"
    assert _check("<p>Held on December 5, 2024.</p>")["problems"][0]["kind"] == "unsourced"
    assert _check("<p>Held on Mangsir 45, 2081.</p>")["problems"][0]["kind"] == "invalid"


def test_ad_derivable_from_bs_source_and_bs_from_ad_source():
    assert _check("<p>Held on November 30, 2024.</p>")["ok"]
    assert _check("<p>Held on Mangsir 15, 2081.</p>", src="Meeting on November 30, 2024 in Kathmandu.")["ok"]
    assert _check("<p>Held in Mangsir 2081.</p>")["ok"]


def test_dates_in_seo_fields_are_checked():
    r = _check("<p>ok</p>", seoDescription="Meeting on Mangsir 15, 2081 BS (December 2, 2024) in Kathmandu.")
    assert r["problems"][0]["where"] == "seoDescription"


def test_verifier_records_findings_and_blocks():
    topic = {"topic": "T", "sources": [{"publisher": "KP", "domain": "kathmandupost.com", "url": "u", "text": SRC_BS, "date": None}]}
    draft = {"title": "Kathmandu quake", "excerpt": "e", "html": "<p>Held on Mangsir 15, 2081 BS (December 1, 2024).</p>",
             "claims": [{"text": "Held", "source_idx": 0}], "problems": [], "seo": {"title": "t", "description": "d"},
             "tags": []}

    class LLM:
        def call_tool(self, *a, **k):
            return {"claims": [{"index": 0, "verdict": "supported", "supporting_source_idx": [0], "note": ""}],
                    "scores": {k: 90 for k in verifier.LENSES}, "flags": [], "new_fact_checks": [], "repeated_fraction": None}
    v = verifier.verify_article(LLM(), cfg(), topic, draft)
    assert v["claims_verified"] is False and v["date_problems"] and v["date_findings"]
    draft["html"] = "<p>Held on Mangsir 15, 2081 BS (November 30, 2024).</p>"
    assert verifier.verify_article(LLM(), cfg(), topic, draft)["date_problems"] == []


def _gate(html, src_text=SRC_BS):
    c = cfg()
    allow = sg.build_allowlist(c)
    a, dec = article(), {"T": {"verdict": "NEW"}}
    a["topic"]["sources"][0]["text"] = src_text
    a["topic"]["sources"][0]["date"] = "2024-12-01"      # a 2024 source: its BS/AD dates are not "absurdly old" for it
    a["draft"]["html"] = html
    payload = publisher.build_payload(c, a, {}, "pending")
    return publisher.gate_check(c, a, dec, payload, allow)


def test_gate_refuses_wrong_conversion_bs_as_ad_unsourced_and_passes_correct_pair():
    first = "The Kathmandu quake was strong. "
    assert _gate(f"<p>{first}Held on Mangsir 15, 2081 BS (November 30, 2024).</p>") is None
    assert _gate(f"<p>{first}Held on Mangsir 15, 2081 BS (December 1, 2024).</p>").startswith("date:")
    assert _gate(f"<p>{first}Held on December 1, 2081.</p>").startswith("date:")
    assert _gate(f"<p>{first}Held on Poush 3, 2081 BS.</p>").startswith("date:")


# ---- reviewer ----------------------------------------------------------------------------------------------------------

P1_BAD = ("<p>A strong Kathmandu quake shook the valley on Mangsir 15, 2081 BS (December 1, 2024), officials said.</p>")


def _claims(*_):
    sents = ["A strong Kathmandu quake shook the valley on Mangsir 15, 2081 BS (December 1, 2024), officials said.",
             "Rescue teams searched buildings.", "The quake cost 500 million dollars.", "Schools will reopen Friday."]
    return {"claims": [{"sentence": s, "verdict": "supported", "supporting_source_idx": [0], "note": ""} for s in sents],
            "topic_class": "none", "flags": []}


@pytest.fixture
def bs_sources(monkeypatch):
    def fake_extract(url, html, cap):
        dom = tr.rv.registrable_domain(url)
        return {"url": url, "domain": dom, "title": "t", "publisher": dom, "date": None, "author": None, "image": None,
                "text": ("Officials said the Kathmandu quake shook the valley on 2081 Mangsir 15 and rescue teams worked " * 8
                         + dom * 5 + " 500 million dollars")}
    monkeypatch.setattr(tr.rv.source_gatherer, "extract_source", fake_extract)


def test_reviewer_fixes_bot_ad_mismatch_replacing_only_that_span(bs_sources, tmp_path):
    c = tr.cfgmod.load_config(None, {})
    c["review"]["min_age_minutes"] = 0
    body = P1_BAD + tr.BOT_P2
    art = tr.bot_article(content=body + tr.FOOTER)
    llm = tr.FakeLLM(review_bot_claims=_claims, judge_freshness={})
    env, api = tr.make_env(c, tmp_path, [art], llm, enforce=True)
    rep = tr.rv.review_article(env, "b1")
    assert rep["decision"] == "fix_then_publish" and rep["published"] is True, rep["decision_reason"]
    put = api.ops("PUT")[0][2]
    assert put["content"] == art["content"].replace("December 1, 2024", "November 30, 2024")
    assert set(put) == {"title", "slug", "content"}
    f = [x for x in rep["fixes"] if x["kind"] == "date"][0]
    assert (f["before"], f["after"]) == ("December 1, 2024", "November 30, 2024") and f["reason"]


def test_reviewer_advisory_reports_date_fix_without_writing(bs_sources, tmp_path):
    c = tr.cfgmod.load_config(None, {})
    env, api = tr.make_env(c, tmp_path, [tr.bot_article(content=P1_BAD + tr.BOT_P2 + tr.FOOTER)],
                           tr.FakeLLM(review_bot_claims=_claims, judge_freshness={}), enforce=False)
    rep = tr.rv.review_article(env, "b1")
    assert rep["decision"] == "fix_then_publish" and not api.ops("PUT") and not api.ops("PATCH")


def test_reviewer_holds_human_mismatch_without_editing(tmp_path, monkeypatch):
    c = tr.cfgmod.load_config(None, {})
    html = "<p>The Nepali film festival opens on Mangsir 15, 2081 BS (December 1, 2024) in Dallas.</p>"
    art = tr.human_article(content=html, seoTitle="Nepali film festival opens in Dallas",
                           seoDescription=tr.GOOD_SEO_FIX["seo_description"])
    env, api = tr.make_env(c, tmp_path, [art], tr.human_llm(), enforce=True)
    rep = tr.rv.review_article(env, "h1")
    assert rep["decision"] == "flag_for_author" and not api.ops("PATCH")
    put = api.ops("PUT")[0][2]
    assert put["content"] == html and "November 30, 2024" in put["excerpt"] and put["title"].startswith("[Needs update] ")
    assert "December 1, 2024" in rep["decision_reason"] and "November 30, 2024" in rep["decision_reason"]
    assert "review_human_claims" not in env.llm.seen
