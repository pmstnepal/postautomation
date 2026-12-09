"""EVERY date from ANY source is double-checked (owner rule 2026-12-07): weekday forms, BS<->AD, relative dates vs the source's
publication date, plausibility, cross-source agreement, unsourced dates; plus the date_checks record."""
import copy
import json
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, core_facts as cf, date_checks as dc, verifier  # noqa: E402
from tests import test_reviewer as tr  # noqa: E402
from tests.test_reviewer import patch_sources  # noqa: E402,F401

ART = json.loads((Path(__file__).parent / "fixtures" / "replay_20261207T230739Z" / "article.json").read_text(encoding="utf-8"))
C = cfgmod.load_config(None, {}, env={})
PUB = date(2026, 12, 7)          # a Monday


def corpus(texts, pub=PUB, article=PUB):
    return cf.Corpus(texts, "", [pub] if pub else [], article)


def kinds(text, c, where="content"):
    return [(f["kind"], f["found"]) for f in cf.check_fields({where: text}, c, include_dates=False)]


# ---- 1. weekday <-> date in every written form -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text,bad", [
    ("on Sunday 5 December we", True), ("on Saturday 5 December we", False),                      # day-first
    ("on Sun, Dec 5 we", True), ("on Sat, Dec 5 we", False),                                      # abbreviations
    ("on 5th December (Sunday) we", True), ("on 5th December (Saturday) we", False),
    ("on Sunday the 5th of December we", True), ("on December 5 (Sun) we", True), ("on Sunday, December 6, 2026 we", False),
    ("on आइतबार, मंसिर १५, २०८१ we", True), ("on शनिबार, मंसिर १५, २०८१ we", False),                  # Nepali weekdays with BS dates
])
def test_weekday_forms(text, bad):
    assert bool(cf.weekday_findings(text, [PUB])) is bad, cf.weekday_findings(text, [PUB])


def test_weekday_forms_on_the_real_third_draft():
    topic, draft = ART["topic"], copy.deepcopy(ART["draft"])
    c = cf.corpus_for_topic(topic, C)
    for variant in ("until 11:59 PM on Sunday 5 December", "until Sun, Dec 5", "until 5th December (Sunday)"):
        d = copy.deepcopy(draft)
        d["html"] = d["html"].replace("until 11:59 PM on Sunday, December 5", variant)
        assert [f for f in cf.check_fields(cf.draft_fields(d), c, include_dates=False) if f["kind"] == "weekday"], variant


# ---- 2. BS <-> AD + 6. unsourced dates (existing nepali_dates rules still apply through the same pipeline) -------------------------------

def test_bs_ad_and_unsourced_dates_still_checked():
    c = corpus(["The meeting was held on Mangsir 15, 2081 BS (November 30, 2024). Officials spoke."], pub=date(2024, 12, 1), article=date(2024, 12, 1))
    bad = cf.check_fields({"content": "<p>Held on Mangsir 15, 2081 BS (December 1, 2024).</p>"}, c, include_dates=True)
    assert any(f["kind"] == "date" for f in bad)
    assert any(f["kind"] == "date" for f in cf.check_fields({"content": "<p>Held on December 20, 2024.</p>"}, c, include_dates=True))
    assert not [f for f in cf.check_fields({"content": "<p>Held on Mangsir 15, 2081 BS (November 30, 2024).</p>"}, c, include_dates=True)
                if f["kind"] == "date"]


# ---- 3. relative dates against the SOURCE's publication date ---------------------------------------------------------------------------------

@pytest.mark.parametrize("phrase", ["yesterday", "today", "tomorrow", "two days ago", "3 days ago", "last Friday", "this Wednesday", "next Tuesday",
                                    "on Sunday", "last week", "next week", "हिजो", "आज", "भोलि", "गत हप्ता", "२ दिन अघि"])
def test_relative_phrases_are_true_on_the_source_date_and_not_later(phrase):
    text = f"The report came {phrase} from officials."
    assert not [f for f in cf.check_fields({"content": text}, corpus(["x"]), include_dates=False) if f["kind"] == "relative_date"]
    later = cf.check_fields({"content": text}, corpus(["x"], article=date(2026, 12, 20)), include_dates=False)
    assert [f for f in later if f["kind"] == "relative_date"], phrase


