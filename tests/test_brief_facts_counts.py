"""'My story' briefs, core facts check and per-category counts (offline)."""
import json
import sys
from datetime import date
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import brief as briefmod, config as cfgmod, core_facts as cf, media, publisher  # noqa: E402
from pipeline import run as runmod, source_gatherer as sg, verifier, writer  # noqa: E402
from pipeline.common import RunContext  # noqa: E402
from tests import test_reviewer as tr  # noqa: E402
from tests.seo_fixture import GOOD_SEO  # noqa: E402

BID = "20261207T101500Z"
NOTES = ("Ram Bahadur Thapa opened the Nepali film festival in Dallas on Saturday at 7:00 pm NPT. "
         "About 1,200 people attended. \"We will keep Nepali cinema alive\" said Thapa. Tickets cost 25 dollars.")


def cfg(**o):
    return cfgmod.load_config(None, o, env={})


def make_brief(root, bid=BID, basis="original", n_images=2, **over):
    d = Path(root) / "briefs" / bid
    (d / "images").mkdir(parents=True, exist_ok=True)
    imgs = []
    for i in range(1, n_images + 1):
        Image.new("RGB", (600, 400), (i * 40, 90, 120)).save(d / "images" / f"img{i}.jpg")
        imgs.append({"file": f"img{i}.jpg", "caption": f"Festival crowd {i}", "credit": "", "rights_confirmed": True})
    b = {"id": bid, "created_at": "2026-12-07T10:15:00Z", "category": "entertainment", "basis": basis,
         "topic": "Nepali film festival opens in Dallas", "details": NOTES, "links": [], "language": "en", "images": imgs}
    b.update(over)
    (d / "brief.json").write_text(json.dumps(b), encoding="utf-8")
    return d


# ---- brief validation ---------------------------------------------------------------------------------------------

def test_brief_valid_and_unconfirmed_rights_skipped(tmp_path):
    d = make_brief(tmp_path)
    b = json.loads((d / "brief.json").read_text())
    b["images"][1]["rights_confirmed"] = False
    (d / "brief.json").write_text(json.dumps(b))
    loaded = briefmod.load_brief(tmp_path, BID)
    assert [u["file"] for u in loaded["usable"]] == ["img1.jpg"]
    assert loaded["_hash"] and loaded["_notes_hash"]


@pytest.mark.parametrize("bid", ["../x", "2026", "20261207T101500Z/..", "20261207t101500z"])
def test_brief_bad_id_and_traversal(tmp_path, bid):
    make_brief(tmp_path)
    with pytest.raises(briefmod.BriefError):
        briefmod.load_brief(tmp_path, bid)


def test_brief_rejects_unknown_keys_and_bad_values(tmp_path):
    for over in ({"extra": 1}, {"basis": "magic"}, {"topic": "abc"}, {"links": ["ftp://x.com"]}, {"category": "politics"}):
        make_brief(tmp_path, **over)
        with pytest.raises(briefmod.BriefError):
            briefmod.load_brief(tmp_path, BID)


def test_brief_oversize_and_fake_image(tmp_path, monkeypatch):
    make_brief(tmp_path)
    monkeypatch.setattr(briefmod, "MAX_IMAGE_BYTES", 100)
    b = briefmod.load_brief(tmp_path, BID)
    assert not b["usable"] and any("10 MB" in note for note in b["image_notes"])
    monkeypatch.undo()
    (tmp_path / "briefs" / BID / "images" / "img1.jpg").write_bytes(b"not an image at all")
    b = briefmod.load_brief(tmp_path, BID)
    assert [photo["file"] for photo in b["usable"]] == ["img2.jpg"]
    assert any("image img1.jpg is not a valid image" in note for note in b["image_notes"])


def test_brief_exclusive_with_categories_and_counts(tmp_path):
    for argv in (["--brief", BID, "--categories", "sports"], ["--brief", BID, "--per-category", "2"],
                 ["--brief", BID, "--counts", "sports=1"]):
        with pytest.raises(SystemExit) as e:
            runmod.main(argv)
        assert e.value.code == 2


# ---- gather: research needs sources, original uses the notes -----------------------------------------------------------

def _topic(tmp_path, basis):
    make_brief(tmp_path, basis=basis, links=["https://example.org/post"])
    b = briefmod.load_brief(tmp_path, BID)
    return b, briefmod.scout_topic(b)


def test_research_brief_requires_min_sources(tmp_path):
    _b, t = _topic(tmp_path, "research")
    ctx = RunContext("r", cfg(), tmp_path)
    g = sg.gather_brief_topic(ctx, t, ctx.cfg, sg.build_allowlist(ctx.cfg), sg.new_resolve_stats(), sg.PublisherIndex(),
                              sg.Counter(), [], fetch=lambda u: (u, "<html/>"), news_search=lambda q, h: [])
    assert g is None   # example.org is not allowlisted and Google News found nothing: refused as today


