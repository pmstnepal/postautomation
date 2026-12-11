"""Flow v3 (2026-12-11): repair-or-remove verifier, source-first ranking, one-source policy, replacement cap, gallery perceptual dedupe."""
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, gallery, review as rv, source_first, verifier  # noqa: E402

C = cfgmod.load_config(None, {}, env={})
SRC = ("Nepali singer John Yonjan announced the release of his new album on Friday. The album has nine songs. "
       "The makers said a launch event will follow in Kathmandu. " * 3)


def topic():
    return {"topic": "John Yonjan album", "category": "entertainment", "focus_keyword": "John Yonjan album",
            "sources": [{"publisher": "Onlinekhabar", "domain": "onlinekhabar.com", "url": "https://www.onlinekhabar.com/entertainment/a",
                         "text": SRC, "date": None, "title": "John Yonjan album"}]}


class LLM:
    def __init__(self, verdict="supported", n=2):
        self.v, self.n = verdict, n

    def call_tool(self, model, system, user, tool, *a, **k):
        if tool == "repair_attribution":
            lines = [l[2:].strip() for l in user.split('kind="uncovered">')[-1].splitlines() if l.startswith("- ")]
            return {"edits": [], "uncovered": [{"sentence": s, "verdict": self.v} for s in lines]}
        return {"claims": [{"index": i, "verdict": "supported", "supporting_source_idx": [0], "note": ""} for i in range(self.n)],
                "scores": {k_: 85 for k_ in verifier.LENSES}, "flags": [], "new_fact_checks": [], "repeated_fraction": None}


def draft(html):
    return {"title": "John Yonjan album released", "excerpt": "John Yonjan released an album.", "html": html,
            "claims": [{"text": "John Yonjan announced the release of his new album", "source_idx": 0},
                       {"text": "The album has nine songs", "source_idx": 0}],
            "problems": [], "seo": {"title": "t", "description": "d", "focus_keyword": "John Yonjan album"}, "tags": []}


LEAD = "<p>Nepali singer John Yonjan announced the release of his new album, according to reports. The album has nine songs.</p>"


def test_unclaimed_name_in_a_body_sentence_is_removed_not_fatal_for_single_source():
    d = draft(LEAD + "<p>The singer Ramesh Karkee Thapa also joined a rival label in 2019.</p>")
    v = verifier.verify_article(LLM("unsupported"), C, topic(), d)
    assert "Ramesh Karkee" not in d["html"] and v["claims_verified"] is True and v["single_source"] is True
    assert any(r["action"] == "remove" for r in v["unclaimed_repairs"])


def test_unclaimed_contradicted_sentence_blocks():
    d2 = draft(LEAD + "<p>The singer Ramesh Karkee Thapa also joined a rival label in 2019.</p>")
    assert verifier.verify_article(LLM("contradicted"), C, topic(), d2)["claims_verified"] is False


def test_unclaimed_item_in_the_lead_is_never_removed_and_blocks_when_unsupported():
    d = draft("<p>Nepali singer Ramesh Karkee Thapa announced the release of his new album in 2019.</p><p>The album has nine songs.</p>")
    v = verifier.verify_article(LLM("unsupported"), C, topic(), d)
    assert "Ramesh Karkee" in d["html"] and v["claims_verified"] is False


def test_transliteration_variant_is_fixed_to_the_source_spelling():
    d = draft(LEAD + "<p>The makers said John Yonjon will attend a launch event in Kathmandu.</p>")
    v = verifier.verify_article(LLM(), C, topic(), d)
    assert "Yonjon" not in d["html"] and v["claims_verified"] is True


def test_unsourced_gregorian_date_in_the_body_is_dropped_but_the_lead_blocks():
    d = draft(LEAD + "<p>The album was released on December 20, 2031.</p>")
    v = verifier.verify_article(LLM(), C, topic(), d)
    assert "2031" not in d["html"] and not v["date_problems"] and v["date_repairs"]
    d2 = draft("<p>Nepali singer John Yonjan announced a new album on December 20, 2031.</p><p>The album has nine songs.</p>")
    assert verifier.verify_article(LLM(), C, topic(), d2)["claims_verified"] is False


# ---- source-first ranking ---------------------------------------------------------------------------------------------------------------------