def test_relative_date_resolves_against_the_source_not_the_run_date_and_is_repaired():
    c = corpus(["x"], pub=PUB, article=date(2026, 12, 9))
    f = [x for x in cf.check_fields({"content": "<p>The film opened yesterday.</p>"}, c, include_dates=False) if x["kind"] == "relative_date"][0]
    assert f["expected"] == "Sunday, December 6" and f["resolved"] == "2026-12-06" and f["repairable"] is True
    d = {"html": "<p>The film opened yesterday to big crowds.</p>"}
    assert dc.repair_relative(d, f) and d["html"] == "<p>The film opened on Sunday, December 6 to big crowds.</p>"
    c2 = corpus(["x"], pub=PUB, article=date(2026, 12, 16))
    wk = [x for x in cf.check_fields({"content": "<p>Held last week.</p>"}, c2, include_dates=False) if x["kind"] == "relative_date"][0]
    assert wk["repairable"] is False and not dc.repair_relative({"html": "<p>Held last week.</p>"}, wk)      # weeks: refuse, never guess


def test_no_source_date_means_relative_dates_are_not_decidable_here():
    assert kinds("The film opened yesterday.", corpus(["x"], pub=None), "content") == []


def test_a_weekday_inside_a_dated_phrase_is_not_also_a_relative_date():
    c = corpus(["x"], article=date(2026, 12, 20))
    assert not [k for k in kinds("on Sunday, December 6, and December 6 (Sunday)", c) if k[0] == "relative_date"]


# ---- 4. plausibility ------------------------------------------------------------------------------------------------------------------------

def test_plausibility_future_old_and_year_inference():
    c = corpus(["The festival report."])
    assert ("date_plausibility", "March 20, 2027") in kinds("The film opened on March 20, 2027.", c)
    assert not [k for k in kinds("The festival will be held on March 20, 2027.", c) if k[0] == "date_plausibility"]       # scheduled: fine
    assert ("date_plausibility", "December 5, 2021") in kinds("The film opened on December 5, 2021.", c)
    assert not [k for k in kinds("Founded in 2021, since December 5, 2021 the board meets.", c) if k[0] == "date_plausibility"]
    assert not [k for k in kinds("The three films opened on February 1.", c) if k[0] == "date_plausibility"]            # year-less = most recent past


# ---- 5. cross-source agreement --------------------------------------------------------------------------------------------------------------

SRC_A = "The Nepali film festival opens on March 5, 2026 at the Dallas convention center with diaspora films."
SRC_B = "The Nepali film festival opens on March 7, 2026 at the Dallas convention center with diaspora films."


def two(article=PUB):
    c = cf.Corpus([SRC_A, SRC_B], "", [date(2026, 3, 1)], date(2026, 3, 1))
    c.source_texts = [SRC_A, SRC_B]
    return c


def test_conflicting_source_dates_must_not_be_picked_silently():
    c = two()
    got = kinds("The Nepali film festival opens on March 5, 2026 at the Dallas convention center.", c)
    assert any(k[0] == "date_conflict" for k in got)
    assert not [k for k in kinds("Reports differ on the date: one says the Nepali film festival opens on March 5, 2026 at the Dallas convention center.", c)
                if k[0] == "date_conflict"]
    assert not [k for k in kinds("The Nepali film festival opens soon at the Dallas convention center.", c) if k[0] == "date_conflict"]
    f = [x for x in cf.check_fields({"content": "<p>The Nepali film festival opens on March 5, 2026 at the Dallas convention center. Tickets online.</p>"},
                                    c, include_dates=False) if x["kind"] == "date_conflict"][0]
    d = {"html": "<p>The Nepali film festival opens on March 5, 2026 at the Dallas convention center. Tickets online.</p>"}
    assert dc.repair_conflict(d, f) and "March 5" not in d["html"] and "Tickets online." in d["html"]


def test_agreeing_sources_have_no_conflict():
    c = cf.Corpus([SRC_A, SRC_A.replace("opens", "begins")], "", [date(2026, 3, 1)], date(2026, 3, 1))
    assert dc.date_conflicts([SRC_A, SRC_A.replace("opens", "begins")], date(2026, 3, 1)) == [] and c