def test_original_brief_only_allowlisted_links_are_evidence(tmp_path, monkeypatch):
    make_brief(tmp_path, basis="original", links=["https://example.org/post", "https://www.reuters.com/story"])
    b = briefmod.load_brief(tmp_path, BID)
    t = briefmod.scout_topic(b)
    monkeypatch.setattr(sg, "extract_source", lambda url, html, cap: {"url": url, "domain": "x", "title": "t",
                                                                      "publisher": "Pub", "date": None, "text": "x " * 50})
    ctx = RunContext("o", cfg(), tmp_path)
    g = sg.gather_brief_topic(ctx, t, ctx.cfg, sg.build_allowlist(ctx.cfg), sg.new_resolve_stats(), sg.PublisherIndex(),
                              sg.Counter(), [], fetch=lambda u: (u, "<html/>"))
    assert g["sources"][0]["kind"] == "brief_notes" and g["sources"][0]["publisher"] == "PMST US-Nepal reporting"
    assert [x["url"] for x in g["sources"][1:]] == ["https://www.reuters.com/story"]          # allowlisted: evidence
    assert [x["url"] for x in g["brief_background"]] == ["https://example.org/post"]          # context only
    footer = publisher.sources_footer(g["sources"], original=True)
    assert "reuters.com" in footer and "example.org" not in footer


# ---- writer: original writes only from the notes ----------------------------------------------------------------------

class CaptureLLM:
    spent = 0.0

    def __init__(self, result):
        self.result, self.calls = result, []

    def call_tool(self, model, system, user, tool, *a, **k):
        self.calls.append((system, user, tool))
        return self.result


SEO = {"title": "Nepali film festival in Dallas", "description": "The Nepali film festival opened in Dallas on Saturday, "
       "and about 1,200 people attended the opening night of the event with the festival organisers.",
       "focus_keyword": "film festival", "keywords": ["Nepali film", "Dallas festival", "Nepali cinema", "film festival",
                                                      "Nepali diaspora"]}


def _draft(html, claims, title="Nepali film festival opens in Dallas"):
    return {"title": title, "excerpt": "The Nepali film festival opened in Dallas on Saturday.", "html": html,
            "claims": [{"text": c, "source_idx": 0} for c in claims], "seo": dict(SEO), "tags": list(SEO["keywords"]), "confidence": 0.9}


def test_original_writer_uses_notes_only_prompt_and_facts_table(tmp_path):
    b, t = _topic(tmp_path, "original")
    topic = dict(t, sources=[briefmod.notes_source(b)], independent_groups=1)
    llm = CaptureLLM(_draft("<p>x film festival</p>", ["x"]))
    writer.write_article(llm, cfg(), topic)
    system, user, _ = llm.calls[0]
    assert "ORIGINAL STORY MODE" in system and "Ram Bahadur Thapa" in user
    assert "FACTS TABLE" in user and "7:00 pm NPT (8:15 am ET)" in user or "pm NPT (" in user


# ---- verifier: unsupported claims removed for original --------------------------------------------------------------------

class VLLM:
    spent = 0.0

    def __init__(self, verdicts):
        self.v = verdicts

    def call_tool(self, model, system, user, tool, *a, **k):
        self.system = system
        return {"claims": [{"index": i, "verdict": v, "supporting_source_idx": [0], "note": "n"} for i, v in enumerate(self.v)],
                "scores": {k_: 90 for k_ in verifier.LENSES}, "flags": [], "new_fact_checks": [], "repeated_fraction": None}


HTML = ("<p>The Nepali film festival opened in Dallas on Saturday.</p><p>About 1,200 people attended the event.</p>"
        "<p>Tickets cost 25 dollars.</p><p>Organisers said it was the biggest festival in the country.</p>"
        "<p>Ram Bahadur Thapa opened it.</p>")
CLAIMS = ["Festival opened in Dallas on Saturday", "About 1,200 people attended the event", "Tickets cost 25 dollars",
          "Organisers said it was the biggest festival in the country", "Ram Bahadur Thapa opened it"]


def _orig_topic(tmp_path):
    b, t = _topic(tmp_path, "original")
    return dict(t, sources=[briefmod.notes_source(b)], independent_groups=1)


def test_original_verify_removes_unsupported_sentence(tmp_path):
    topic = _orig_topic(tmp_path)
    draft = _draft(HTML, CLAIMS)
    llm = VLLM(["supported", "supported", "supported", "unsupported", "supported"])
    v = verifier.verify_article(llm, cfg(), topic, draft)
    assert "biggest festival" not in draft["html"] and len(draft["claims"]) == 4
    assert v["removed_unsupported"] and v["claims_verified"] is True
    assert "ORIGINAL STORY MODE" in llm.system


def test_original_verify_fails_when_key_claims_unsupported(tmp_path):
    topic = _orig_topic(tmp_path)
    draft = _draft(HTML, CLAIMS)
    v = verifier.verify_article(VLLM(["supported", "unsupported", "unsupported", "unsupported", "supported"]), cfg(), topic, draft)
    assert v["claims_verified"] is False and draft["html"] == HTML


# ---- figures, sanitizer, footer ------------------------------------------------------------------------------------------