def test_keyword_rank_prefers_high_rank_terms_then_newest():
    ranks = source_first.load_keyword_ranks()
    assert source_first.keyword_score("Nepali movie trailer out", "entertainment", ranks) > source_first.keyword_score("Nepali concert tonight", "entertainment", ranks) > 0
    now = datetime.now(timezone.utc).timestamp()
    items = [{"text": "Nepali concert in town", "category_hint": "entertainment", "published_ts": now - 100, "trusted_link": True},
             {"text": "Nepali movie opens", "category_hint": "entertainment", "published_ts": now - 3600, "trusted_link": True},
             {"text": "Nepali movie sequel", "category_hint": "entertainment", "published_ts": now - 60, "trusted_link": True},
             {"text": "Nepali movie too old", "category_hint": "entertainment", "published_ts": now - 99 * 3600, "trusted_link": True},
             {"text": "Nepali movie untrusted", "category_hint": "entertainment", "published_ts": now, "trusted_link": False}]
    out = source_first.rank_items(items, ranks, recency_hours=48)
    assert [i["text"] for i in out] == ["Nepali movie sequel", "Nepali movie opens", "Nepali concert in town", "Nepali movie untrusted"]


# ---- replacement cap --------------------------------------------------------------------------------------------------------------------------

def test_replacement_must_be_a_different_story():
    a = {"topic": "Danny Dangerous film release date announced", "search_query": "Danny Dangerous film"}
    assert verifier.same_story({"topic": "Danny Dangerous trailer out", "search_query": "Danny Dangerous"}, a)
    assert not verifier.same_story({"topic": "Nepal beat UAE in cricket", "search_query": "Nepal UAE cricket"}, a)


# ---- gallery perceptual dedupe ----------------------------------------------------------------------------------------------------------------

def _pic(seed=0):
    im = Image.new("RGB", (800, 600), (30 + seed * 40, 80, 160))
    d = ImageDraw.Draw(im)
    d.ellipse((100 + seed * 90, 100, 500, 450), fill=(240, 200, 20))
    d.rectangle((520, 50 + seed * 60, 780, 300), fill=(200, 30, 30))
    return im


def test_resized_and_recompressed_copies_are_near_duplicates_but_other_pictures_are_not():
    import io
    a = _pic(0)
    buf = io.BytesIO()
    a.resize((400, 300)).save(buf, "JPEG", quality=40)
    copy = Image.open(io.BytesIO(buf.getvalue())).convert("RGB")
    assert gallery.same_picture(gallery.fingerprint(a), gallery.fingerprint(copy))
    assert not gallery.same_picture(gallery.fingerprint(a), gallery.fingerprint(_pic(3)))


def test_gallery_url_dedupe_ignores_query_strings():
    topic_ = {"sources": [{"url": "https://x.com/a", "publisher": "X", "images": [{"src": "https://x.com/i.jpg?w=300"}, {"src": "https://x.com/i.jpg?w=900"}]}]}
    assert len(gallery.candidates(C, topic_, "https://x.com/i.jpg?w=100", None)) == 0


def test_reviewer_gallery_duplicates_are_detected_and_never_block():
    art = {"imageKey": "media/u/11111111-1111-1111-1111-111111111111",
           "galleryImages": '["media/u/22222222-2222-2222-2222-222222222222", "media/u/22222222-2222-2222-2222-222222222222", "media/u/11111111-1111-1111-1111-111111111111"]'}
    clean, dup = rv.gallery_dupes(art)
    assert clean == ["media/u/22222222-2222-2222-2222-222222222222"] and len(dup) == 2


def test_unsupported_claim_in_a_body_sentence_is_removed_for_bot_posts_but_not_the_lead():
    class L(LLM):
        def call_tool(self, model, system, user, tool, *a, **k):
            r = super().call_tool(model, system, user, tool, *a, **k)
            if tool == "verify_article":
                r["claims"][-1] = {"index": len(r["claims"]) - 1, "verdict": "unsupported", "supporting_source_idx": [], "note": "gregorian range"}
            return r
    greg = "The year 2084 BS runs from April 14 to April 13 in the Gregorian calendar."
    d = draft(LEAD + f"<p>{greg}</p>")
    d["claims"].append({"text": greg, "source_idx": 0})
    v = verifier.verify_article(L(n=3), C, topic(), d)
    assert "Gregorian" not in d["html"] and v["claims_verified"] is True and v["removed_unsupported"]
    d2 = draft("<p>Nepali singer John Yonjan announced the release of his new album.</p><p>The album has nine songs.</p>")
    d2["claims"] = [{"text": "Nepali singer John Yonjan announced the release of his new album", "source_idx": 0}, {"text": "The album has nine songs", "source_idx": 0}]
    class L2(LLM):
        def call_tool(self, model, system, user, tool, *a, **k):
            r = super().call_tool(model, system, user, tool, *a, **k)
            if tool == "verify_article":
                r["claims"][0]["verdict"] = "unsupported"
            return r
    assert verifier.verify_article(L2(), C, topic(), d2)["claims_verified"] is False
