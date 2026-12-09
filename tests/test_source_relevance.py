"""Source relevance gate, writer refusal and the spare candidate (fourth dry run 20261207T233006Z, real saved data, no network)."""
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, relevance, shortfall, source_gatherer as sg, verifier, writer  # noqa: E402
from pipeline.common import RunContext  # noqa: E402

RUN = json.loads((Path(__file__).parent / "fixtures" / "replay_20261207T233006Z" / "run.json").read_text(encoding="utf-8"))
TOPICS = {t["topic"].split()[0] + t["topic"][-8:]: t for t in RUN["topics"]}
KAKAA = next(t for t in RUN["topics"] if "Ka Kaa Ki Kii" in t["topic"])
UGANDA = next(t for t in RUN["topics"] if "Uganda" in t["topic"])
BRIEFING = RUN["sources"][KAKAA["topic"]][0]
C = cfgmod.load_config(None, {}, env={})


def cfg(**o):
    return cfgmod.load_config(None, o, env={})


# ---- the gate on the real data ------------------------------------------------------------------------------------------------------------

def test_the_real_briefing_does_not_cover_the_film():
    ok, why = relevance.source_covers_topic(KAKAA, BRIEFING, C)
    assert ok is False and "ka kaa ki kii" in why
    assert "Evening Briefing" in BRIEFING["title"]


def test_the_real_cricket_sources_still_cover_their_topic():
    srcs = RUN["sources"][UGANDA["topic"]]
    verdicts = [relevance.source_covers_topic(UGANDA, s, C)[0] for s in srcs]
    assert any(verdicts) and relevance.entities(UGANDA) == ["uganda"]


@pytest.mark.parametrize("title,text,ok", [
    ("Ka Kaa Ki Kii earns 2 crore", "The film Ka Kaa Ki Kii opened on Friday. Its director apologised.", True),
    ("Box office", "the film KA KAA KI KII (Nepali) failed at the box office", True),                  # case/quote-insensitive
    ("Box office", "ka-kaa ki-kii earned little", True),                                               # punctuation normalised
    ("Daily Briefing | Monday", "Government meets. Ka Kaa Ki Kii director apologises after failure.", True),   # digest naming the entity
    ("Evening Briefing | Monday", "Government and politics roundup. No films today.", False),
    ("Politics news", "The minister spoke about the budget and elections.", False),
])
def test_entity_gate(title, text, ok):
    assert relevance.source_covers_topic(KAKAA, {"title": title, "text": text}, C)[0] is ok


def test_digest_pages_need_the_full_entity_phrase():
    t = {"topic": "Kabaddi 5 Nepali movie tops box office", "search_query": "Kabaddi 5 box office", "focus_keyword": "Kabaddi 5"}
    assert not relevance.source_covers_topic(t, {"title": "News roundup", "text": "Kabaddi was discussed. Five films opened."}, C)[0]
    assert relevance.source_covers_topic(t, {"title": "News roundup", "text": "Kabaddi 5 leads the box office with 13 crore."}, C)[0]


def test_generic_topic_uses_the_term_ratio_and_brief_topics_are_exempt():
    t = {"topic": "Nepali films pulled from theaters amid show disputes", "search_query": "films pulled theaters show disputes", "focus_keyword": ""}
    assert relevance.entities(t) == []
    assert relevance.source_covers_topic(t, {"title": "x", "text": "Several films were pulled from theaters over show disputes."}, C)[0]
    assert not relevance.source_covers_topic(t, {"title": "x", "text": "The minister met the ambassador about trade."}, C)[0]
    assert relevance.source_covers_topic(dict(KAKAA, brief={"id": "x"}), BRIEFING, C)[0]            # the owner's own links are never filtered
    assert relevance.source_covers_topic(KAKAA, BRIEFING, cfg(source_relevance_enabled=False))[0]


# ---- gather: irrelevant sources never count -----------------------------------------------------------------------------------------------------