CDN = "https://d2f5kzshaq1nf6.cloudfront.net"
U1, U2 = "11111111-2222-3333-4444-555555555555", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def test_embed_figures_and_bleach_allow_only_our_cdn():
    c = cfg()
    figs = [{"src": f"{CDN}/media/u/{U1}/card.webp", "caption": "Festival crowd one", "credit": ""},
            {"src": f"{CDN}/media/u/{U2}/card.webp", "caption": "Opening night", "credit": "Sita Rai"}]
    html = publisher.build_content("<p>Opening night crowd.</p><p>Second.</p>", [], original=True, figures=figs,
                                   hosts=publisher.cdn_hosts(c), brief_links=[])
    assert html.count("<figure") == 2 and 'class="pmst-photo"' in html
    assert "Festival crowd one — Photo: PMST US-Nepal" in html and "Opening night — Photo: Sita Rai" in html
    evil = ('<p>x</p><img src="https://evil.example/a.png"><img src="http://d2f5kzshaq1nf6.cloudfront.net/media/u/%s/card.webp">'
            '<figure class="x"><img src="%s/media/u/%s/card.webp" onerror="x()"></figure>' % (U1, CDN, U1))
    out = publisher.sanitize_html(evil, publisher.cdn_hosts(c))
    assert "evil.example" not in out and "http://d2f5" not in out and "onerror" not in out and "<figure" not in out
    assert publisher.figures_check(html, publisher.cdn_hosts(c)) is None
    assert publisher.figures_check('<figure class="pmst-photo"><img src="https://x.com/a.webp" alt="a"></figure>',
                                   publisher.cdn_hosts(c))


def test_original_footer_shape_and_gate_differences(tmp_path):
    c = cfg()
    line = publisher.sources_line([("https://example.org/post", "Example")], "Photos: PMST US-Nepal", original=True)
    assert "Source: PMST US-Nepal reporting" in line and "Photos: PMST US-Nepal" in line
    allow = sg.build_allowlist(c)
    ok = publisher.footer_check(c, "<p>x</p>" + line, allow, 2, {"figures": [1]}, "original", ["https://example.org/post"])
    assert ok is None
    assert publisher.footer_check(c, "<p>x</p>" + line, allow, 2, None, "original", [])   # link not from the brief
    assert "only allowed for original" in publisher.footer_check(c, "<p>x</p>" + line, allow, 2, None, None, None)
    plain = publisher.sources_line([("https://reuters.com/a", "Reuters")])
    assert publisher.footer_check(c, "<p>x</p>" + plain, allow, 2, None, "original", [])   # needs the original lead


def test_original_gate_needs_no_allowlisted_sources(tmp_path):
    b, t = _topic(tmp_path, "original")
    topic = dict(t, sources=[briefmod.notes_source(b)], independent_groups=1)
    draft = _draft("<p>The Nepali film festival opened in Dallas on Saturday. About 1,200 people attended.</p>",
                   ["Festival opened"])
    art = {"topic": topic, "draft": draft, "verification": {"quality_score": 90, "claims_verified": True, "flags": []}}
    c = cfg()
    payload = publisher.build_payload(c, art, {}, "pending")
    assert "Source: PMST US-Nepal reporting" in payload["content"]
    assert publisher.gate_check(c, art, {topic["topic"]: {"verdict": "NEW"}}, payload, sg.build_allowlist(c), {}) is None
    research = dict(topic, brief=dict(topic["brief"], basis="research"))   # same data as research: gate refuses
    art2 = dict(art, topic=research)
    p2 = publisher.build_payload(c, art2, {}, "pending")
    assert publisher.gate_check(c, art2, {topic["topic"]: {"verdict": "NEW"}}, p2, sg.build_allowlist(c), {})


# ---- media: brief images --------------------------------------------------------------------------------------------------

def test_media_brief_images_featured_and_figures(tmp_path):
    b, t = _topic(tmp_path, "original")
    topic = dict(t, sources=[briefmod.notes_source(b)])
    art = {"topic": topic, "draft": {"title": "T"}}
    r = media.process_article(cfg(), art, None, True, root=tmp_path)
    assert r["image_source"] == "brief" and len(r["figures"]) == 1 and r["figures"][0]["src"].endswith("/card.webp")
    assert r["image_credit"] == "Photos: PMST US-Nepal"


# ---- core facts --------------------------------------------------------------------------------------------------------------

def test_extract_facts_latin_devanagari_places_numbers_quotes_times():
    f = cf.extract_facts('KP Sharma Oli said in Kathmandu and काठमाडौं that 1,000 people paid Rs 5 million. '
                         '"We will build it now" at 7:00 pm NPT, and at ५ बजे. Score 3-1. Katmandu.')
    assert "KP Sharma Oli" in f["names"] and f["locations"] == ["Kathmandu"]
    assert {n["value"] for n in f["numbers"]} >= {"1000", "5000000", "3", "1"}
    assert f["quotes"] == ["We will build it now"]
    assert [(t["h"], t["zone"]) for t in f["times"]][0] == (19, "NPT") and any(t["ambig"] for t in f["times"])
    assert "प्रधानमन्त्री" and cf.extract_names("प्रधानमन्त्री पुष्पकमल दाहाल ले भने")[0].startswith("पुष्पकमल")
    assert cf.extract_numbers("sixty-six people and 66 more") and {n["value"] for n in cf.extract_numbers("sixty-six")} == {"66"}


