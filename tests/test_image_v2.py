"""Image v2 (owner 2026-12-08): poster as-is, collage, shared handouts, no logo/site text, and the reviewer never holding for an image."""
import io
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import cards, config as cfgmod, handout, media, promo  # noqa: E402
from tests import test_reviewer as tr  # noqa: E402
from tests.test_reviewer import patch_sources  # noqa: E402,F401

rv = tr.rv


def jpg(seed=1, size=(800, 600)):
    """A structured image: gradients + shapes keyed by seed (different seeds give clearly different dHashes)."""
    im = Image.new("RGB", size)
    d = ImageDraw.Draw(im)
    for x in range(size[0]):
        d.line([(x, 0), (x, size[1])], fill=((x * seed) % 256, (x * 3 + seed * 40) % 256, 90))
    import random
    rnd = random.Random(seed)
    for _ in range(14):
        x, y = rnd.randrange(0, size[0] - 100), rnd.randrange(0, size[1] - 100)
        d.rectangle([x, y, x + rnd.randrange(40, 300), y + rnd.randrange(40, 300)], fill=tuple(rnd.randrange(256) for _ in range(3)))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def page(domain, img, alt="", caption="", text="", pub=None):
    return {"url": f"https://{domain}/story", "domain": domain, "publisher": pub or domain, "image": img, "images": [],
            "text": text, "tier": 2, "title": "t"}


def run_find(pages, files, hard=False):
    calls = []

    def fetch(url, mx, **k):
        calls.append(url)
        return files[url], "image/jpeg"
    topic = {"topic": "x", "category": "entertainment", "sources": pages}
    return handout.find({"handout_images": True}, topic, fetch, 10_000_000, hard), calls


# ---- shared handouts ----------------------------------------------------------------------------------------------------------------
def test_same_image_on_two_independent_outlets_without_credit_is_allowed():
    a = jpg(1)
    r, _ = run_find([page("setopati.com", "https://setopati.com/a.jpg"), page("onlinekhabar.com", "https://onlinekhabar.com/b.jpg", pub="Onlinekhabar")],
                    {"https://setopati.com/a.jpg": a, "https://onlinekhabar.com/b.jpg": a})
    assert r and r["credit"].startswith("Image: via ") and "onlinekhabar" in r["credit"].lower()


def test_one_agency_caption_rejects_the_image():
    a = jpg(1)
    p2 = page("onlinekhabar.com", "https://onlinekhabar.com/b.jpg")
    p2["images"] = [{"src": "https://onlinekhabar.com/b.jpg", "alt": "", "caption": "AP Photo / someone", "w": 800, "h": 600}]
    p2["image"] = None
    r, _ = run_find([page("setopati.com", "https://setopati.com/a.jpg"), p2], {"https://setopati.com/a.jpg": a, "https://onlinekhabar.com/b.jpg": a})
    assert r is None


def test_nepali_photographer_credit_rejects():
    a = jpg(1)
    p1 = page("setopati.com", "https://setopati.com/a.jpg", text="तस्बिर: राम श्रेष्ठ")
    r, _ = run_find([p1, page("onlinekhabar.com", "https://onlinekhabar.com/b.jpg")], {"https://setopati.com/a.jpg": a, "https://onlinekhabar.com/b.jpg": a})
    assert r is None


def test_different_photos_are_not_matched():
    r, _ = run_find([page("setopati.com", "https://setopati.com/a.jpg"), page("onlinekhabar.com", "https://onlinekhabar.com/b.jpg")],
                    {"https://setopati.com/a.jpg": jpg(1), "https://onlinekhabar.com/b.jpg": jpg(5)})
    assert r is None


def test_one_outlet_only_is_not_enough_and_hard_news_never():
    a = jpg(1)
    r, _ = run_find([page("setopati.com", "https://setopati.com/a.jpg")], {"https://setopati.com/a.jpg": a})
    assert r is None
    r, _ = run_find([page("setopati.com", "https://setopati.com/a.jpg"), page("onlinekhabar.com", "https://onlinekhabar.com/b.jpg")],
                    {"https://setopati.com/a.jpg": a, "https://onlinekhabar.com/b.jpg": a}, hard=True)
    assert r is None


def test_handout_fetch_budget():
    a = jpg(1)
    pages = [page(f"site{i}.com", f"https://site{i}.com/{i}.jpg") for i in range(9)]
    _, calls = run_find(pages, {f"https://site{i}.com/{i}.jpg": jpg(i + 2) for i in range(9)})
    assert len(calls) <= handout.MAX_FETCHES


