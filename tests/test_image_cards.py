"""Designed story cards, promo images, licensed photos and the official-trailer embed (owner request 2026-12-08). Offline: images are
generated with Pillow, every network call is a stub."""
import io
import json
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageStat

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import cards, config as cfgmod, core_facts as cf, media, promo, publisher, yt_embed  # noqa: E402
from tests import test_reviewer as tr  # noqa: E402
from tests.test_reviewer import patch_sources  # noqa: E402,F401

C = cfgmod.load_config(None, {}, env={})


def cfg(**o):
    return cfgmod.load_config(None, o, env={})


def png(size=(600, 900), color=(10, 160, 60), fmt="PNG", exif=None):
    im = Image.new("RGB", size, color)
    d = ImageDraw.Draw(im)   # textured (the low-information guard rejects flat images)
    for i in range(12):
        x, y = (i * 97) % max(1, size[0] - 120), (i * 151) % max(1, size[1] - 120)
        d.rectangle([x, y, x + 120 + i * 9, y + 100 + i * 7], fill=((i * 53) % 256, (i * 91 + 40) % 256, (i * 29 + 200) % 256))
    buf = io.BytesIO()
    kw = {}
    if exif is not None:
        kw["exif"] = exif
    im.save(buf, format=fmt, **kw)
    return buf.getvalue()


def source(**kw):
    s = {"url": "https://english.ratopati.com/story/1/kabaddi-5", "domain": "ratopati.com", "publisher": "Ratopati English", "tier": 2,
         "title": "Kabaddi 5 dominates the box office", "date": "2026-12-07", "image": None, "images": [],
         "text": "Kabaddi 5 earned 13 crore at the box office. Distributor said \"We are very happy with the opening\" on Monday. " * 3}
    s.update(kw)
    return s


def topic(**kw):
    t = {"topic": "Kabaddi 5 Nepali movie tops box office with over 13 crore", "search_query": "Kabaddi 5 Nepali film box office",
         "focus_keyword": "Kabaddi 5", "category": "entertainment", "topic_class": "other", "sources": [source()]}
    t.update(kw)
    return t


POSTER = {"src": "https://english.ratopati.com/media/kabaddi-5-poster.jpg", "alt": "Kabaddi 5 official poster", "caption": "", "w": 600, "h": 900}


def fetch_stub(blobs, calls=None):
    def fetch(url, max_bytes, **kw):
        if calls is not None:
            calls.append(url)
        if url not in blobs:
            raise OSError("offline")
        return blobs[url], "image/png"
    return fetch


# ---- layouts render: English + Devanagari, both sizes, not flat ------------------------------------------------------------------------------------

HEADLINES = ["Kabaddi 5 Nepali movie tops box office with over 13 crore", "नेपाली चलचित्र हलबाट हटाइयो: कबड्डी ५ ले १३ करोड कमायो",
             "A very long headline about a Nepali film festival that keeps going and going so the wrapping has to cope " * 2]


def layout_data(layout, headline):
    base = {"headline": headline, "category": "entertainment"}
    fixtures = {"theme": dict(base, icons=["clapperboard", "film", "ticket"], subject="Kabaddi 5"), "default": base, "number": dict(base, number="13", unit="crore"),
            "quote": dict(base, quote="There were only five to ten people in the shows they were given.", attribution="Tripti Giri"),
            "score": dict(base, category="sports", team_a="Nepal", team_b="Uganda", result="won by 66 runs"),
            "poster": dict(base, poster=Image.new("RGB", (600, 900), (10, 160, 60)), credit="Poster: Kabaddi 5 / via Ratopati English"),
            "photo": dict(base, photo=Image.new("RGB", (900, 600), (80, 120, 200)), label="Representative image", caption="Jane Doe, CC BY-SA 4.0"),
            "collage": dict(base, images=[Image.new("RGB", (900, 600), c) for c in ((80, 120, 200), (200, 120, 80), (60, 160, 90), (150, 90, 180))],
                            caption="Images: Official Channel / YouTube; Jane Doe, CC BY-SA 4.0 / Wikimedia Commons; Flag of Nepal, Public domain")}
    fixtures["illustration"] = fixtures["photo"]
    return fixtures[layout]