def test_time_conversion_dst_edges():
    assert cf.format_pair(19, 0, "NPT", date(2026, 3, 5)) == "7:00 pm NPT (8:15 am ET)"    # EST
    assert cf.format_pair(19, 0, "NPT", date(2026, 3, 20)) == "7:00 pm NPT (9:15 am ET)"   # EDT (starts 8 March)
    assert cf.format_pair(19, 0, "NPT", date(2026, 10, 30)) == "7:00 pm NPT (9:15 am ET)"
    assert cf.format_pair(19, 0, "NPT", date(2026, 11, 2)) == "7:00 pm NPT (8:15 am ET)"   # EST again (ends 1 Nov)
    assert cf.convert_time(9, 15, "ET", "NPT", date(2026, 3, 20)) == (19, 0, 0)


def test_facts_table_has_source_spellings_and_converted_times():
    src = [{"text": "Ram Bahadur Thapa spoke in Kathmandu at 7:00 pm NPT on 2026-03-20; 1,200 attended.", "date": "2026-03-20"}]
    t = cf.facts_table(src)
    assert "Ram Bahadur Thapa" in t and "Kathmandu" in t and "1,200" in t and "7:00 pm NPT (9:15 am ET)" in t


SRC = [{"text": "Ram Bahadur Thapa spoke in Kathmandu at 7:00 pm NPT on 2026-03-20. 66 people attended. "
                "\"We will win the cup\" he said.", "date": "2026-03-20", "publisher": "Kathmandu Post"}]


def _facts(html, **kw):
    return cf.check_fields({"content": html}, cf.corpus_for_sources(SRC), include_dates=False)


def test_facts_pass_and_formatting_variants():
    assert _facts("<p>Ram Bahadur Thapa spoke in Kathmandu at 7:00 pm NPT (9:15 am ET). Sixty-six people came. "
                  "&ldquo;We will win the  cup&rdquo;, he said.</p>") == []


@pytest.mark.parametrize("html,kind,sev", [
    ("<p>Ram Bahadur Thapa spoke. 67 people came.</p>", "number", "refuse"),
    ("<p>Ram Bahadur Thapa spoke in Lalitpur.</p>", "place", "refuse"),
    ('<p>Ram Bahadur Thapa said "We will win the trophy".</p>', "quote", "refuse"),
    ("<p>Ram Bahadur Thapaa spoke.</p>", "name", "variant"),
    ("<p>Hari Prasad Sharma spoke.</p>", "name", "refuse"),
    ("<p>Ram Bahadur Thapa spoke at 9:00 am ET.</p>", "time", "refuse"),
])
def test_facts_findings(html, kind, sev):
    got = _facts(html)
    assert any(f["kind"] == kind and f["severity"] == sev for f in got), got


def test_gate_refuses_facts_and_variant_is_fixable_value():
    f = [x for x in _facts("<p>Ram Bahadur Thapaa spoke.</p>") if x["kind"] == "name"][0]
    assert f["expected"] == "Ram Bahadur Thapa" and tr.rv.fact_fixable(f)
    reason = cf.refusal_reason(_facts("<p>Ram Bahadur Thapa spoke. 67 people came.</p>"))
    assert reason.startswith("facts:") and "67" in reason
    t = [x for x in _facts("<p>Ram Bahadur Thapa spoke at 9:00 am ET.</p>") if x["kind"] == "time"][0]
    assert t["expected"] == "9:15 am ET"


def test_publish_gate_refuses_unsourced_place_in_draft():
    c = cfg()
    topic = {"topic": "T", "category": "nepal-news", "focus_keyword": "k", "independent_groups": 2,
             "sources": [{"publisher": "Reuters", "title": "A", "url": "https://reuters.com/a", "domain": "reuters.com",
                          "date": None, "text": "The quake hit Kathmandu."},
                         {"publisher": "BBC", "title": "B", "url": "https://bbc.com/b", "domain": "bbc.com", "date": None,
                          "text": "Kathmandu quake."}]}
    art = {"topic": topic, "draft": {"title": "Kathmandu quake news", "excerpt": "The quake hit Pokhara.", "html":
                                    "<p>The Kathmandu quake was strong.</p>", "problems": [], "seo": dict(GOOD_SEO),
                                    "tags": list(GOOD_SEO["keywords"])},
           "verification": {"quality_score": 99, "claims_verified": True, "flags": []}}
    p = publisher.build_payload(c, art, {}, "pending")
    why = publisher.gate_check(c, art, {"T": {"verdict": "NEW"}}, p, sg.build_allowlist(c), {})
    assert why.startswith("facts:") and "Pokhara" in why


def test_verifier_autofixes_variant_and_records_findings():
    topic = {"topic": "T", "focus_keyword": "k", "category": "x", "sources": [dict(SRC[0], url="https://a.com/x", domain="a.com")]}
    draft = {"title": "Ram Bahadur Thapaa speaks", "html": "<p>Ram Bahadur Thapaa spoke in Kathmandu.</p>",
             "claims": [{"text": "Ram Bahadur Thapa spoke", "source_idx": 0}], "problems": [], "seo": {}}
    v = verifier.verify_article(VLLM(["supported"]), cfg(), topic, draft)
    assert "Thapaa" not in draft["html"] and "Thapaa" not in draft["title"]
    assert any(f["kind"] == "name" and f.get("status") == "fixed" for f in v["fact_findings"])