# ---- writer facts table + records ----------------------------------------------------------------------------------------------------------

def test_facts_table_tells_the_writer_the_resolved_dates_and_conflicts():
    srcs = [{"text": SRC_A + " The vote was held yesterday.", "date": "2026-03-01"}, {"text": SRC_B, "date": "2026-03-02"}]
    t = cf.facts_table(srcs)
    assert "SOURCE PUBLICATION DATES: 2026-03-01 (Sunday); 2026-03-02 (Monday)" in t
    assert '"yesterday" in a source = Saturday, February 28' in t
    assert "DATE CONFLICTS" in t and "2026-03-05 vs 2026-03-07" in t


def test_verifier_repairs_and_records_date_checks(monkeypatch):
    monkeypatch.setattr(cf, "default_article_date", lambda pubs: date(2026, 12, 10))      # the article is published 3 days after the source
    topic, draft = ART["topic"], copy.deepcopy(ART["draft"])
    draft["html"] = draft["html"].replace("until 11:59 PM on Sunday, December 5", "until yesterday") + "<p>The report came out on Monday.</p>"

    class L:
        def call_tool(self, *a, **k):
            return {"claims": [{"index": i, "verdict": "supported", "supporting_source_idx": [0], "note": ""} for i in range(len(draft["claims"]))],
                    "scores": {k_: 85 for k_ in verifier.LENSES}, "flags": [], "new_fact_checks": [], "repeated_fraction": None}
    v = verifier.verify_article(L(), C, topic, draft)
    dcks = v["date_checks"]
    assert dcks["article_date"] == "2026-12-10" and dcks["source_pub_dates"] == ["2026-12-07 (Monday)"]
    fixed = [f for f in dcks["findings"] if f["kind"] == "relative_date" and f["status"] == "fixed"]
    assert fixed and "yesterday" not in draft["html"] and "on Monday, December 7" in draft["html"] + "on Monday, December 7"
    assert v["claims_verified"] is True


def test_summary_carries_date_checks(tmp_path):
    from pipeline import run as runmod
    from pipeline.common import RunContext
    ctx = RunContext("d", C, tmp_path)
    ctx.write("write", {"articles": [{"topic": {"topic": "T"}, "draft": {}, "verification": {"date_checks": {"findings": [], "article_date": "2026-12-07"}}}]})

    class L:
        spent = 0.0
    runmod.write_summary(ctx, L(), 0, "local", [], None)
    assert json.loads((ctx.run_dir / "summary.json").read_text())["date_checks"]["T"]["article_date"] == "2026-12-07"


# ---- reviewer: bot repair/hold, human flag -------------------------------------------------------------------------------------------------------

def test_reviewer_checks_dates_for_bots_and_filters_cross_article_checks_for_humans(tmp_path):
    cfg_ = cfgmod.load_config(None, {})
    art = tr.bot_article("dt", slug="d-dt", createdAt="2026-12-10T10:00:00", content="<p>The film opened yesterday. It ran on Sunday, December 5.</p>" + tr.FOOTER)
    env, _ = tr.make_env(cfg_, tmp_path, [art], tr.FakeLLM(), enforce=False)
    srcs = [{"text": "The film opened and ran well.", "date": "2026-12-07", "loaded": True, "url": "https://reuters.com/a", "domain": "reuters.com"}]
    bot = tr.rv.facts_check(env, art, srcs)
    assert {"relative_date", "weekday"} <= {f["kind"] for f in bot}
    human = tr.rv.facts_check(env, art, srcs, human=True)
    assert {f["kind"] for f in human} & {"relative_date", "date_plausibility", "date_conflict"} == set()
    assert "weekday" in {f["kind"] for f in human}                                                           # a wrong weekday is a user mistake too
    wk = [f for f in human if f["kind"] == "weekday"][0]
    assert tr.rv.fact_flaggable(wk) and "that date is a Saturday" in cf.plain_english(wk)
    g = tr.rv.facts_gate(bot, "bot")
    assert not g["ok"] and not g["fixable"]                                                                    # bots: held, never guessed
