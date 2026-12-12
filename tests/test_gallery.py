"""Optional opportunistic gallery (owner 2026-12-09): only already-fetched sources, >= min images, dedupe, credits, format, never blocks, reimage --gallery."""
import io
import json
import random
import sys
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, gallery, media, publisher, reimage, review  # noqa: E402
from tests import test_reviewer as tr  # noqa: E402
from tests.test_image_cards import article, source, topic as mk_topic  # noqa: E402


def pic(seed, size=(900, 600)):
    rnd = random.Random(seed)
    im = Image.new("RGB", size, (rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)))
    d = ImageDraw.Draw(im)
    for _ in range(40):
        x, y = rnd.randrange(size[0] - 50), rnd.randrange(size[1] - 50)
        d.rectangle([x, y, x + rnd.randrange(20, 300), y + rnd.randrange(20, 300)], fill=tuple(rnd.randrange(256) for _ in range(3)))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def img(n, cap=""):
    return {"src": f"https://kathmandupost.com/img/p{n}.jpg", "alt": "", "caption": cap, "w": 900, "h": 600}


def blobs(*ns):
    return {f"https://kathmandupost.com/img/p{n}.jpg": pic(n) for n in ns}


def fetcher(b, calls=None):
    def f(url, mx, **k):
        if calls is not None:
            calls.append(url)
        if url not in b:
            raise RuntimeError("404")
        return b[url], "image/png"
    return f


def mk(images, og=1):
    s = source(url="https://kathmandupost.com/story/1", publisher="The Kathmandu Post", image=img(og)["src"], images=images)
    return mk_topic(topic="Nepal quake damages buildings", search_query="Nepal quake", category="nepal-news", sources=[s])


CFG = cfgmod.load_config(None, {}, env={})


class StubLLM:
    """Vision stub: every image is a related story_photo unless a kind is scripted per call order."""
    def __init__(self, kinds=None, fail=False):
        self.kinds, self.fail, self.calls, self.spent = kinds, fail, [], 0.0

    def call_tool(self, model, system, user, tool, desc, schema, max_tokens=0, label="", role=""):
        if self.fail:
            raise RuntimeError("api down")
        n = sum(1 for b in user if b.get("type") == "image")
        self.calls.append(n)
        ks = self.kinds or ["story_photo"] * n
        return {"images": [{"index": i + 1, "related": k in ("story_photo", "subject_portrait", "event_poster"), "kind": k, "reason": "stub"}
                           for i, k in enumerate(ks[:n])]}


def run(t, b, calls=None, llm=None, **cfg):
    c = dict(CFG, codex_images=False, **cfg)
    return media.process_article(c, article(t, "Nepal quake damages buildings", "<p>x</p>"), None, True, fetch=fetcher(b, calls), llm=llm or StubLLM())


def test_gallery_from_already_fetched_images_with_credits():
    t = mk([img(2, "Photo: Ram Shrestha"), img(3), img(4)])
    calls = []
    item = run(t, blobs(1, 2, 3, 4), calls)
    g = item["gallery"]
    assert g["count"] == 3 and g["credits"][0] == "Photo: Ram Shrestha / The Kathmandu Post" and g["credits"][1] == "Photo: The Kathmandu Post"
    assert item["image_source"] == "source_image" and "p1.jpg" in calls[0]            # featured = og first, gallery only the others
    assert set(calls) <= set(blobs(1, 2, 3, 4))                                        # only image URLs of the already-fetched pages


def test_fewer_than_min_means_no_gallery_featured_unchanged():
    item = run(mk([img(2)]), blobs(1, 2))
    assert item["gallery"]["count"] == 0 and "no gallery" in " ".join(item["gallery"]["skipped"]) and item["image_source"] == "source_image"


def test_dedupe_vs_featured_and_each_other():
    b = blobs(1, 2, 3)
    b["https://kathmandupost.com/img/p9.jpg"] = b["https://kathmandupost.com/img/p1.jpg"]   # same picture as the featured
    b["https://kathmandupost.com/img/p8.jpg"] = b["https://kathmandupost.com/img/p2.jpg"]
    item = run(mk([img(9), img(2), img(8), img(3)]), b)
    assert item["gallery"]["count"] == 2 and sum("duplicate" in x for x in item["gallery"]["skipped"]) == 2


def test_narrow_and_unfetchable_skipped_with_reasons():
    b = blobs(1, 2, 3)
    b["https://kathmandupost.com/img/p5.jpg"] = pic(5, (400, 300))
    item = run(mk([img(5), img(6), img(2), img(3)]), b)
    assert item["gallery"]["count"] == 2 and any("narrow" in x for x in item["gallery"]["skipped"]) and any("RuntimeError" in x for x in item["gallery"]["skipped"])


def test_max_images_and_fetch_cap():
    calls = []
    item = run(mk([img(n) for n in range(2, 12)]), blobs(*range(1, 12)), calls, gallery_max_images=3)
    assert item["gallery"]["count"] == 3 and len(calls) <= 1 + 8