# ---- reviewer ------------------------------------------------------------------------------------------------------------------

def _orig_post(tmp_path, html=None, **art_over):
    make_brief(tmp_path, links=[])
    b = briefmod.load_brief(tmp_path, BID)
    hist = tmp_path / "runs" / "content_history.json"
    hist.parent.mkdir(parents=True, exist_ok=True)
    hist.write_text(json.dumps([{"external_id": "x", "slug": "quake-b1", "title": "t", "dry_run": False, "posted_at": tr.ago(1.5),
                                 "claims": ["The Nepali film festival opened in Dallas on Saturday.",
                                            "About 1,200 people attended the event."],
                                 "unclaimed": [], "verification_flags": [], "basis": "original", "brief_id": BID,
                                 "brief_hash": b["_hash"], "notes_hash": b["_notes_hash"]}]), encoding="utf-8")
    foot = publisher.sources_line([], "Photos: PMST US-Nepal", original=True)
    body = html or ("<p>The Nepali film festival opened in Dallas on Saturday.</p><p>About 1,200 people attended the event.</p>")
    kw = dict(seoTitle=SEO["title"], seoDescription=SEO["description"], seoFocusKeyword=SEO["focus_keyword"],
              tags=SEO["keywords"])
    kw.update(art_over)
    return tr.bot_article(content=body + foot, title="Nepali film festival opens in Dallas",
                          excerpt="The Nepali film festival opened in Dallas.", category="entertainment", **kw)


def _claims(*verdicts):
    sents = ["The Nepali film festival opened in Dallas on Saturday.", "About 1,200 people attended the event."]
    return {"claims": [{"sentence": s, "verdict": v, "supporting_source_idx": [0], "note": ""} for s, v in zip(sents, verdicts)],
            "topic_class": "none", "flags": []}


def _review(tmp_path, art, claims):
    c = tr.cfgmod.load_config(None, {})
    c["review"]["min_age_minutes"] = 0
    env, api = tr.make_env(c, tmp_path, [art], tr.FakeLLM(review_bot_claims=claims, judge_freshness={}), enforce=True)
    return tr.rv.review_article(env, "b1"), api


def test_reviewer_publishes_original_post_matching_notes(tmp_path):
    art = _orig_post(tmp_path)
    rep, api = _review(tmp_path, art, _claims("supported", "supported"))
    assert rep.get("basis") == "original" and rep["decision"] in ("publish", "fix_then_publish"), rep["decision_reason"]


def test_reviewer_removes_unbriefed_and_extra_figures_before_publishing(tmp_path):
    def figure(number, caption=None):
        photo = {"caption": f"Festival crowd {number}", "credit": ""}
        url = f"https://example.org/photo-{number}.webp"
        caption = publisher.credit_caption(photo) if caption is None else caption
        return (f'<figure class="pmst-photo"><img src="{url}" alt="{photo["caption"]}">'
                f"<figcaption>{caption}</figcaption></figure>")

    keep = figure(2)
    bad = figure(1, "Attack occurred on 2099-01-01.")
    extra = figure(1)
    body = "<p>The Nepali film festival opened in Dallas on Saturday.</p><p>About 1,200 people attended the event.</p>"
    art = _orig_post(tmp_path, body + bad + keep + extra, imageKey="media/u/cover")

    def claims(prompt):
        assert "Festival crowd 2" in prompt
        assert "Festival crowd 1" not in prompt
        assert "2099-01-01" not in prompt
        return _claims("supported", "supported")

    rep, api = _review(tmp_path, art, claims)
    assert rep["published"], rep["decision_reason"]
    assert len(api.ops("PUT")) == 1
    assert api.arts["b1"]["content"].count("<figure") == 1
    assert "Festival crowd 2" in api.arts["b1"]["content"]
    assert api.ops("PATCH")[0][3] == rep["review_hash_after_fix"]


def test_reviewer_publishes_original_when_brief_photo_file_is_missing(tmp_path):
    art = _orig_post(tmp_path)
    (tmp_path / "briefs" / BID / "images" / "img1.jpg").unlink()
    rep, _ = _review(tmp_path, art, _claims("supported", "supported"))
    assert rep["published"], rep["decision_reason"]
    assert any("img1.jpg missing" in note for note in rep["image_notes"])


def test_reviewer_holds_original_when_brief_changed_or_claim_contradicted(tmp_path):
    art = _orig_post(tmp_path)
    d = tmp_path / "briefs" / BID
    b = json.loads((d / "brief.json").read_text())
    b["details"] += " Extra text added later."
    (d / "brief.json").write_text(json.dumps(b))
    rep, _ = _review(tmp_path, art, _claims("supported", "supported"))
    assert rep["decision"] == "hold" and "brief_record" in rep["decision_reason"]
    art2 = _orig_post(tmp_path)
    rep, api = _review(tmp_path, art2, _claims("supported", "contradicted"))
    assert rep["decision"] == "hold" and not api.ops("PATCH")


