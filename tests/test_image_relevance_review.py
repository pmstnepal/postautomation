"""Reviewer: extra (gallery / body) images unrelated to the story or adverts (owner 2026-12-12). Featured image never touched; never a hold."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import review as rv  # noqa: E402
from tests.test_gallery import pic  # noqa: E402
from tests.test_reviewer import (FakeLLM, bot_article, bot_claims, cfg, corroboration, human_article, human_llm, make_env,  # noqa: E402,F401
                                 patch_sources, seed_pipeline, bot_llm, ALL_OK)

K1, K2, K3 = (f"media/u/{n}-0000-4000-8000-000000000000".replace("-0000", "-0000", 1) for n in ("aaaaaaaa", "bbbbbbbb", "cccccccc"))
CDN = "https://cdn.example"


def blobs():
    import io
    from PIL import Image
    def png(size, seed):
        im = Image.open(io.BytesIO(pic(seed, size))); b = io.BytesIO(); im.save(b, "PNG"); return b.getvalue()
    return {f"{CDN}/{K1}/thumb.webp": (png((900, 600), 1), "image/png"), f"{CDN}/{K2}/thumb.webp": (png((728, 90), 2), "image/png"),
            f"{CDN}/{K3}/thumb.webp": (png((900, 600), 3), "image/png")}


def wire(env, kinds=None, fail=False):
    b = blobs()
    env.media_cdn = CDN
    env.fetch_bytes = lambda url, mx, **k: b[url]
    seen = []

    def handler(user):
        n = sum(1 for x in user if x.get("type") == "image")
        seen.append(n)
        if fail:
            raise RuntimeError("down")
        ks = kinds or ["story_photo"] * n
        return {"images": [{"index": i + 1, "related": k in ("story_photo", "subject_portrait", "event_poster"), "kind": k, "reason": "r"}
                           for i, k in enumerate(ks[:n])]}
    env.llm.handlers["image_relevance"] = handler
    return seen


def gal(*keys):
    return json.dumps(list(keys))


def test_bot_sponsor_banner_and_unrelated_gallery_images_removed_and_published(cfg, tmp_path):
    seed_pipeline(tmp_path, "quake-b1")
    art = bot_article(imageKey="media/u/feat", galleryImages=gal(K1, K2, K3))
    env, api = make_env(cfg, tmp_path, [art], bot_llm(*ALL_OK), enforce=True)
    seen = wire(env, kinds=["story_photo", "unrelated_person"])   # K2 is a 728x90 banner: dropped before vision
    rep = rv.review_article(env, "b1")
    assert rep["published"] is True and seen == [2]
    assert json.loads(api.arts["b1"]["galleryImages"]) == [K1] and api.arts["b1"]["imageKey"] == "media/u/feat"
    assert {r["stage"] for r in rep["image_relevance"]["removed"]} == {"prefilter", "vision"}


def test_user_clear_ad_removed_and_published(cfg, tmp_path, corroboration):
    art = human_article(imageKey="media/u/feat", galleryImages=gal(K1, K2))
    env, api = make_env(cfg, tmp_path, [art], human_llm(), enforce=True)
    wire(env)
    rep = rv.review_article(env, "h1")
    assert rep["published"] is True
    put = api.ops("PUT")[0][2]
    assert set(put) == {"title", "slug", "content", "galleryImages"} and put["content"] == art["content"] and put["title"] == art["title"]
    assert json.loads(api.arts["h1"]["galleryImages"]) == [K1] and api.arts["h1"]["imageKey"] == "media/u/feat"
    assert rep["image_relevance"]["removed"][0]["reason"].startswith("known ad size")


def test_user_body_sponsor_figure_removed_text_untouched(cfg, tmp_path, corroboration):
    fig = '<figure class="sponsored-box"><img src="https://x.example/a.jpg" alt="Sponsored"><figcaption>Ad</figcaption></figure>'
    art = human_article()
    art["content"] = art["content"].replace("</p>", "</p>" + fig, 1)
    env, api = make_env(cfg, tmp_path, [art], human_llm(), enforce=True)
    wire(env)
    rep = rv.review_article(env, "h1")
    assert rep["published"] is True and fig not in api.arts["h1"]["content"]
    assert api.arts["h1"]["content"] == art["content"].replace(fig, "")


def test_user_unrelated_person_is_note_only_untouched(cfg, tmp_path, corroboration):
    art = human_article(imageKey="media/u/feat", galleryImages=gal(K1, K3))
    env, api = make_env(cfg, tmp_path, [art], human_llm(), enforce=True)
    wire(env, kinds=["unrelated_person", "stock_generic"])
    rep = rv.review_article(env, "h1")
    assert rep["published"] is True and not api.ops("PUT") and api.arts["h1"]["galleryImages"] == art["galleryImages"]
    assert len(rep["image_relevance"]["notes"]) == 2 and not rep["image_relevance"]["removed"]


def test_user_vision_advert_removed_and_api_error_removes_nothing(cfg, tmp_path, corroboration):
    art = human_article(galleryImages=gal(K1, K3))
    env, api = make_env(cfg, tmp_path, [art], human_llm(), enforce=True)
    wire(env, kinds=["story_photo", "advert_sponsor"])
    rv.review_article(env, "h1")
    assert json.loads(api.arts["h1"]["galleryImages"]) == [K1]
    art2 = human_article("h2", galleryImages=gal(K1, K3))
    env2, api2 = make_env(cfg, tmp_path, [art2], human_llm(), enforce=True)
    wire(env2, fail=True)
    rep = rv.review_article(env2, "h2")
    assert rep["published"] is True and not api2.ops("PUT") and "unavailable" in rep["image_relevance"]["note"]