def test_disabled_and_never_blocks(monkeypatch):
    assert run(mk([img(2), img(3)]), blobs(1, 2, 3), gallery_enabled=False)["gallery"]["count"] == 0
    monkeypatch.setattr(gallery, "find", lambda *a, **k: 1 / 0)
    item = run(mk([img(2), img(3)]), blobs(1, 2, 3))
    assert item["image_source"] == "source_image" and item["gallery"]["count"] == 0 and "galleryImages" not in item


class Api:
    def __init__(self):
        self.n = 0

    def upload_media(self, name, ctype, data):
        self.n += 1
        return f"uploads/raw/0b9a1234-0000-4000-8000-{self.n:012d}.jpg"


def test_upload_payload_format_and_footer(monkeypatch):
    monkeypatch.setattr(media, "wait_until_ready", lambda *a, **k: True)
    t = mk([img(2, "Photo: Ram Shrestha"), img(3)])
    a = article(t, "Nepal quake damages buildings", "<p>x</p>")
    item = media.process_article(dict(CFG, codex_images=False), a, Api(), False, fetch=fetcher(blobs(1, 2, 3)), llm=StubLLM())
    assert len(item["galleryImages"]) == 2 and item["imageKey"] and item["gallery"]["status"] == "added"
    clean = publisher.prepare_media(CFG, a, item)
    assert clean["galleryImages"] == item["galleryImages"]
    content = publisher.build_content("<p>Body</p>", t["sources"], item["image_credit"], item["image_source_url"], gallery=gallery.credit_text(item["gallery_credits"], item["image_credit"]))
    assert "Gallery: Ram Shrestha / The Kathmandu Post" in content
    foot = review.parse_footer(content)
    assert foot["image_credit"].startswith("Photo:") and "Gallery" not in foot["image_credit"] and len(foot["sources"]) == 1
    assert json.loads(gallery.payload_value(item["galleryImages"])) == item["galleryImages"]
    bad = publisher.prepare_media(CFG, a, dict(item, galleryImages=["http://evil/x.jpg", "media/u/ok"]))
    assert "galleryImages" not in bad and any("gallery" in n for n in bad["image_notes"])


def test_credit_text_dedupes_and_plain_credit_survives_gallery():
    assert gallery.credit_text(["Photo: A / X", "Photo: A / X", "Photo: X", "Photo: B / Y"], "Photo: X") == "A / X; B / Y"
    c = publisher.build_content("<p>b</p>", [{"url": "https://kathmandupost.com/s", "publisher": "The Kathmandu Post"}], "Photo: Reuters", None, gallery="A / X")
    f = review.parse_footer(c)
    assert f["image_credit"] == "Photo: Reuters"
    assert 'Gallery: A / X' in review.set_footer_credit(c, "Photo: Reuters", None)             # reviewer rebuilds keep the gallery credits


# ---- reimage --gallery ----
PAGE = ('<html><head><title>Quake</title><meta property="og:image" content="https://kathmandupost.com/img/p1.jpg"></head><body><article><p>' + ("Kathmandu officials said the quake damaged buildings. " * 20) +
        '</p><figure><img src="https://kathmandupost.com/img/p2.jpg" width="900"><figcaption>Photo: Ram Shrestha</figcaption></figure>'
        '<figure><img src="https://kathmandupost.com/img/p3.jpg" width="900"></figure></article></body></html>')


class GApi(tr.FakeApi):
    def __init__(self, arts):
        super().__init__(arts)
        self.n = 0

    def upload_media(self, name, ctype, data):
        self.n += 1
        return f"uploads/raw/0b9a1234-0000-4000-8000-{self.n:012d}.jpg"

    def put_article(self, i, body):
        assert "status" not in body
        return super().put_article(i, body)


def rrun(tmp_path, monkeypatch, arts, page=PAGE, **kw):
    monkeypatch.setattr(media, "wait_until_ready", lambda *a, **k: True)
    api = GApi(arts)
    c = dict(CFG, image_review_dir=str(tmp_path / "rv"), codex_images=False)
    rows = reimage.reimage(c, api, [a["id"] for a in arts], root=tmp_path, fetch_bytes=fetcher(blobs(1, 2, 3, 4)), fetch_page=lambda u: (u, page),
                           review_dir=tmp_path / "rv", now=datetime(2026, 12, 9), gallery=True, llm=StubLLM(), **kw)
    return rows, api


def test_reimage_gallery_preview_then_apply(tmp_path, monkeypatch):
    foot = publisher.sources_line([("https://kathmandupost.com/story/1", "The Kathmandu Post")], "Photo: The Kathmandu Post")
    art = tr.bot_article("p1", status="published", imageKey="media/u/old", content="<p>Body text of the post.</p>" + foot)
    rows, api = rrun(tmp_path, monkeypatch, [art])
    r = rows[0]
    assert r["status"] == "preview" and r["gallery_count"] == 2 and r["credits"][0] == "Photo: Ram Shrestha / The Kathmandu Post" and not api.ops("PUT") and api.n == 0
    rows, api = rrun(tmp_path, monkeypatch, [art], apply=True)
    assert rows[0]["status"] == "applied"
    put = api.ops("PUT")[0][2]
    assert len(json.loads(put["galleryImages"])) == 2 and "Gallery: Ram Shrestha / The Kathmandu Post" in put["content"] and "status" not in put
    assert "imageKey" not in put and api.arts["p1"]["status"] == "published"