def test_reviewer_publishes_original_with_foreign_image_and_note(tmp_path):
    art = _orig_post(tmp_path, html='<p>The Nepali film festival opened in Dallas on Saturday.</p>'
                                    '<figure class="pmst-photo"><img src="https://evil.example/a.webp" alt="x"></figure>')
    rep, _ = _review(tmp_path, art, _claims("supported"))
    assert rep["published"], rep["decision_reason"]
    assert any("image not served from our media CDN" in note for note in rep["image_notes"])


def test_reviewer_fixes_bot_name_variant_and_holds_unfixable_fact(tmp_path):
    art = _orig_post(tmp_path, html="<p>Ram Bahadur Thapaa opened the Nepali film festival in Dallas on Saturday.</p>"
                                    "<p>About 1,200 people attended the event.</p>")
    rep, api = _review(tmp_path, art, {"claims": [{"sentence": "Ram Bahadur Thapaa opened the Nepali film festival in Dallas "
                                                   "on Saturday.", "verdict": "supported", "supporting_source_idx": [0], "note": ""},
                                                  {"sentence": "About 1,200 people attended the event.", "verdict": "supported",
                                                   "supporting_source_idx": [0], "note": ""}], "topic_class": "none", "flags": []})
    assert rep["decision"] == "fix_then_publish", rep["decision_reason"]
    assert "Ram Bahadur Thapa opened" in api.ops("PUT")[0][2]["content"] and "Thapaa" not in api.ops("PUT")[0][2]["content"]
    art2 = _orig_post(tmp_path, html="<p>The Nepali film festival opened in Dallas on Saturday.</p>"
                                     "<p>About 9,999 people attended the event.</p>")
    rep, api = _review(tmp_path, art2, _claims("supported", "supported"))
    assert rep["decision"] == "hold" and "facts" in rep["decision_reason"] and not api.ops("PUT")


def test_reviewer_flags_user_post_with_plain_english_fact_finding(tmp_path):
    c = tr.cfgmod.load_config(None, {})
    gates = [tr.rv.gate("facts", False, "x")]
    model = {"fact_findings": [{"kind": "name", "severity": "variant", "found": "Ram Thapaa", "expected": "Ram Thapa",
                                "message": "m"}]}
    assert tr.rv.flag_reasons(gates, model) == [
        'the name "Ram Thapaa" looks different from the sources, which write "Ram Thapa"; please check the spelling']
    assert "facts" in tr.rv.FLAGGABLE and c


# ---- counts -------------------------------------------------------------------------------------------------------------------

def test_parse_counts_valid():
    r = runmod.parse_counts("entertainment=2,nepal-news=1,sports=3", max_posts=4)
    assert r["counts"] == {"entertainment": 2, "nepal-news": 1, "sports": 3} and r["cap"] == 4


@pytest.mark.parametrize("bad", ["", "sports", "sports=0", "sports=6", "sports=x", "politics=1", "sports=1,sports=2",
                                 "sports=1,", "sports=5,nepal-news=5,entertainment=5,sports=1", "sports=-1", "sports=1.5"])
def test_parse_counts_invalid(bad):
    with pytest.raises(ValueError):
        runmod.parse_counts(bad)


def test_counts_total_limit_is_15():
    assert sum(runmod.parse_counts("sports=5,nepal-news=5,entertainment=5")["counts"].values()) == 15


def test_legacy_flags_convert_to_counts():
    r = runmod.request_from_legacy("sports,nepal-news", 2, None)
    assert r["counts"] == {"sports": 2, "nepal-news": 2} and r["cap"] == 4


def test_counts_exclusive_exit_2():
    for argv in (["--counts", "sports=1", "--categories", "sports"], ["--counts", "sports=1", "--per-category", "2"],
                 ["--counts", "bogus=1"], ["--counts", "sports=9"]):
        with pytest.raises(SystemExit) as e:
            runmod.main(argv)
        assert e.value.code == 2


def test_category_limits_drive_gather_and_publish_caps(tmp_path):
    c = cfg(category_counts={"sports": 1, "entertainment": 2}, categories=["sports", "entertainment"],
            max_articles_per_run=3)
    assert cfgmod.category_limits(c) == {"sports": 1, "entertainment": 2}
    assert cfgmod.category_limits(cfg(categories=["sports"], per_category=2)) == {"sports": 2}
    assert cfgmod.category_limits(cfg()) is None
    ctx = RunContext("c", c, tmp_path)
    topics = [{"topic": f"S{i}", "search_query": "q", "category": "sports", "focus_keyword": "k", "tags": []} for i in range(3)]
    topics += [{"topic": f"E{i}", "search_query": "q", "category": "entertainment", "focus_keyword": "k", "tags": []}
               for i in range(3)]
    ctx.write("scout", {"topics": topics})
    orig = sg.gather_topic
    sg.gather_topic = lambda t, *a, **k: dict(t, sources=[{"url": "https://a.com/" + t["topic"], "domain": "a.com"}])
    try:
        out = sg.run(ctx)
    finally:
        sg.gather_topic = orig
    cats = [t["category"] for t in out["topics"]]
    assert cats.count("sports") == 2 and cats.count("entertainment") == 3          # N + 1: one spare per category