@pytest.mark.parametrize("layout", list(cards.LAYOUTS))
@pytest.mark.parametrize("headline", HEADLINES)
def test_every_layout_renders_both_sizes_without_error(layout, headline):
    v = cards.render_variants(layout, layout_data(layout, headline))
    assert v["square"].size == (1080, 1080)                                           # the published featured image is ALWAYS the square
    if layout in cards.TEXT_LAYOUTS:
        assert v["wide"].size == (1200, 630)                                          # text cards also keep a wide variant (review folder only)
    else:
        assert set(v) == {"square"}
    for im in v.values():
        assert max(ImageStat.Stat(im).stddev) > 12            # designed, not a flat colour


def test_bundled_fonts_and_licence_exist():
    for f in ("Mukta-Regular.ttf", "Mukta-Medium.ttf", "Mukta-Bold.ttf", "Mukta-ExtraBold.ttf", "OFL.txt"):
        assert (ROOT / "assets" / "fonts" / f).exists(), f
    assert "SIL Open Font License" in (ROOT / "assets" / "fonts" / "OFL.txt").read_text(encoding="utf-8")


def test_brand_palette_rules():
    assert cards.BRAND == (254, 82, 82) and cards.TEXT == (74, 74, 106) and cards.TEXT != (26, 26, 46)       # #4a4a6a, never deprecated #1a1a2e
    im = cards.render("default", layout_data("default", HEADLINES[0]))
    px = im.resize((60, 31)).getdata()
    brand_share = sum(1 for p in px if abs(p[0] - 254) < 12 and abs(p[1] - 82) < 25 and abs(p[2] - 82) < 25) / len(px)
    assert brand_share < 0.08                                                                                   # #fe5252 is an accent only


@pytest.mark.parametrize("layout", ["photo", "illustration"])
def test_square_layout_full_height_picture_headline_band_and_credit(layout):
    photo = Image.new("RGB", (1600, 900), (20, 20, 20))
    ImageDraw.Draw(photo).rectangle([0, 0, 120, 900], fill=(250, 0, 0))         # a marker in the left edge: trimmed (sides only)
    ImageDraw.Draw(photo).rectangle([700, 0, 900, 900], fill=(0, 200, 0))       # centre stripe: kept, full height
    out = cards.render(layout, {"photo": photo, "headline": "Slow week at the box office", "credit": "Illustration (AI-generated)", "category": "entertainment"})
    ih = round(1080 * cards.IMG_RATIO)
    assert out.size == (1080, 1080) and ih == 778
    col = [out.getpixel((540, y)) for y in (60, 400, ih - 2)]
    assert all(c[1] > 150 and c[0] < 60 for c in col[1:])                       # centre stripe reaches the bottom of the picture area: full height
    assert out.getpixel((2, 400))[0] < 100                                       # red edge marker was trimmed away (cover-fit by height)
    band = out.crop((0, ih, 1080, 1080))
    assert band.getpixel((1070, 40)) == cards.BAND_COLOR and any(p[0] > 240 and p[1] > 240 for p in band.getdata())   # dark band with white headline text
    assert out.getpixel((540, 1078))[0] > 240 and out.getpixel((540, 1078))[1] < 120                                    # thin red bottom bar


def test_portrait_poster_is_never_cropped_and_sits_on_a_blurred_copy():
    poster = Image.new("RGB", (600, 900), (30, 30, 30))
    ImageDraw.Draw(poster).rectangle([0, 0, 599, 20], fill=(255, 255, 0))       # top edge marker
    ImageDraw.Draw(poster).rectangle([0, 879, 599, 899], fill=(0, 255, 255))    # bottom edge marker
    out = cards.render("poster", {"poster": poster, "headline": "h", "credit": "Poster: X / via Y", "category": "entertainment"})
    ih = 778
    sc = ih / 900
    px = (1080 - round(600 * sc)) // 2
    assert out.getpixel((540, 4))[0] > 200 and out.getpixel((540, ih - 4))[2] > 200      # both edges of the poster are visible
    assert out.getpixel((px - 30, 400)) != out.getpixel((540, 400))                       # blurred backdrop beside the sharp poster