def _entry(url):
    host = url.split("/")[2]
    return {"link": url, "title": "x - " + host, "source": {"title": host, "href": f"https://{host}"}}


def test_gather_rejects_the_briefing_and_records_it(monkeypatch):
    monkeypatch.setattr(sg, "extract_source", lambda url, html, cap: dict(BRIEFING, url=url, domain=sg.registrable_domain(url)))
    stats, diag = sg.new_resolve_stats(), {}
    g = sg.gather_topic(dict(KAKAA), C, sg.build_allowlist(C), fetch=lambda u: (u, "<html/>"),
                        news_search=lambda q, h: [_entry(BRIEFING["url"])], decode=lambda l: l, stats=stats, diag=diag)
    assert g is None and stats["rejected_irrelevant"] >= 1 and diag["irrelevant"][0]["domain"] == "nepalnews.com"
    assert "did not cover the topic" in shortfall.explain_gather({"detail": diag, "reason": "x"})


def test_gather_moves_on_to_the_next_entertainment_candidate(tmp_path, monkeypatch):
    c = cfg(category_counts={"entertainment": 1}, categories=["entertainment"], max_articles_per_run=1)
    ctx = RunContext("g", c, tmp_path)
    nxt = next(t for t in RUN["topics"] if "pulled from theaters" in t["topic"])
    ctx.write("scout", {"topics": [KAKAA, nxt, next(t for t in RUN["topics"] if "Kabaddi" in t["topic"])]})
    good = {"url": "https://english.ratopati.com/story/9/films-pulled", "domain": "ratopati.com", "title": "Films pulled from theaters over show disputes",
            "publisher": "Ratopati", "date": None, "text": "Several Nepali films were pulled from theaters over show disputes this week. " * 6}

    def extract(url, html, cap):
        return dict(BRIEFING, url=url, domain=sg.registrable_domain(url)) if "nepalnews" in url else dict(good, url=url)
    monkeypatch.setattr(sg, "extract_source", extract)
    monkeypatch.setattr(sg, "fetch_html", lambda u: (u, "<html/>"))
    monkeypatch.setattr(sg, "search_editions", lambda q, h, eds: [_entry(BRIEFING["url"])] if "Ka Kaa" in q else [_entry(good["url"])])
    monkeypatch.setattr(sg, "decode_google_news_link", lambda l: l)
    out = sg.run(ctx)
    names = [t["topic"] for t in out["topics"]]
    assert KAKAA["topic"] not in names and nxt["topic"] in names                      # Ka Kaa Ki Kii skipped, the next candidate gathered
    dropped = [d["topic"] for d in out["dropped"]]
    assert dropped[0] == KAKAA["topic"] and out["resolve_stats"]["rejected_irrelevant"] == len(dropped)   # the spare was irrelevant too


# ---- spare candidate: N + 1 gathered, only N written ---------------------------------------------------------------------------------------------

def _t(name, cat):
    return {"topic": name, "category": cat, "search_query": "q", "focus_keyword": "k", "tags": []}


def test_one_spare_is_gathered_per_category_and_only_n_are_written(tmp_path, monkeypatch):
    c = cfg(category_counts={"entertainment": 1, "sports": 1}, categories=["entertainment", "sports"], max_articles_per_run=2)
    ctx = RunContext("s", c, tmp_path, llm=SimpleNamespace(spent=0.0))
    topics = [_t(f"E{i}", "entertainment") for i in range(3)] + [_t(f"S{i}", "sports") for i in range(3)]
    ctx.write("scout", {"topics": topics})
    monkeypatch.setattr(sg, "gather_topic", lambda t, *a, **k: dict(t, sources=[{"url": f"https://a.com/{t['topic']}", "domain": "a.com"}]))
    gathered = [t["topic"] for t in sg.run(ctx)["topics"]]
    assert gathered == ["E0", "E1", "S0", "S1"]                                      # N + 1 each, never more
    ctx.write("freshness", {"decisions": {n: {"verdict": "NEW"} for n in gathered} | {"E0": {"verdict": "DUPLICATE"}}})
    wrote = []

    def fake_write(llm, cfg_, topic):
        wrote.append(topic["topic"])
        return {"title": topic["topic"], "html": "<p>x</p>", "claims": [{"text": "x", "source_idx": 0}], "problems": []}
    monkeypatch.setattr(writer, "write_article", fake_write)
    verifier.write_run(ctx)
    assert wrote == ["E1", "S0"]                  # E0 is a duplicate, so the spare E1 becomes the primary; S1 (spare) stays unwritten