def test_summary_has_requested_counts_and_per_category(tmp_path):
    ctx = RunContext("s", cfg(), tmp_path)
    ctx.write("gather", {"topics": [{"topic": "A", "category": "sports"}]})
    ctx.write("write", {"articles": [{"topic": {"topic": "A"}, "draft": {}}], "refused": []})
    ctx.write("publish", {"results": [{"topic": "A", "result": "posted", "id": 1, "slug": "a", "status": "pending"}]})

    class L:
        spent = 0.0
    req = runmod.parse_counts("sports=1,entertainment=2")
    runmod.write_summary(ctx, L(), 0, "local", [], req)
    doc = json.loads((ctx.run_dir / "summary.json").read_text())
    assert doc["requested"]["counts"] == {"sports": 1, "entertainment": 2}
    assert doc["per_category_counts"]["sports"] == {"written": 1, "posted": 1, "refused": 0}
    assert doc["per_category_counts"]["entertainment"] == {"written": 0, "posted": 0, "refused": 0}


# ---- risk-review regressions -----------------------------------------------------------------------------------------------

def _names(src_text, draft_html):
    c = cf.Corpus([src_text])
    return [f for f in cf.check_fields({"content": draft_html}, c, include_dates=False) if f["kind"] == "name"]


@pytest.mark.parametrize("src,draft", [("Bidya Devi Bhandari met aides.", "Bidya Devi Bhattarai met aides."),
                                       ("Ram Kumar Roy spoke.", "Ram Kumar Rai spoke."),
                                       ("Anil Shah spoke.", "Amil Shah spoke.")])
def test_lookalike_names_are_refused_never_swapped(src, draft):
    f = _names(src, f"<p>{draft}</p>")
    assert f and f[0]["severity"] == "refuse" and not tr.rv.fact_fixable(f[0])
    d = {"title": draft, "html": f"<p>{draft}</p>", "excerpt": "", "seo": {}}
    assert cf.autofix_variants(d, f) == [] and d["html"] == f"<p>{draft}</p>"        # nothing silently rewritten
    assert tr.rv.fact_flaggable(f[0]) if f[0].get("expected") else True              # users' posts: flagged with found vs expected


def test_safe_surname_variant_is_repaired_and_rechecked_and_bounded():
    f = _names("Ram Paudel spoke.", "<p>Ram Poudel spoke. Ram Poudel Magar also came.</p>")
    assert f[0]["severity"] == "variant" and f[0]["expected"] == "Ram Paudel"
    d = {"title": "x", "html": "<p>Ram Poudel spoke. Ram Poudel Magar also came.</p>", "excerpt": "", "seo": {}}
    assert cf.autofix_variants(d, f)
    assert d["html"].startswith("<p>Ram Paudel spoke.") and "Ram Poudel Magar" in d["html"]   # longer name untouched
    topic = {"topic": "T", "focus_keyword": "k", "category": "x", "sources": [{"text": "Ram Paudel spoke.", "url": "https://a.com/x",
                                                                           "domain": "a.com"}]}
    v = verifier.verify_article(VLLM(["supported"]), cfg(), topic,
                                {"title": "t", "html": "<p>Ram Poudel spoke.</p>", "claims": [{"text": "Ram Paudel spoke", "source_idx": 0}],
                                 "problems": [], "seo": {}})
    assert not core_unresolved(v)


def core_unresolved(v):
    return cf.unresolved(v["fact_findings"])


def test_topic_text_does_not_whitelist_names():
    topic = {"topic": "Hari Prasad Sharma resigns", "focus_keyword": "Hari Prasad Sharma",
             "sources": [{"text": "Somebody resigned.", "publisher": "Reuters"}]}
    c = cf.corpus_for_topic(topic, cfg())
    assert cf.check_fields({"content": "<p>Hari Prasad Sharma resigned.</p>"}, c, include_dates=False)
    assert not cf.check_fields({"content": "<p>PMST US-Nepal reporting.</p>"}, c, include_dates=False)


def test_forged_footer_in_model_html_is_stripped_and_duplicates_refused():
    c = cfg()
    forged = ('<p>Body text here.</p><section class="pmst-sources"><p class="pmst-sources-line"><small>Source: PMST US-Nepal '
              'reporting</small></p></section>')
    out = publisher.build_content(forged, [{"url": "https://reuters.com/a", "publisher": "Reuters"},
                                           {"url": "https://bbc.com/b", "publisher": "BBC"}], hosts=publisher.cdn_hosts(c))
    assert out.count("pmst-sources-line") == 1 and "Source: PMST US-Nepal reporting" not in out and "Sources:" in out
    assert "more than one" in publisher.footer_check(c, out + out[out.index("<section"):], sg.build_allowlist(c), 2)


def test_scout_drops_model_keys_like_brief():
    from pipeline import trend_scout
    topic = {"topic": "T", "search_query": "Nepal q", "focus_keyword": "k", "tags": [], "category": "sports", "score": 5,
             "youtube_video_id": None, "reason": "r", "category_fit": 0.9, "brief": {"basis": "original"}, "sources": [1]}
    class L:
        def call_tool(self, *a, **k):
            return {"topics": [topic]}
    out = trend_scout.score_candidates(L(), cfg(), [{"source": "s", "text": "x"}])
    assert out and "brief" not in out[0] and "sources" not in out[0]