# ---- layouts: no logo / site text, poster untouched --------------------------------------------------------------------------------
def test_no_site_text_or_logo_source():
    src = (ROOT / "pipeline" / "cards.py").read_text(encoding="utf-8")
    assert "pmstusnepal.com" not in src and "LOGO_PATH" not in src and "wordmark" not in src.lower().replace("no logo / wordmark", "")


def test_tall_poster_uses_blurred_fill_and_preserves_poster_pixels():
    from PIL import ImageChops

    poster = Image.open(io.BytesIO(jpg(2, (600, 900)))).convert("RGB")
    img = cards.poster_card((1080, 1080), {"poster": poster, "headline": "Film release", "credit": "Poster: Film / via Setopati", "category": "entertainment"})
    ih = round(1080 * cards.IMG_RATIO)
    assert img.size == (1080, 1080)
    pw = round(poster.width * ih / poster.height)
    x = (1080 - pw) // 2
    exp = poster.resize((pw, ih), Image.LANCZOS)
    box = (x, 150, x + pw, ih)                                                         # below the category badge
    assert ImageChops.difference(img.crop(box), exp.crop((0, 150, pw, ih))).getbbox() is None     # the poster itself is untouched
    assert img.getpixel((x // 2, ih // 2)) != img.getpixel((x + pw // 2, ih // 2))     # blurred, darkened backdrop beside it


@pytest.mark.parametrize("n", [2, 3, 4])
def test_collage_grids(n):
    imgs = [Image.open(io.BytesIO(jpg(i + 1))).convert("RGB") for i in range(n)]
    out = cards.collage_card((1080, 1080), {"images": imgs, "headline": "Headline here", "category": "sports", "caption": "Images: A; B"})
    assert out.size == (1080, 1080)


def test_layouts_registered():
    assert {"poster", "photo", "collage"} <= set(cards.LAYOUTS)


# ---- reviewer: an image problem never holds a bot post ----------------------------------------------------------------------------
CRED = 'AP</a> · Image: via Setopati, Onlinekhabar</small>'


def foot_with(credit):
    return tr.FOOTER.replace("AP</a></small>", f"AP</a> · {credit}</small>")


@pytest.mark.parametrize("credit", ["Image: via Setopati, Onlinekhabar", "Images: A / YouTube; B, CC BY", "Poster: Film / via Setopati", "Photo: AP Photo",
                                     "Photo: Ram Shrestha / Setopati", "Image: Kabaddi 5 Films / YouTube"])
def test_image_plan_accepts_any_credit_agencies_included(credit):
    assert rv.image_plan({"imageKey": "media/u/1"}, {"image_origin": "source_image"}, "<p>x</p>" + foot_with(credit))["action"] == "none"


def test_image_plan_missing_credit_and_no_image():
    art = {"imageKey": "media/u/1"}
    assert rv.image_plan(art, {"image_origin": "source_image", "image_credit": "Photo: Ram / Setopati"}, "<p>x</p>" + tr.FOOTER)["action"] == "credit"
    assert rv.image_plan(art, None, "<p>x</p>" + tr.FOOTER)["action"] == "none"                    # never a hold / replace reason
    assert rv.image_plan({"imageKey": None}, None, "<p>x</p>" + tr.FOOTER)["action"] == "replace"   # no image: the same chain attaches the source image


def test_set_footer_credit_keeps_the_same_links():
    out = rv.set_footer_credit("<p>x</p>" + tr.FOOTER, "Image: via A, B")
    assert "kathmandupost.com/a" in out and "apnews.com/b" in out and "Image: via A, B" in out and out.count("pmst-sources") >= 1


@pytest.mark.real_images
def test_bot_with_an_agency_credited_image_is_kept_and_published(tmp_path, monkeypatch):
    cfg = cfgmod.load_config(None, {})
    cfg["review"]["min_age_minutes"] = 0
    art = tr.bot_article(imageKey="media/u/old", content=tr.BOT_BODY + foot_with("Photo: AP Photo / Setopati"))
    tr.seed_pipeline(tmp_path, art["slug"])
    env, api = tr.make_env(cfg, tmp_path, [art], tr.bot_llm(*tr.ALL_OK), enforce=True)
    monkeypatch.setattr(rv, "regenerate_image", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not replace")))
    r = rv.review_article(env, "b1")
    assert r["published"] is True, r.get("decision_reason") and api.arts["b1"]["imageKey"] == "media/u/old"


@pytest.mark.real_images
@pytest.mark.parametrize("failure", ["cdn", "upload", "render", "credit"])
def test_bot_publishes_when_replacement_fails(tmp_path, monkeypatch, failure):
    cfg = cfgmod.load_config(None, {})
    cfg["review"]["min_age_minutes"] = 0
    tr.seed_pipeline(tmp_path, "quake-b1")
    env, api = tr.make_env(cfg, tmp_path, [tr.bot_article()], tr.bot_llm(*tr.ALL_OK), enforce=True)
    def regenerate(*args, **kwargs):
        if failure in ("upload", "render"):
            raise RuntimeError(f"{failure} failed")
        return {"imageKey": "media/u/card", "credit": "Photo: Source", "origin": "card",
                "pending": failure == "cdn"}

    monkeypatch.setattr(rv, "regenerate_image", regenerate)
    if failure == "credit":
        monkeypatch.setattr(rv, "set_footer_credit", lambda *args, **kwargs: None)
    r = rv.review_article(env, "b1")
    assert r["published"] is True and api.arts["b1"]["imageKey"] is None
    assert any(note.startswith("image: ") for note in r["image_notes"])


@pytest.mark.real_images
def test_bot_publishes_with_current_image_when_credit_repair_fails(tmp_path, monkeypatch):
    art = tr.bot_article(imageKey="media/u/old")
    env, api = _plan_env(tmp_path, art, monkeypatch)
    monkeypatch.setattr(rv, "image_plan", lambda *args: {
        "action": "credit", "credit": "Photo: Owner", "reason": "missing credit"})
    monkeypatch.setattr(rv, "set_footer_credit", lambda *args: None)
    rep = rv.review_article(env, "b1")
    assert rep["published"] and api.arts["b1"]["imageKey"] == "media/u/old"
    assert any("credit cannot be placed" in note for note in rep["image_notes"])


@pytest.mark.real_images
def test_human_image_credit_problem_is_never_replaced(tmp_path, monkeypatch):
    cfg = cfgmod.load_config(None, {})
    cfg["review"]["min_age_minutes"] = 0
    called = []
    monkeypatch.setattr(rv, "regenerate_image", lambda *a, **k: called.append(1))
    art = tr.human_article(imageKey="media/u/h", content="<p>The Nepali film festival opens in Dallas on Saturday with 20 films.</p>" + foot_with("Photo: AP Photo"))
    env, api = tr.make_env(cfg, tmp_path, [art], tr.FakeLLM(), enforce=True)
    rv.review_article(env, "h1")
    assert not called and api.arts["h1"].get("imageKey") == "media/u/h"


# ---- Opus review fixes ---------------------------------------------------------------------------------------------------------------
from pipeline import imgguard  # noqa: E402


@pytest.fixture(autouse=True)
def _clear_defaults():
    handout.reset_cache()


def logo(text, bg="white", size=(800, 600)):
    im = Image.new("RGB", size, bg)
    ImageDraw.Draw(im).text((size[0] // 2 - 60, size[1] // 2), text, fill=(200, 0, 0))
    buf = io.BytesIO()
    im.save(buf, "JPEG")
    return buf.getvalue()


def solid(color, size=(800, 600)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue()


@pytest.mark.parametrize("a,b", [(logo("ONLINEKHABAR"), logo("SETOPATI")), (solid((200, 0, 0)), solid((0, 0, 0))),
                                 (logo("X", size=(300, 300)), solid((255, 255, 255)))])
def test_flat_or_logo_images_never_match(a, b):
    r, _ = run_find([page("onlinekhabar.com", "https://onlinekhabar.com/a.jpg"), page("setopati.com", "https://setopati.com/b.jpg")],
                    {"https://onlinekhabar.com/a.jpg": a, "https://setopati.com/b.jpg": b})
    assert r is None


def test_low_information_guard_unit():
    assert imgguard.low_information(Image.open(io.BytesIO(solid((9, 9, 9)))))
    assert imgguard.low_information(Image.new("RGB", (100, 100), "white"))
    assert imgguard.low_information(Image.new("RGB", (3000, 400), "white"))
    assert imgguard.low_information(Image.open(io.BytesIO(jpg(3)))) is None


def test_default_share_file_names_are_skipped():
    a = jpg(1)
    r, calls = run_find([page("onlinekhabar.com", "https://onlinekhabar.com/og-default.jpg"), page("setopati.com", "https://setopati.com/default-share.png")],
                        {"https://onlinekhabar.com/og-default.jpg": a, "https://setopati.com/default-share.png": a})
    assert r is None and not calls


def test_image_equal_to_the_outlets_homepage_default_is_rejected():
    a = jpg(1)
    files = {"https://onlinekhabar.com/a.jpg": a, "https://setopati.com/b.jpg": a, "https://onlinekhabar.com/share.jpg": a}
    pages = [page("onlinekhabar.com", "https://onlinekhabar.com/a.jpg"), page("setopati.com", "https://setopati.com/b.jpg")]
    fp = lambda u: (u, '<meta property="og:image" content="https://onlinekhabar.com/share.jpg">')

    def fetch(url, mx, **k):
        return files[url], "image/jpeg"
    topic = {"topic": "x", "category": "entertainment", "sources": pages}
    assert handout.find({"handout_images": True}, topic, fetch, 10_000_000, False, None, fp) is None


def test_same_media_group_counts_once_and_so_do_reposts():
    a = jpg(1)
    files = {"https://kathmandupost.com/a.jpg": a, "https://ekantipur.com/b.jpg": a}
    pages = [page("kathmandupost.com", "https://kathmandupost.com/a.jpg"), page("ekantipur.com", "https://ekantipur.com/b.jpg")]
    cfg = cfgmod.load_config(None, {}, env={})
    topic = {"topic": "x", "category": "entertainment", "sources": pages}
    assert handout.find(cfg, topic, lambda u, m, **k: (files[u], "image/jpeg"), 10_000_000, False) is None
    txt = "the film opened on friday with large crowds in kathmandu and many fans queued outside the hall " * 4
    pages = [page("setopati.com", "https://setopati.com/b.jpg", text=txt), page("ratopati2.com", "https://ratopati2.com/c.jpg", text=txt)]
    files = {"https://setopati.com/b.jpg": a, "https://ratopati2.com/c.jpg": a}
    topic = {"topic": "x", "category": "entertainment", "sources": pages}
    assert handout.find({"handout_images": True}, topic, lambda u, m, **k: (files[u], "image/jpeg"), 10_000_000, False) is None


def test_poster_and_pool_reject_flat_images():
    cand = {"src": "https://x.com/film-poster.jpg", "alt": "poster", "caption": "", "source": {"title": "Film"}}
    img, why = promo.evaluate({"promo_images": True}, {"topic": "Film", "category": "entertainment"}, cand, logo("FILM", size=(600, 900)))
    assert img is None and "low-information" in why


def _plan_env(tmp_path, art, monkeypatch, content_ok=True):
    cfg = cfgmod.load_config(None, {})
    cfg["review"]["min_age_minutes"] = 0
    tr.seed_pipeline(tmp_path, art["slug"])
    return tr.make_env(cfg, tmp_path, [art], tr.bot_llm(*tr.ALL_OK), enforce=True)


@pytest.mark.real_images
def test_unrebuildable_footer_holds_instead_of_replacing(tmp_path, monkeypatch):
    legacy = tr.BOT_BODY + '<p><small>Sources: <a href="https://kathmandupost.com/a">KP</a> and <a href="https://apnews.com/b">AP</a></small></p>'
    art = tr.bot_article(imageKey="media/u/old", content=legacy)
    env, api = _plan_env(tmp_path, art, monkeypatch)
    monkeypatch.setattr(rv, "regenerate_image", lambda *a, **k: {"imageKey": "media/u/new", "credit": "Images: A; B", "origin": "collage", "pending": False})
    r = rv.review_article(env, "b1")
    assert not r.get("published") and api.arts["b1"]["imageKey"] == "media/u/old", r["decision_reason"]
    assert "footer" in r["decision_reason"], r["decision_reason"]


@pytest.mark.real_images
def test_replacement_is_generated_only_after_age_gate_and_verified_after_put(tmp_path, monkeypatch):
    art = tr.bot_article(createdAt=tr.ago(0.01))
    cfg = cfgmod.load_config(None, {})
    cfg["review"]["min_age_minutes"] = 60
    tr.seed_pipeline(tmp_path, art["slug"])
    env, api = tr.make_env(cfg, tmp_path, [art], tr.bot_llm(*tr.ALL_OK), enforce=True)
    calls = []
    monkeypatch.setattr(rv, "regenerate_image", lambda *a, **k: calls.append(1) or {"imageKey": "media/u/n", "credit": None, "origin": "card", "pending": False})
    r = rv.review_article(env, "b1")
    assert r.get("deferred") and not calls                                   # no orphan upload on a deferred review
    # The API can ignore the optional image while accepting the article.
    art2 = tr.bot_article("b2", slug="quake-b2")
    cfg["review"]["min_age_minutes"] = 0
    tr.seed_pipeline(tmp_path, art2["slug"])
    env2, api2 = tr.make_env(cfg, tmp_path, [art2], tr.bot_llm(*tr.ALL_OK), enforce=True)
    orig = api2.put_article
    api2.put_article = lambda i, body: orig(i, {k: v for k, v in body.items() if k != "imageKey"})
    r2 = rv.review_article(env2, "b2")
    assert r2["published"] and api2.arts["b2"]["imageKey"] is None
    assert any("imageKey after PUT" in note for note in r2["image_notes"])


# ---- photo suitability (run 20261208T153121Z: a "HASHISH GANJA SHOP" street scene on a government summit post) ------------------------------
from pipeline import photo_fit  # noqa: E402

SUMMIT = {"topic": "Nepal Infrastructure Summit 2026 in Kathmandu", "search_query": "Nepal Infrastructure Summit Kathmandu", "category": "nepal-news",
          "focus_keyword": "infrastructure summit"}


@pytest.mark.parametrize("text,taken", [
    ("Kathmandu Hashish Ganja shop sign Freak Street.jpg", ""),
    ("Street scene Kathmandu | Categories: Cannabis in Nepal", ""),
    ("Nude statue Kathmandu", ""),
    ("Kathmandu riot police clash", ""),
])
def test_unsuitable_photos_are_rejected(text, taken):
    assert not photo_fit.assess(SUMMIT, text, taken)["ok"]


def test_suitable_and_story_terms_and_waivers():
    a = photo_fit.assess(SUMMIT, "Infrastructure Summit venue Kathmandu 2023 conference hall", "2023:05:01")
    assert a["ok"] and a["story"] >= 1
    b = photo_fit.assess(SUMMIT, "Kathmandu skyline panorama", "2020:01:01")
    assert b["ok"] and b["story"] == 0 and b["neutral"]
    drug_story = dict(SUMMIT, topic="Police seize cannabis in Kathmandu")
    assert photo_fit.assess(drug_story, "cannabis plants Kathmandu", "2020:01:01")["ok"]       # the story itself is about it


def _pool(infos_by_query, topic=SUMMIT):
    files = {}
    for infos in infos_by_query:
        for i in infos:
            files[i["image_url"]] = jpg(hash(i["image_url"]) % 50 + 1)
    out = []
    import pipeline.media as m
    old = (m.commons_infos, m.openverse_infos)
    m.commons_infos = lambda q, fetch=None, limit=3: infos_by_query[0]
    m.openverse_infos = lambda q, fetch=None, limit=3: []
    notes = []
    try:
        pool = m.build_pool({"openverse": False}, topic, lambda u, mx, **k: (files[u], "image/jpeg"), False, None, 4, notes)
    finally:
        m.commons_infos, m.openverse_infos = old
    return pool, notes


def info(name, text, taken="2022:01:01"):
    return {"image_url": f"https://upload.wikimedia.org/{name}.jpg", "credit": f"Photo: {name}, CC BY-SA 4.0, via Wikimedia Commons", "page_url": f"https://commons.wikimedia.org/wiki/File:{name}.jpg",
            "ua": None, "origin": "commons", "title": name, "text": text, "taken": taken}


def test_pool_never_uses_the_hashish_shop_and_main_tile_needs_a_story_term():
    shop = info("Shop", "Hashish Ganja Shop Kathmandu street", "1975:01:01")
    sky = info("Sky", "Kathmandu skyline panorama")
    venue = info("Venue", "Infrastructure Summit venue Kathmandu")
    pool, notes = _pool([[shop, sky, venue]])
    assert [p["origin"] for p in pool] and all("Shop" not in p["credit"] for p in pool)
    assert "Venue" in pool[0]["credit"] and pool[0]["subject_hit"] is not None
    assert any("drugs" in n for n in notes)
    # no story-specific photo: ONE neutral skyline, never a collage of place photos
    pool, _ = _pool([[shop, sky, info("Sky2", "Kathmandu valley panorama")]])
    assert len(pool) == 1 and "Sky" in pool[0]["credit"]
    # nothing neutral either: no photo at all (designed card)
    pool, notes = _pool([[shop, info("Plain", "Kathmandu street people")]])
    assert pool == [] and any("designed card" in n for n in notes)


def test_image_notes_explain_why_no_poster_or_handout():
    from tests.test_image_cards import article, source, topic as mk_topic
    t = mk_topic(topic="Nepali films slow box office collections", search_query="Nepali films box office",
                 sources=[source(images=[{"src": "https://x.com/a.jpg", "alt": "scene", "caption": "", "w": 800, "h": 500}]), source(url="https://other.com/2")])
    item = media.process_article(cfgmod.load_config(None, {}, env={}), article(t, "Nepali films slow box office collections", "<p>x</p>"), None, True,
                                 lambda u, mx, **k: (_ for _ in ()).throw(RuntimeError("offline")))
    notes = " | ".join(item.get("image_notes") or [])
    assert "source image" in notes and "designed card" in notes or "theme graphic" in notes, notes


# ---- theme graphics (owner 2026-12-08) ----------------------------------------------------------------------------------------------------
from pipeline import theme  # noqa: E402


@pytest.mark.parametrize("title,cat,key,first", [
    ("Kabaddi 5 leads Nepali box office", "entertainment", "film", "clapperboard"),
    ("Nepal beat Bahrain in T20 cricket", "sports", "cricket", "cricket"),
    ("Singer releases new song and album", "entertainment", "music", "mic-vocal"),
    ("Nepali-American community marks Nepal Day", "housing-rental", "community", "users"),
    ("Tihar festival lamps light Kathmandu", "nepal-news", "festival", "lamp"),
    ("Remittance and bank deposits rise", "nepal-news", "business", "chart-line"),
])
def test_theme_pick_by_story_terms_and_category(title, cat, key, first):
    k, icons = theme.pick({"topic": title, "search_query": title, "category": cat})
    assert k == key and icons[0] == first and 2 <= len(icons) <= 4


def test_hard_news_gets_neutral_place_icons_only():
    k, icons = theme.pick({"topic": "Flood kills villagers, police fire tear gas", "category": "nepal-news"}, hard=True)
    assert set(icons) <= set(theme.NEUTRAL)


def test_all_theme_icons_ship_with_the_licence():
    names = {n for _k, (_r, ics) in theme.THEMES.items() for n in ics} - set(theme.DRAWN)
    missing = [n for n in names if not (theme.ICON_DIR / f"{n}.png").exists()]
    assert not missing, missing
    assert "ISC" in (theme.ICON_DIR / "LICENSE-lucide.txt").read_text(encoding="utf-8")


def test_subject_name_only_from_verified_facts():
    class C:
        norm = "kabaddi 5 earned 13 crore"
    t = {"topic": "Kabaddi 5 and Mystery Star lead box office", "search_query": "Kabaddi 5 box office", "category": "entertainment"}
    assert theme.subject_name(t, C()) == "Kabaddi 5"
    assert theme.subject_name({"topic": "Zork Qux leads", "category": "entertainment"}, C()) == ""


def test_theme_card_is_square_with_headline_band():
    img = cards.render("theme", {"headline": "Kabaddi 5 leads", "category": "entertainment", "icons": ["clapperboard", "film", "cricket", "flags"],
                                 "subject": "Kabaddi 5"})
    assert img.size == (1080, 1080)
    assert img.getpixel((1070, 900)) == cards.BAND_COLOR                           # headline band below the picture area


def test_chain_ends_in_a_theme_graphic_then_plain_card(monkeypatch):
    from tests.test_image_cards import article, source, topic as mk_topic
    t = mk_topic(topic="Kabaddi 5 leads box office", search_query="Kabaddi 5", sources=[source(images=[])])
    off = lambda u, mx, **k: (_ for _ in ()).throw(RuntimeError("offline"))
    item = media.process_article(cfgmod.load_config(None, {}, env={}), article(t, "Kabaddi 5 leads box office", "<p>Kabaddi 5 earned 13 crore.</p>"), None, True, off)
    assert item["image_origin"] == "theme" and item["image_credit"] is None
    monkeypatch.setattr(theme, "theme_card", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    item = media.process_article(cfgmod.load_config(None, {}, env={}), article(t, "Kabaddi 5 leads box office", "<p>x</p>"), None, True, off)
    assert item["image_origin"] == "card"