# ---- writer refusal ------------------------------------------------------------------------------------------------------------------------------

class LLM:
    spent = 0.0

    def __init__(self, result):
        self.result = result

    def call_tool(self, *a, **k):
        return copy.deepcopy(self.result)


BASE = {"title": "x", "excerpt": "e", "html": "<p>x</p>", "claims": [{"text": "x", "source_idx": 0}], "seo": {"title": "t", "description": "d",
        "focus_keyword": "k", "keywords": []}, "tags": [], "confidence": 0.5, "insufficient_sources": False, "refusal_reason": ""}


def test_writer_returns_a_structured_refusal_not_an_article():
    topic = dict(KAKAA, sources=[dict(BRIEFING)])
    d = writer.write_article(LLM(dict(BASE, insufficient_sources=True, refusal_reason="the sources are a politics digest", html="", claims=[])), C, topic)
    assert d["insufficient_sources"] is True and d["problems"] == ["insufficient sources: the sources are a politics digest"]


def test_meta_article_about_missing_coverage_is_caught_by_the_backstop():
    topic = dict(KAKAA, sources=[dict(BRIEFING)])
    meta = RUN["meta_article"]
    d = writer.write_article(LLM(dict(BASE, title=meta["title"], html=meta["html"])), C, topic)
    assert meta["title"].lower().startswith("no source coverage") and d["insufficient_sources"] is True


def test_refusal_counts_as_a_failed_draft_and_the_spare_replaces_it(tmp_path, monkeypatch):
    c = cfg(category_counts={"entertainment": 1}, categories=["entertainment"], max_articles_per_run=1)
    ctx = RunContext("r", c, tmp_path, llm=SimpleNamespace(spent=0.0))
    topics = [dict(_t("A", "entertainment"), sources=[{"url": "https://a.com/A", "domain": "a.com", "text": "x"}]),
              dict(_t("B", "entertainment"), sources=[{"url": "https://a.com/B", "domain": "a.com", "text": "x"}])]
    ctx.write("gather", {"topics": topics})
    ctx.write("freshness", {"decisions": {"A": {"verdict": "NEW"}, "B": {"verdict": "NEW"}}})

    def fake_write(llm, cfg_, topic):
        if topic["topic"] == "A":
            return {"title": "", "html": "", "claims": [], "problems": ["insufficient sources: x"], "insufficient_sources": True, "refusal_reason": "x"}
        return {"title": "B", "html": "<p>b</p>", "claims": [{"text": "b", "source_idx": 0}], "problems": []}
    monkeypatch.setattr(writer, "write_article", fake_write)
    calls = []
    monkeypatch.setattr(verifier, "verify_article", lambda llm, cfg_, t, d: calls.append(t["topic"]) or {"claims_verified": True, "quality_score": 80, "flags": []})
    verifier.write_run(ctx)
    out = verifier.verify_run(ctx)
    wr = ctx.read("write")
    assert [a["topic"]["topic"] for a in wr["articles"]] == ["A", "B"] and calls == ["B"]          # A never reaches the (paid) verifier
    assert wr["replacements"][0]["topic"] == "B" and wr["replacements"][0]["verified"] is True
    assert [r["claims_verified"] for r in out["results"]] == [False, True]