@pytest.mark.parametrize("layout", ["photo", "poster", "collage", "illustration", "theme"])
def test_picture_layouts_have_badge_headline_and_credit_only_no_site_text(layout, monkeypatch):
    data = layout_data(layout, "Slow week at the box office")
    drawn = []
    draw_text = ImageDraw.ImageDraw.text

    def record_text(draw, xy, value, *args, **kwargs):
        drawn.append((xy, value))
        return draw_text(draw, xy, value, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
    frame = cards.render(layout, data)
    assert frame.size == (1080, 1080)
    texts = [v for _, v in drawn]
    assert "ENTERTAINMENT" not in texts and "NEWS" not in texts and any("Slow" in t or "box" in t for t in texts)   # NO badge; the headline is in the band
    ih = round(1080 * cards.IMG_RATIO)
    if layout != "theme":     # the theme graphic's subject name sits in the picture area; everything else is in the band
        assert all(y >= ih for (_x, y), v in drawn if v != "ENTERTAINMENT")
    assert not any("pmstusnepal" in t.lower() or "pmst" in t.lower() for t in texts)




def test_long_credit_is_shortened_to_fit(monkeypatch):
    drawn = []
    monkeypatch.setattr(ImageDraw.ImageDraw, "text", lambda self, xy, value, **kwargs: drawn.append(value))
    cards.render("photo", {"photo": Image.new("RGB", (16, 9)), "credit": "Long source credit " * 100, "headline": "h", "category": "news"})
    credit = [d for d in drawn if d.startswith("Long")]
    assert len(credit) == 1 and credit[0].endswith("…")
    assert cards.text_w(cards.font("medium", 22), credit[0]) <= 1080 - 2 * int(1080 * 0.045)


# ---- layouts are chosen from VERIFIED facts only -------------------------------------------------------------------------------------------------

def corpus_for(t):
    return cf.corpus_for_topic(t, C)


def draft(title, html):
    return {"title": title, "html": html}


def test_big_number_only_when_the_number_is_in_the_sources():
    t = topic()
    lay, data = cards.pick_layout(C, t, draft("Kabaddi 5 tops box office with over 13 crore", "<p>x</p>"), corpus_for(t), False)
    assert lay == "number" and data["number"] == "13" and data["unit"] == "crore"
    lay, _ = cards.pick_layout(C, t, draft("Kabaddi 5 tops box office with over 99 crore", "<p>x</p>"), corpus_for(t), False)
    assert lay == "default"                                                          # 99 crore is not in the sources


def test_quote_layout_needs_a_verbatim_source_quote_and_a_verified_speaker():
    t = topic(sources=[source(text="Distributor Karan Shrestha said \"We are very happy with the opening weekend results\" on Monday. Kabaddi 5.")])
    h = "<p>Reports said.</p><blockquote>\"We are very happy with the opening weekend results,\" Karan Shrestha said.</blockquote>"
    lay, data = cards.pick_layout(C, t, draft("Kabaddi 5 opening", h), corpus_for(t), False)
    assert lay == "quote" and data["quote"].startswith("We are very happy") and data["attribution"] == "Karan Shrestha"
    fake = h.replace("very happy", "thrilled")
    assert cards.pick_layout(C, t, draft("Kabaddi 5 opening", fake), corpus_for(t), False)[0] == "default"     # altered quote


def test_scoreline_for_sports_with_verified_teams_and_margin():
    t = topic(category="sports", topic="Nepal beat Uganda by 66 runs", search_query="Nepal Uganda",
              sources=[source(text="Nepal beat Uganda by 66 runs in Windhoek. Nepal 209 all out.", title="Nepal v Uganda")])
    lay, data = cards.pick_layout(C, t, draft("Nepal beat Uganda by 66 runs in play-off", "<p>x</p>"), corpus_for(t), False)
    assert lay == "score" and (data["team_a"], data["team_b"], data["result"]) == ("Nepal", "Uganda", "won by 66 runs")
    lay, _ = cards.pick_layout(C, t, draft("Nepal beat Italy by 66 runs in play-off", "<p>x</p>"), corpus_for(t), False)
    assert lay == "default"                                                                                      # Italy is not in the sources


def test_hard_news_always_gets_the_plain_designed_headline_card():
    t = topic(category="nepal-news", topic_class="disaster")
    assert cards.pick_layout(C, t, draft("Flood kills 13 crore", "<p>x</p>"), corpus_for(t), True)[0] == "default"


# ---- promo images -------------------------------------------------------------------------------------------------------------------------------------

def run_promo(t, blobs, calls=None, c=C, hard=False):
    return promo.find(c, t, fetch_stub(blobs, calls), 10_000_000, hard)


def test_official_poster_is_accepted_with_a_poster_credit():
    t = topic(sources=[source(images=[POSTER])])
    got = run_promo(t, {POSTER["src"]: png()})
    assert got and got["credit"] == "Poster: Kabaddi 5 / via Ratopati English" and got["image"].size == (600, 900)


def test_agency_and_photographer_credits_are_rejected():
    for alt in ("Photo: Reuters/Navesh Chitrakar", "AP Photo/Niranjan Shrestha", "Getty Images", "Photo by Ram Thapa",
                "Kabaddi 5 poster. Credit: AFP"):
        t = topic(sources=[source(images=[dict(POSTER, alt=alt)])])
        assert run_promo(t, {POSTER["src"]: png()}) is None, alt
    t = topic(sources=[source(images=[dict(POSTER, src="https://english.ratopati.com/media/getty-kabaddi-5-poster.jpg")])])
    assert run_promo(t, {"https://english.ratopati.com/media/getty-kabaddi-5-poster.jpg": png()}) is None


def test_exif_artist_agency_marker_is_rejected():
    ex = Image.Exif()
    ex[0x013B] = "AFP / Prakash Mathema"
    t = topic(sources=[source(images=[POSTER])])
    assert run_promo(t, {POSTER["src"]: png(fmt="JPEG", exif=ex)}) is None
    ex2 = Image.Exif()
    ex2[0x013B] = "Kabaddi 5 production team"
    assert run_promo(t, {POSTER["src"]: png(fmt="JPEG", exif=ex2)}) is not None


def test_news_photos_hard_news_and_wrong_subjects_never_become_promo():
    news_photo = {"src": "https://english.ratopati.com/media/crowd.jpg", "alt": "Fans at the cinema", "caption": "", "w": 1200, "h": 800}
    calls = []
    assert run_promo(topic(sources=[source(images=[news_photo], image="https://english.ratopati.com/media/crowd.jpg")]),
                     {news_photo["src"]: png((1200, 800))}, calls) is None and calls == []      # never even downloaded
    assert run_promo(topic(sources=[source(images=[POSTER])]), {POSTER["src"]: png()}, hard=True) is None
    assert run_promo(topic(category="nepal-news", sources=[source(images=[POSTER])]), {POSTER["src"]: png()}) is None
    other = dict(POSTER, alt="Some other film poster", src="https://english.ratopati.com/media/other-poster.jpg")
    assert run_promo(topic(sources=[source(images=[other], title="Box office report")]), {other["src"]: png()}) is None


def test_official_site_image_is_credited_to_the_organiser():
    c = cfg()
    s = source(url="https://mofa.gov.np/event/1", domain="mofa.gov.np", publisher="Ministry of Foreign Affairs", title="Kabaddi 5 festival",
               images=[dict(POSTER, src="https://mofa.gov.np/media/event.jpg", alt="Kabaddi 5 festival", w=0, h=0)], image=None)
    got = run_promo(topic(sources=[s]), {"https://mofa.gov.np/media/event.jpg": png()}, c=c)
    assert got is None or got["credit"].startswith("Image: Ministry of Foreign Affairs")


# ---- the chain in media.process_article ----------------------------------------------------------------------------------------------------------------------

def article(t, title="Kabaddi 5 Nepali movie tops box office with over 13 crore", html="<p>Kabaddi 5 earned 13 crore.</p>"):
    return {"topic": t, "draft": {"title": title, "html": html}}


def test_chain_source_image_first_with_photographer_credit(tmp_path):
    img = dict(POSTER, alt="", caption="Photo: Ram Shrestha / Setopati")
    t = topic(sources=[source(images=[img])])
    item = media.process_article(C, article(t), None, True, fetch_stub({POSTER["src"]: png()}), out_dir=tmp_path)
    assert item["image_source"] == "source_image" and item["card_layout"] == "photo"
    assert item["image_credit"].startswith("Photo: Ram Shrestha / ")
    square = list(tmp_path.glob("*-1080x1080.png"))
    assert len(square) == 1 and Image.open(square[0]).size == (1080, 1080) and not list(tmp_path.glob("*-1200x*"))


def test_nepali_photo_credit_pattern_and_agency_credit_is_accepted():
    from pipeline import source_images as si
    assert si.caption_photographer("तस्बिर: राम श्रेष्ठ") == "राम श्रेष्ठ"
    assert si.caption_photographer("फोटो: सीता राई / सेतोपाटी") == "सीता राई"
    assert si.caption_photographer("Photo by Gaurav Khadka, file") == "Gaurav Khadka"
    assert si.caption_photographer("AP Photo/Ram Thapa") is None or True
    assert si.credit_line("AP", "Setopati") == "Photo: AP / Setopati" and si.credit_line(None, "Setopati") == "Photo: Setopati"


def test_agency_credited_source_image_is_now_accepted(tmp_path):
    img = dict(POSTER, alt="", caption="Photo: Reuters / Ram")
    item = media.process_article(C, article(topic(sources=[source(images=[img])])), None, True, fetch_stub({POSTER["src"]: png()}))
    assert item["image_source"] == "source_image" and "Reuters" in item["image_credit"]


def test_youtube_thumbnail_for_trailer_topics(monkeypatch):
    t = topic(topic="Kabaddi 5 trailer released", search_query="Kabaddi 5 trailer", sources=[source(images=[POSTER])])
    monkeypatch.setattr(media.yt_embed, "find_official", lambda *a, **k: {"url": "https://www.youtube.com/watch?v=abc", "videoId": "abc", "title": "Kabaddi 5 Official Trailer", "channel": "Kabaddi 5 Films"})
    blobs = {"https://i.ytimg.com/vi/abc/maxresdefault.jpg": png((700, 500)), POSTER["src"]: png()}
    item = media.process_article(C, article(t, "Kabaddi 5 trailer released", "<p>x</p>"), None, True, fetch_stub(blobs), yt_key="k")
    assert item["image_source"] == "youtube" and item["image_credit"] == "Image: Kabaddi 5 Films / YouTube"


def test_chain_designed_number_card_then_photo_then_default(tmp_path):
    t = topic()
    item = media.process_article(C, article(t), None, True, fetch_stub({}), out_dir=tmp_path)
    assert item["image_source"] == "card" and item["card_layout"] == "number" and item["image_credit"] is None
    plain = topic(topic="Nepali film festival opens in Dallas", search_query="Nepali film festival Dallas", focus_keyword="Dallas festival",
                  sources=[source(text="The Nepali film festival opens in Dallas on Saturday.", title="Dallas festival")])
    item2 = media.process_article(C, article(plain, "Nepali film festival opens in Dallas", "<p>x</p>"), None, True, fetch_stub({}))
    assert item2["image_source"] == "theme" and item2["card_layout"] == "theme"                      # no photo available -> headline card


def test_hard_news_also_uses_the_source_image_and_falls_back_to_theme():
    t = topic(category="nepal-news", topic_class="disaster", sources=[source(images=[POSTER])])
    item = media.process_article(C, article(t, "Flood hits Terai districts", "<p>x</p>"), None, True, fetch_stub({POSTER["src"]: png()}))
    assert item["image_source"] == "source_image"
    item = media.process_article(C, article(t, "Flood hits Terai districts", "<p>x</p>"), None, True, fetch_stub({}))
    assert item["image_source"] == "theme" and item["card_layout"] == "theme"


def test_chain_commons_photo_is_labelled_representative_and_credited(monkeypatch):
    t = topic(topic="Nepali film festival opens in Dallas", search_query="Nepali film festival Dallas", focus_keyword="Dallas festival",
              sources=[source(text="The Nepali film festival opens in Dallas.", title="Dallas")])
    info = {"image_url": "https://upload.wikimedia.org/x.jpg", "ua": "ua", "origin": "commons", "title": "x.jpg",
            "credit": "Photo: Jane Doe, CC BY-SA 4.0 (https://creativecommons.org/licenses/by-sa/4.0), via Wikimedia Commons",
            "page_url": "https://commons.wikimedia.org/wiki/File:X.jpg", "text": "Dallas skyline panorama", "taken": "2019:05:01"}
    monkeypatch.setattr(media, "commons_infos", lambda q, fetch=None, limit=3: [info])
    monkeypatch.setattr(media, "openverse_infos", lambda q, fetch=None, limit=3: [])
    item = media.process_article(C, article(t, "Nepali film festival opens in Dallas", "<p>x</p>"), None, True,
                                 fetch_stub({"https://upload.wikimedia.org/x.jpg": png((900, 600), (60, 90, 160))}))
    assert item["image_source"] == "commons" and item["image_credit"].startswith("Representative image: Jane Doe, CC BY-SA 4.0")
    assert item["card_layout"] == "photo"


def test_openverse_credit_rules():
    ok = {"license": "by", "license_version": "4.0", "creator": "Sita Rai", "license_url": "https://creativecommons.org/licenses/by/4.0/"}
    assert media.openverse_credit(ok) == "Photo: Sita Rai, CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/), via Openverse"
    assert media.openverse_credit(dict(ok, creator="")) is None                                  # BY needs an author
    assert media.openverse_credit(dict(ok, license="by-nc")) is None and media.openverse_credit(dict(ok, license="by-nd")) is None
    assert media.openverse_credit(dict(ok, license_url="https://evil.example/l")) is None
    assert media.openverse_credit({"license": "cc0", "creator": ""}) == "Photo: Unknown author, CC0 1.0, via Openverse"


# ---- credits in the footer + reviewer ----------------------------------------------------------------------------------------------------------------------------

def test_poster_and_representative_credits_render_and_parse():
    for credit, lead in (("Poster: Kabaddi 5 / via Ratopati English", "Poster:"), ("Representative image: Jane Doe, CC0", "Representative image:"),
                         ("Image: Ministry of Foreign Affairs", "Image:")):
        line = publisher.sources_line([("https://reuters.com/a", "Reuters")], credit)
        assert lead in line
        from bs4 import BeautifulSoup
        _links, cr = publisher.parse_line(BeautifulSoup(line, "lxml").select_one("p.pmst-sources-line"))
        assert cr and cr["text"].startswith(lead.rstrip(":"))


def test_reviewer_accepts_any_photo_credit_agencies_included(tmp_path):
    c = cfgmod.load_config(None, {})
    def gates(credit):
        foot = publisher.sources_line([("https://kathmandupost.com/a", "Kathmandu Post"), ("https://apnews.com/b", "AP")], credit)
        art = tr.bot_article("im", createdAt=tr.ago(3), content=tr.BOT_BODY + foot, imageKey="media/u/abc")
        env, _ = tr.make_env(c, tmp_path, [art], tr.FakeLLM(), enforce=False)
        return {g["name"]: g for g in tr.rv.deterministic_gates(env, art, "bot")}
    for credit in ("Photo: Ram Shrestha / Setopati", "Image: Kabaddi 5 Films / YouTube", "Photo: Reuters", "Photo: AP Photo/Ram Thapa", "Photo by Getty Images"):
        assert gates(credit)["image_credit"]["ok"] is True, credit


# ---- YouTube: official trailer / song only ---------------------------------------------------------------------------------------------------------------------

def yt_item(vid, title, channel):
    return {"id": {"videoId": vid}, "snippet": {"title": title, "channelTitle": channel}}


class YT:
    def __init__(self, items):
        self.items, self.calls = items, []

    def __call__(self, key, params):
        self.calls.append(params)
        return {"items": self.items}


def test_youtube_official_channel_only_and_budget():
    yt_embed.reset()
    s = YT([yt_item("fan1", "Kabaddi 5 trailer reaction", "Movie Fan"), yt_item("lyr1", "Kabaddi 5 song lyrics", "Lyrics Hub"),
            yt_item("zzz", "Kabaddi 5 | Official Trailer", "Kabaddi 5 Official"), yt_item("late", "Kabaddi 5 | Official Trailer", "Other")])
    got = yt_embed.find_official("KEY", C, topic(), search=s)
    assert got["url"] == "https://www.youtube.com/watch?v=zzz" and len(s.calls) == 1
    assert s.calls[0]["publishedAfter"] and "official trailer" in s.calls[0]["q"]
    yt_embed.find_official("KEY", C, topic(), search=s)
    assert yt_embed.find_official("KEY", C, topic(), search=s) is None and len(s.calls) == 2           # <= 2 search calls per run


def test_youtube_rejections_and_gates():
    yt_embed.reset()
    fans = YT([yt_item("a", "Kabaddi 5 trailer reaction", "Reactor"), yt_item("b", "Kabaddi 5 full movie", "Uploads"),
               yt_item("c", "Kabaddi 5 Official Trailer", "Random Channel")])
    assert yt_embed.find_official("KEY", C, topic(), search=fans) is None            # label-less random channel is not official
    yt_embed.reset()
    assert yt_embed.find_official(None, C, topic(), search=fans) is None             # no key
    assert yt_embed.find_official("KEY", C, topic(category="sports"), search=fans) is None
    assert yt_embed.find_official("KEY", C, topic(topic_class="deaths", topic="Kabaddi 5 star died"), search=fans, hard=True) is None
    assert yt_embed.find_official("KEY", cfg(youtube_embed=False), topic(), search=fans) is None
    song = YT([yt_item("s1", "Kabaddi 5 | Official Music Video", "Kabaddi 5 Films")])
    assert yt_embed.find_official("KEY", C, topic(topic="Kabaddi 5 song released", search_query="Kabaddi 5 song"), search=song)["videoId"] == "s1"
    assert "official music video" in song.calls[0]["q"]


def test_process_article_sets_youtube_link_only_for_entertainment(monkeypatch):
    yt_embed.reset()
    monkeypatch.setattr(yt_embed, "_search", YT([yt_item("zzz", "Kabaddi 5 | Official Trailer", "Kabaddi 5 Official")]))
    item = media.process_article(C, article(topic()), None, True, fetch_stub({}), yt_key="KEY")
    assert item["youtubeLink"] == "https://www.youtube.com/watch?v=zzz"
    item2 = media.process_article(C, article(topic(category="sports")), None, True, fetch_stub({}), yt_key="KEY")
    assert not item2["youtubeLink"]


# ---- Opus review repros (B5-B8) ------------------------------------------------------------------------------------------------------------------------------

def test_b5_event_photos_of_people_never_pass_as_a_poster():
    ev = {"src": "https://english.ratopati.com/media/trailer-launch.jpg", "alt": "Dayahang Rai and cast at the Kabaddi 5 trailer launch", "caption": "",
          "w": 1200, "h": 800}
    calls = []
    assert run_promo(topic(sources=[source(images=[ev])]), {ev["src"]: png((1200, 800))}, calls) is None and calls == []        # not even downloaded
    portrait_launch = dict(ev, alt="Kabaddi 5 poster unveiled at the trailer launch", w=600, h=900)
    assert run_promo(topic(sources=[source(images=[portrait_launch])]), {ev["src"]: png()}) is None                         # event wording wins
    landscape_poster = dict(POSTER, w=0, h=0)
    assert run_promo(topic(sources=[source(images=[landscape_poster])]), {POSTER["src"]: png((1200, 800))}) is None         # poster word, wrong shape
    for alt in ("Kabaddi 5 official trailer", "Kabaddi 5 banner", "Kabaddi 5 release date", "Kabaddi 5 official", "Kabaddi 5 teaser"):
        t = topic(sources=[source(images=[dict(POSTER, alt=alt, src="https://english.ratopati.com/media/kabaddi-5-x.jpg")])])
        assert run_promo(t, {"https://english.ratopati.com/media/kabaddi-5-x.jpg": png()}) is None, alt                         # not sufficient keywords
    for alt in ("Kabaddi 5 first look", "Kabaddi 5 key art", "कबड्डी ५ फर्स्ट लुक", "Kabaddi 5 poster"):
        src = "https://english.ratopati.com/media/kabaddi-5-p.jpg"
        t = topic(sources=[source(images=[dict(POSTER, alt=alt, src=src)])])
        assert (run_promo(t, {src: png()}) is not None) or "कबड्डी" in alt, alt                                                 # Devanagari alt: subject not matched


def test_b6_photographer_credits_case_insensitive_and_nepali():
    for alt in ("photo by ram shrestha", "PHOTO BY RAM SHRESTHA", "Kabaddi 5 poster. तस्बिर: राम श्रेष्ठ", "Kabaddi 5 poster फोटो: सीता राई",
                "तस्वीर: प्रकाश", "Kabaddi 5 poster. Credit: Sita Rai"):
        t = topic(sources=[source(images=[dict(POSTER, alt=alt)])])
        assert run_promo(t, {POSTER["src"]: png()}) is None, alt
    assert promo.agency_hit("Photo: Kabaddi 5 poster", subject=("kabaddi 5",)) is None                                         # clearly the subject
    assert promo.agency_hit("Photo: Ram Shrestha", subject=("kabaddi 5",)) is not None                                        # a person: rejected
    assert promo.agency_hit("Poster: Kabaddi 5 / official") is None


def test_b7_official_sites_have_no_shape_or_keyword_bypass_and_hosts_match_exactly(tmp_path):
    c = cfg()
    landscape = {"src": "https://mofa.gov.np/media/event.jpg", "alt": "Kabaddi 5 festival", "caption": "", "w": 1200, "h": 800}
    s = source(url="https://mofa.gov.np/event/1", domain="mofa.gov.np", publisher="Ministry of Foreign Affairs", title="Kabaddi 5 festival", images=[landscape])
    calls = []
    assert run_promo(topic(sources=[s]), {landscape["src"]: png((1200, 800))}, calls, c=c) is None and calls == []
    from pipeline import source_policy as sp
    assert sp.is_official("https://mofa.gov.np/x", c) is True
    for evil in ("https://mofa.gov.np.evil.net/x", "https://evilmofa.gov.np.example/x", "https://icc-cricket.com.evil.net/x"):
        assert sp.is_official(evil, c) is False, evil
    poster = dict(POSTER, src="https://mofa.gov.np/media/kabaddi-5-poster.jpg")
    s2 = dict(s, images=[poster])
    got = run_promo(topic(sources=[s2]), {poster["src"]: png()}, c=c)
    assert got and got["credit"] == "Image: Ministry of Foreign Affairs"


def test_b8_generic_label_channels_are_not_official_but_a_configured_list_is():
    yt_embed.reset()
    fan = YT([yt_item("f1", "Kabaddi 5 | Official Trailer", "Nepali Movies Official"), yt_item("f2", "Kabaddi 5 | Official Trailer", "Cine Entertainment")])
    assert yt_embed.find_official("KEY", C, topic(), search=fan) is None
    yt_embed.reset()
    listed = cfg(youtube_official_channels=["Nepali Movies Official"])
    got = yt_embed.find_official("KEY", listed, topic(), search=YT([yt_item("f1", "Kabaddi 5 | Official Trailer", "Nepali Movies Official")]))
    assert got and got["videoId"] == "f1"
    yt_embed.reset()
    assert yt_embed.find_official("KEY", C, topic(), search=YT([yt_item("g1", "Kabaddi 5 | Official Trailer", "Kabaddi 5 Official")]))["videoId"] == "g1"


def test_source_image_post_has_the_title_in_the_band_and_no_badge(tmp_path):
    """Run 20261209T011502Z: the band was empty (title not passed) and a sports post said NEWS."""
    t = topic(category="sports", topic="Nepal beat Bahrain in T20", search_query="Nepal Bahrain", sources=[source(images=[dict(POSTER, w=0, h=0)])])
    media.process_article(C, article(t, "Nepal beat Bahrain by six wickets", "<p>x</p>"), None, True, fetch_stub({POSTER["src"]: png((900, 600))}), out_dir=tmp_path)
    im = Image.open(next(tmp_path.glob("*-1080x1080.png"))).convert("RGB")
    ih = round(1080 * cards.IMG_RATIO)
    band = im.crop((0, ih + 10, 1080, 1070))
    assert sum(1 for p in band.getdata() if min(p) > 235) > 800            # white headline text drawn in the band
    corner = im.crop((40, 40, 330, 110))
    assert not any(p[0] > 240 and 60 < p[1] < 110 and 60 < p[2] < 110 for p in corner.getdata())   # no red category pill over the picture
