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


@pytest.mark.parametrize("size", [(1200, 630), (1080, 1080)])
def test_poster_pixels_untouched_by_text(size):
    poster = Image.open(io.BytesIO(jpg(2, (600, 900)))).convert("RGB")
    img = cards.poster_card(size, {"poster": poster, "headline": "A long headline about the film release this week", "category": "entertainment",
                                   "credit": "Poster: Film / via Setopati"})
    assert img.size == size
    w, h = size
    wide = w >= h * 1.2
    m = int(w * 0.045)
    box = (m, m, m + int(w * 0.34), h - m - 8) if wide else (m, m, w - m, int(h * 0.60))
    bw, bh = box[2] - box[0], box[3] - box[1]
    sc = min(bw / poster.width, bh / poster.height)
    pw, ph = int(poster.width * sc), int(poster.height * sc)
    px, py = box[0] + (bw - pw) // 2, box[1] + (bh - ph) // 2
    expect = poster.resize((pw, ph), Image.LANCZOS)
    crop = img.crop((px + 4, py + 4, px + pw - 4, py + ph - 4))
    exp = expect.crop((4, 4, pw - 4, ph - 4))
    from PIL import ImageChops, ImageStat
    assert max(ImageStat.Stat(ImageChops.difference(crop, exp)).mean) < 1.0


@pytest.mark.parametrize("n", [2, 3, 4])
def test_collage_grids(n):
    imgs = [Image.open(io.BytesIO(jpg(i + 1))).convert("RGB") for i in range(n)]
    for size in ((1200, 630), (1080, 1080)):
        out = cards.collage_card(size, {"images": imgs, "headline": "Headline here", "category": "sports", "caption": "Images: A; B"})
        assert out.size == size


def test_layouts_registered():
    assert {"poster", "photo", "collage"} <= set(cards.LAYOUTS)


# ---- reviewer: an image problem never holds a bot post ----------------------------------------------------------------------------
CRED = 'AP</a> · Image: via Setopati, Onlinekhabar</small>'


def foot_with(credit):
    return tr.FOOTER.replace("AP</a></small>", f"AP</a> · {credit}</small>")


@pytest.mark.parametrize("credit,rec,action", [
    ("Image: via Setopati, Onlinekhabar", {"image_origin": "handout", "image_credit": "x"}, "none"),
    ("Images: A / YouTube; B, CC BY", {"image_origin": "collage"}, "none"),
    ("Poster: Film / via Setopati", {"image_origin": "promo"}, "none"),
    ("Poster: Film / via Setopati", {"image_origin": "og"}, "replace"),      # unconfirmed poster claim
    ("Photo: AP Photo", {"image_origin": "og"}, "replace"),                  # agency credit
])
def test_image_plan_cases(credit, rec, action):
    art = {"imageKey": "media/u/1"}
    assert rv.image_plan(art, rec, "<p>x</p>" + foot_with(credit))["action"] == action


def test_image_plan_missing_credit_and_unknown_origin_and_no_image():
    art = {"imageKey": "media/u/1"}
    assert rv.image_plan(art, {"image_origin": "commons", "image_credit": "Photo: A, CC BY, via Wikimedia Commons"}, "<p>x</p>" + tr.FOOTER)["action"] == "credit"
    assert rv.image_plan(art, None, "<p>x</p>" + tr.FOOTER)["action"] == "replace"
    assert rv.image_plan({"imageKey": None}, None, "<p>x</p>" + tr.FOOTER)["action"] == "replace"


def test_set_footer_credit_keeps_the_same_links():
    out = rv.set_footer_credit("<p>x</p>" + tr.FOOTER, "Image: via A, B")
    assert "kathmandupost.com/a" in out and "apnews.com/b" in out and "Image: via A, B" in out and out.count("pmst-sources") >= 1


@pytest.mark.real_images
def test_bot_with_disallowed_image_is_replaced_and_published(tmp_path, monkeypatch):
    cfg = cfgmod.load_config(None, {})
    cfg["review"]["min_age_minutes"] = 0
    art = tr.bot_article(imageKey="media/u/old", content=tr.BOT_BODY + foot_with("Photo: AP Photo"))
    tr.seed_pipeline(tmp_path, art["slug"])
    env, api = tr.make_env(cfg, tmp_path, [art], tr.bot_llm(*tr.ALL_OK), enforce=True)
    monkeypatch.setattr(rv, "regenerate_image", lambda *a, **k: {"imageKey": "media/u/new", "credit": "Image: via Setopati, Onlinekhabar",
                                                                  "origin": "handout", "pending": False})
    r = rv.review_article(env, "b1")
    assert r["published"] is True, r.get("decision_reason")
    assert api.arts["b1"]["imageKey"] == "media/u/new" and "Image: via Setopati, Onlinekhabar" in api.arts["b1"]["content"]


@pytest.mark.real_images
def test_bot_without_image_gets_a_card_and_failure_to_make_one_is_the_only_hold(tmp_path, monkeypatch):
    cfg = cfgmod.load_config(None, {})
    cfg["review"]["min_age_minutes"] = 0
    tr.seed_pipeline(tmp_path, "quake-b1")
    env, api = tr.make_env(cfg, tmp_path, [tr.bot_article()], tr.bot_llm(*tr.ALL_OK), enforce=True)
    monkeypatch.setattr(rv, "regenerate_image", lambda *a, **k: {"imageKey": "media/u/card", "credit": None, "origin": "card", "pending": True})
    r = rv.review_article(env, "b1")
    assert r["published"] is True and api.arts["b1"]["imageKey"] == "media/u/card"   # CDN thumbnail not ready: still published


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
    # the API ignoring imageKey on PUT -> hold
    art2 = tr.bot_article("b2", slug="quake-b2")
    cfg["review"]["min_age_minutes"] = 0
    tr.seed_pipeline(tmp_path, art2["slug"])
    env2, api2 = tr.make_env(cfg, tmp_path, [art2], tr.bot_llm(*tr.ALL_OK), enforce=True)
    orig = api2.put_article
    api2.put_article = lambda i, body: orig(i, {k: v for k, v in body.items() if k != "imageKey"})
    r2 = rv.review_article(env2, "b2")
    assert not r2.get("published") and "imageKey" in r2["decision_reason"], r2["decision_reason"]