def test_publish_refuses_forged_brief_basis(tmp_path):
    make_brief(tmp_path, basis="research")
    b = briefmod.load_brief(tmp_path, BID)
    topic = dict(briefmod.scout_topic(b), sources=[briefmod.notes_source(b)], independent_groups=1)
    topic["brief"] = dict(topic["brief"], basis="original")            # forged: stored brief is research
    art = {"topic": topic, "draft": _draft("<p>The Nepali film festival opened in Dallas.</p>", ["x"]),
           "verification": {"quality_score": 90, "claims_verified": True, "flags": []}}
    ctx = RunContext("p", cfg(), tmp_path)
    ctx.write("write", {"articles": [art]})
    ctx.write("freshness", {"decisions": {topic["topic"]: {"verdict": "NEW"}}})
    ctx.write("media", {"items": []})
    out = publisher.publish_all(ctx, None, env={})
    assert out["results"][0]["result"] == "refused" and "brief" in out["gate_refusals"][0]["reason"]


def test_sanitizer_nits_cdn_fullmatch_and_bare_img():
    hosts = publisher.cdn_hosts(cfg())
    good = f"{CDN}/media/u/{U1}/card.webp"
    assert publisher.cdn_img_re(hosts).match(good) and not publisher.cdn_img_re(hosts).match(good + "\n")
    out = publisher.sanitize_html(f'<p>x</p><img src="{good}" alt="a"><div><img src="{good}" alt="a"></div>', hosts)
    assert "<img" not in out
    keep = publisher.sanitize_html(f'<figure class="pmst-photo"><img src="{good}" alt="a"><figcaption>c</figcaption></figure>', hosts)
    assert "<img" in keep


def test_reviewer_original_footer_with_non_allowlisted_link_is_held(tmp_path):
    art = _orig_post(tmp_path)
    d = tmp_path / "briefs" / BID
    b = json.loads((d / "brief.json").read_text())
    b["links"] = ["https://example.org/post"]
    (d / "brief.json").write_text(json.dumps(b))
    hist = tmp_path / "runs" / "content_history.json"
    h = json.loads(hist.read_text())
    nb = briefmod.load_brief(tmp_path, BID)
    h[0].update(brief_hash=nb["_hash"], notes_hash=nb["_notes_hash"])
    hist.write_text(json.dumps(h))
    art["content"] = art["content"].replace("Source: PMST US-Nepal reporting", 'Source: PMST US-Nepal reporting · <a href="https://example.org/post">Example</a>')
    rep, api = _review(tmp_path, art, _claims("supported", "supported"))
    assert rep["decision"] == "hold" and "original_footer" in rep["decision_reason"] and not api.ops("PATCH")


def test_brief_photo_exif_orientation_applied(tmp_path, monkeypatch):
    d = make_brief(tmp_path, n_images=1)
    im = Image.new("RGB", (600, 400), (10, 20, 30))
    ex = im.getexif()
    ex[0x0112] = 6
    im.save(d / "images" / "img1.jpg", exif=ex)
    b = briefmod.load_brief(tmp_path, BID)
    seen = {}
    real = media.prepare_upload
    monkeypatch.setattr(media, "prepare_upload", lambda img, *a, **k: (seen.setdefault("size", img.size), real(img, *a, **k))[1])
    media.process_brief_images(cfg(), {}, b, None, True, None, None, None, None, {})
    assert seen["size"] == (400, 600)


@pytest.mark.parametrize("src,draft", [("Ram Paudel", "Ram Poudel"), ("Ram Thapa Magar", "Ram Thapa Magar"),
                                       ("Hari Gurung", "Hari Gurang"), ("Sita Pokharel", "Sita Pokhrel"),
                                       ("Maya Thapa", "Maya Thappa")])
def test_skeleton_matching_surname_is_repaired(src, draft):
    c = cf.Corpus([f"{src} spoke."])
    got = cf.match_name(draft, c)
    assert got[0] in ("exact", "variant")
    if got[0] == "variant":
        assert got[1] == src


@pytest.mark.parametrize("src,draft", [("Ram Dahal", "Ram Dhakal"), ("Sita Hamal", "Sita Kamal"), ("Ram Rai", "Ram Roy"),
                                       ("Ram Shah", "Ram Sah"), ("Bidya Devi Bhandari", "Bidya Devi Bhattarai"),
                                       ("Anil Shah", "Amil Shah"), ("Ram Dahal", "Ram Dhahal x")])
def test_consonant_changes_are_similar_not_variant(src, draft):
    assert cf.match_name(draft, cf.Corpus([f"{src} spoke."]))[0] != "variant"


def test_ambiguous_surname_candidates_are_similar():
    c = cf.Corpus(["Prakash Dahal and Prakash Dhakal spoke."])
    verdict, exp = cf.match_name("Prakash Dhahal", c)
    assert verdict == "similar" and "Prakash Dahal" in exp and "Prakash Dhakal" in exp
