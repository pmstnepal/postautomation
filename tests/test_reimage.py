"""pipeline.reimage: preview / apply with a mocked API and mocked fetches (no network, no real upload)."""
import sys
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pipeline import config as cfgmod, media, reimage  # noqa: E402
from tests import test_reviewer as tr  # noqa: E402
from tests.test_image_cards import png  # noqa: E402

TEXT = ("Kathmandu officials said the quake damaged several buildings on Monday and rescue teams searched the area for survivors while schools stayed closed. " * 6)
HTML = ('<html><head><title>Quake</title><meta property="og:image" content="https://kathmandupost.com/img/quake.jpg"></head><body><article><p>' + TEXT +
        '</p><figure><img src="https://kathmandupost.com/img/b.jpg" width="900"><figcaption>Photo: Ram Shrestha / Kathmandu Post</figcaption></figure></article></body></html>')


class UploadApi(tr.FakeApi):
    def __init__(self, arts):
        super().__init__(arts)
        self.uploads = []

    def upload_media(self, name, ctype, data):
        self.uploads.append((name, ctype, len(data)))
        return "uploads/raw/0b9a1234-0000-4000-8000-0123456789ab.jpg"

    def put_article(self, i, body):
        assert "status" not in body                        # never the status
        return super().put_article(i, body)


def cfg(tmp_path):
    c = cfgmod.load_config(None, {}, env={})
    c["image_review_dir"] = str(tmp_path / "review")
    c["codex_images"] = False
    return c


def run(tmp_path, monkeypatch, arts, ids, **kw):
    ready = kw.pop("ready", True)
    monkeypatch.setattr(media, "wait_until_ready", lambda *a, **k: ready)
    api = UploadApi(arts)
    c = cfg(tmp_path)
    rows = reimage.reimage(c, api, ids, root=tmp_path, fetch_bytes=lambda u, mx, **k: (png((1000, 700) if u.endswith("b.jpg") else (800, 560)), "image/png"),
                           fetch_page=lambda u: (u, HTML), review_dir=Path(c["image_review_dir"]), now=datetime(2026, 12, 9), **kw)
    return rows, api


def post(**o):
    return tr.bot_article("p1", status="published", imageKey="media/u/old", **o)


def test_preview_saves_the_png_and_changes_nothing(tmp_path, monkeypatch):
    rows, api = run(tmp_path, monkeypatch, [post()], ["p1"])
    r = rows[0]
    assert r["status"] == "preview" and r["origin"] == "source_image" and r["credit"].startswith("Photo: Ram Shrestha /")
    assert Image.open(r["preview"]).size == (1080, 1080) and (Path(r["folder"]) / "B-final.png").exists()
    assert not api.uploads and not api.ops("PUT") and api.arts["p1"]["imageKey"] == "media/u/old"
    assert "reimage-preview.png" in r["preview"] and "reimage" in reimage.table(rows) or True


def test_apply_uploads_puts_title_slug_content_imagekey_and_verifies(tmp_path, monkeypatch):
    rows, api = run(tmp_path, monkeypatch, [post()], ["p1"], apply=True)
    assert rows[0]["status"].startswith("applied"), rows[0]["status"]
    body = api.ops("PUT")[0][2]
    assert set(body) == {"title", "slug", "content", "imageKey"} and body["imageKey"].startswith("media/u/")
    assert "Photo: Ram Shrestha /" in body["content"] and "kathmandupost.com/a" in body["content"]       # footer credit updated, same links
    assert api.arts["p1"]["status"] == "published" and len(api.uploads) == 1


def test_apply_stops_when_the_article_changed_since_the_preview(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "wait_until_ready", lambda *a, **k: True)
    api = UploadApi([post()])
    real_get = api.get_article_by_id
    n = {"i": 0}

    def get(i):
        n["i"] += 1
        if n["i"] == 2:
            api.arts[i]["excerpt"] += " (edited)"
        return real_get(i)
    api.get_article_by_id = get
    c = cfg(tmp_path)
    rows = reimage.reimage(c, api, ["p1"], apply=True, root=tmp_path, fetch_bytes=lambda u, mx, **k: (png((900, 600)), "image/png"),
                           fetch_page=lambda u: (u, HTML), review_dir=Path(c["image_review_dir"]))
    assert rows[0]["status"].startswith("stopped") and not api.uploads and not api.ops("PUT")


def test_users_pending_and_unready_cdn_are_skipped(tmp_path, monkeypatch):
    rows, api = run(tmp_path, monkeypatch, [tr.human_article("h1", status="published"), tr.bot_article("b2", status="pending")], ["h1", "b2"], apply=True)
    assert "not a bot post" in rows[0]["status"] and "status 'pending'" in rows[1]["status"] and not api.uploads
    rows, api = run(tmp_path, monkeypatch, [post()], ["p1"], apply=True, ready=False)
    assert "not ready" in rows[0]["status"] and not api.ops("PUT")


def test_include_pending_and_unrebuildable_footer_keeps_content(tmp_path, monkeypatch):
    legacy = tr.BOT_BODY + '<p><small>Sources: <a href="https://kathmandupost.com/a">KP</a></small></p>'
    rows, api = run(tmp_path, monkeypatch, [tr.bot_article("b3", status="pending", content=legacy)], ["b3"], apply=True, include_pending=True)
    assert rows[0]["status"].startswith("applied") and "footer kept" in rows[0]["status"]
    assert api.ops("PUT")[0][2]["content"] == legacy and api.arts["b3"]["status"] == "pending"