def test_reimage_gallery_none_when_sources_have_one_extra(tmp_path, monkeypatch):
    foot = publisher.sources_line([("https://kathmandupost.com/story/1", "The Kathmandu Post")], "Photo: The Kathmandu Post")
    art = tr.bot_article("p1", status="published", imageKey="media/u/old", content="<p>Body</p>" + foot)
    rows, _ = rrun(tmp_path, monkeypatch, [art], page=PAGE.replace('<figure><img src="https://kathmandupost.com/img/p3.jpg" width="900"></figure>', ""))
    assert rows[0]["status"].startswith("no gallery") and rows[0]["gallery_count"] == 0


def test_reimage_gallery_stops_when_article_changed(tmp_path, monkeypatch):
    foot = publisher.sources_line([("https://kathmandupost.com/story/1", "The Kathmandu Post")], "Photo: The Kathmandu Post")
    art = tr.bot_article("p1", status="published", imageKey="media/u/old", content="<p>Body</p>" + foot)
    monkeypatch.setattr(media, "wait_until_ready", lambda *a, **k: True)
    api = GApi([art])
    c = dict(CFG, image_review_dir=str(tmp_path / "rv"), codex_images=False)
    api.edit_on_get = 2   # a human edits between the preview GET and the apply re-GET
    rows = reimage.reimage(c, api, ["p1"], apply=True, root=tmp_path, fetch_bytes=fetcher(blobs(1, 2, 3)), fetch_page=lambda u: (u, PAGE), review_dir=tmp_path / "rv",
                           now=datetime(2026, 12, 9), gallery=True, llm=StubLLM())
    assert "reviewHash differs" in rows[0]["status"] and not api.ops("PUT")


# ---- relevance of extra images (owner 2026-12-12) ------------------------------------------------------------------------------------------

def _recs(item):
    return {r["src"].rsplit("/", 1)[-1]: r for r in item["gallery"].get("images", [])}


def test_prefilter_ad_container_host_banner_and_sponsor_alt_dropped_before_fetch():
    imgs = [dict(img(2), ctx="div ad-slot sidebar"), dict(img(3), src="https://ad.doubleclick.net/p3.jpg"),
            dict(img(4), w=728, h=90), dict(img(5), alt="Sponsored: buy now"), img(6), img(7)]
    calls = []
    item = run(mk(imgs), blobs(1, 6, 7), calls, StubLLM())
    r = _recs(item)
    assert [r[f"p{n}.jpg"]["stage"] for n in (2, 4, 5)] == ["prefilter"] * 3 and r["p3.jpg"]["stage"] == "prefilter"
    assert all(r[f"p{n}.jpg"]["decision"] == "dropped" for n in (2, 3, 4, 5))
    assert item["gallery"]["count"] == 2


def test_downloaded_banner_shape_dropped():
    b = blobs(1, 6, 7)
    b["https://kathmandupost.com/img/p8.jpg"] = pic(8, (728, 90))
    b["https://kathmandupost.com/img/p9.jpg"] = pic(9, (1500, 400))
    item = run(mk([img(8), img(9), img(6), img(7)]), b, None, StubLLM(), gallery_min_width=100)
    r = _recs(item)
    assert r["p8.jpg"]["decision"] == "dropped" and r["p9.jpg"]["reason"].startswith("banner")


def test_vision_drops_advert_and_unrelated_person_keeps_story_photo_and_featured_never_sent():
    llm = StubLLM(kinds=["story_photo", "advert_sponsor", "unrelated_person", "story_photo"])
    item = run(mk([img(2), img(3), img(4), img(5)]), blobs(1, 2, 3, 4, 5), None, llm)
    r = _recs(item)
    assert [r[f"p{n}.jpg"]["decision"] for n in (2, 3, 4, 5)] == ["kept", "dropped", "dropped", "kept"]
    assert llm.calls == [4] and item["gallery"]["count"] == 2     # ONE call, the 4 extras only (featured p1 not sent)
    assert item["image_source"] == "source_image" and "p1.jpg" not in r


def test_api_error_drops_gallery_and_post_continues():
    item = run(mk([img(2), img(3), img(4)]), blobs(1, 2, 3, 4), None, StubLLM(fail=True))
    assert item["gallery"]["count"] == 0 and item["image_source"] == "source_image" and item["gallery"]["status"] == "none"
    assert all(r["decision"] == "dropped" for r in item["gallery"]["images"])


def test_budget_exhausted_and_single_candidate_means_no_call():
    from pipeline.llm import BudgetExceeded
    class Broke(StubLLM):
        def call_tool(self, *a, **k):
            raise BudgetExceeded("budget")
    assert run(mk([img(2), img(3)]), blobs(1, 2, 3), None, Broke())["gallery"]["count"] == 0
    llm = StubLLM()
    assert run(mk([img(2)]), blobs(1, 2), None, llm)["gallery"]["count"] == 0 and llm.calls == []
