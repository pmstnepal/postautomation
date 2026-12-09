"""Phase 1: credentials from files, --target, image chain, imageKey mapping, summary. Offline; temp files only."""
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline import common, media, publisher  # noqa: E402
from pipeline import config as cfgmod  # noqa: E402
from pipeline import run as runmod  # noqa: E402
from pipeline.common import CredentialsError, RunContext  # noqa: E402

UUID = "0b9a7c1e-1234-4abc-8def-0123456789ab"
SECRET = "S3cr3t-VALUE-xyz"


def cfg(**over):
    c = cfgmod.load_config(None, env={})
    c.update(over)
    return c


def png_bytes(w=800, h=500, fmt="PNG"):
    buf = io.BytesIO()
    im = Image.new("RGB", (w, h), (10, 120, 200))
    from PIL import ImageDraw
    d = ImageDraw.Draw(im)   # textured: the low-information guard rejects flat images
    for i in range(12):
        d.rectangle([(i * 61) % (w - 150), (i * 83) % (h - 120), (i * 61) % (w - 150) + 100 + i * 8, (i * 83) % (h - 120) + 80 + i * 6],
                    fill=((i * 53) % 256, (i * 91 + 40) % 256, (i * 29 + 200) % 256))
    im.save(buf, format=fmt)
    return buf.getvalue()


SRC = [{"publisher": "Reuters", "title": "A", "url": "https://www.reuters.com/a", "domain": "reuters.com",
        "date": None, "image": "https://www.reuters.com/img.png"},
       {"publisher": "BBC", "title": "B", "url": "https://bbc.com/b", "domain": "bbc.com", "date": None}]


def article(topic="Nepal cricket team wins series"):
    return {"topic": {"topic": topic, "category": "sports", "sources": SRC},
            "draft": {"title": "Nepal wins the series", "excerpt": "e", "html": "<p>x</p>", "problems": [],
                      "seo": {"title": "t", "description": "d", "focus_keyword": "k"}},
            "verification": {"quality_score": 90, "claims_verified": True, "flags": []}}


class Api:
    def __init__(self, raw=f"uploads/raw/{UUID}.jpg"):
        self.raw, self.uploads = raw, []

    def upload_media(self, filename, ctype, data):
        self.uploads.append((filename, ctype, len(data)))
        return self.raw


def no_net(url, max_bytes, **kw):
    raise OSError("offline")


# ---- credentials loader -------------------------------------------------------------

def test_missing_file_error_names_path_only(tmp_path):
    p = tmp_path / "nope.env"
    with pytest.raises(CredentialsError) as ei:
        common.read_env_file(p, ("COGNITO_USERNAME",))
    assert str(p) in str(ei.value)


def test_incomplete_file_names_path_and_keys_never_values(tmp_path):
    p = tmp_path / "newsdesk.env"
    p.write_text(f"# c\n\nCOGNITO_USERNAME=bot@example.com\nOTHER={SECRET}\n", encoding="utf-8")
    with pytest.raises(CredentialsError) as ei:
        common.read_env_file(p, ("COGNITO_USERNAME", "COGNITO_PASSWORD"))
    msg = str(ei.value)
    assert str(p) in msg and "COGNITO_PASSWORD" in msg and SECRET not in msg and "bot@example.com" not in msg


def test_unreadable_non_utf8_file_does_not_leak_bytes(tmp_path):
    p = tmp_path / "bad.env"
    p.write_bytes(b"COGNITO_PASSWORD=" + SECRET.encode() + b"\xff\xfe\x80")
    with pytest.raises(CredentialsError) as ei:
        common.read_env_file(p, ("COGNITO_PASSWORD",))
    assert str(p) in str(ei.value) and SECRET not in str(ei.value) and ei.value.__cause__ is None


def test_parse_splits_on_first_equals_and_ignores_comments(tmp_path):
    p = tmp_path / "x.env"
    p.write_text("# note\n\nA=b=c==\nB = \"quoted\"\nnoequals\n", encoding="utf-8")
    assert common.read_env_file(p, ("A", "B")) == {"A": "b=c==", "B": "quoted"}


def test_poster_reviewer_and_service_keys_from_files(tmp_path):
    (tmp_path / "n.env").write_text(f"COGNITO_USERNAME=newsdesk@x.com\nCOGNITO_PASSWORD={SECRET}\n")
    (tmp_path / "r.env").write_text("COGNITO_USERNAME=reviewbot@x.com\nCOGNITO_PASSWORD=pw\n")
    (tmp_path / "a.env").write_text("ANTHROPIC_API_KEY=ak\n")
    env = {"PMST_POSTER_CREDENTIALS_FILE": str(tmp_path / "n.env"),
           "PMST_REVIEWER_CREDENTIALS_FILE": str(tmp_path / "r.env"),
           "PMST_ANTHROPIC_KEY_FILE": str(tmp_path / "a.env"),
           "PMST_YOUTUBE_KEY_FILE": str(tmp_path / "missing-youtube.env")}
    assert common.poster_credentials(env) == (tmp_path / "n.env", "newsdesk@x.com", SECRET)
    assert common.reviewer_credentials(env)[1] == "reviewbot@x.com"
    assert common.anthropic_key(env) == "ak"
    assert common.anthropic_key({**env, "ANTHROPIC_API_KEY": "dev"}) == "dev"   # env override wins
    assert common.youtube_key(env) is None                                       # optional: missing file -> skipped
    assert common.youtube_key({**env, "YOUTUBE_API_KEY": "yk"}) == "yk"


def test_default_paths_are_under_dot_pmst():
    assert common.secret_path("PMST_POSTER_CREDENTIALS_FILE", "newsdesk.env", {}) == common.PMST_DIR / "newsdesk.env"
    assert common.PMST_DIR.name == ".pmst"


def test_youtube_skipped_logs_and_broken_file_still_raises(tmp_path, caplog):
    env = {"PMST_YOUTUBE_KEY_FILE": str(tmp_path / "y.env")}
    with caplog.at_level("INFO"):
        assert common.youtube_key(env) is None
    assert "skipping YouTube" in caplog.text
    (tmp_path / "y.env").write_text("OTHER=1\n")
    with pytest.raises(CredentialsError):
        common.youtube_key(env)


# ---- target selection ---------------------------------------------------------------------

def test_targets_local_and_prod():
    c = cfg()
    loc, prod = cfgmod.api_target(c, "local"), cfgmod.api_target(c, "prod")
    assert loc["base_url"] == "http://localhost:8080"
    assert prod["base_url"] == "https://q9zxosk8f9.execute-api.us-east-1.amazonaws.com/prod/api"
    assert prod["cognito_pool_id"] == "us-east-1_1dEqFgYNR" and prod["cognito_client_id"] == "7vs3hhs2v743l34d1j8jhqbnqk"
    assert prod["media_cdn"] == "https://d2f5kzshaq1nf6.cloudfront.net"
    with pytest.raises(cfgmod.ConfigError):
        cfgmod.api_target(c, "staging")


def test_build_api_uses_target_and_never_logs_password(tmp_path, monkeypatch, caplog):
    (tmp_path / "n.env").write_text(f"COGNITO_USERNAME=newsdesk@x.com\nCOGNITO_PASSWORD={SECRET}\n")
    monkeypatch.setenv("PMST_POSTER_CREDENTIALS_FILE", str(tmp_path / "n.env"))
    seen = {}

    class FakeCog:
        def __init__(self, pool, client, region=None, endpoint_url=None, **kw):
            seen.update(pool=pool, client=client, region=region, endpoint=endpoint_url)

        def authenticate(self, u, p):
            seen.update(user=u, pw=p)
            return True

    import api_integration.cognito_client as cc
    monkeypatch.setattr(cc, "CognitoClient", FakeCog)
    with caplog.at_level("INFO"):
        api = runmod.build_api(cfg(), "prod")
    assert seen["pool"] == "us-east-1_1dEqFgYNR" and seen["endpoint"] is None and seen["pw"] == SECRET
    assert api.base_url.endswith("/prod/api")
    assert SECRET not in caplog.text and "newsdesk@x.com" in caplog.text and str(tmp_path / "n.env") in caplog.text
    runmod.build_api(cfg(), "local")
    assert seen["endpoint"] == "http://localhost:9229"


def test_build_api_missing_credentials_exits_with_path_only(tmp_path, monkeypatch):
    p = tmp_path / "absent.env"
    monkeypatch.setenv("PMST_POSTER_CREDENTIALS_FILE", str(p))
    with pytest.raises(SystemExit) as ei:
        runmod.build_api(cfg(), "prod")
    assert str(p) in str(ei.value)


def test_max_posts_must_be_positive(monkeypatch):
    monkeypatch.setattr(publisher, "automation_enabled", lambda env=None: True)
    with pytest.raises(SystemExit):
        runmod.main(["--max-posts", "0"])


# ---- imageKey mapping + readiness poll --------------------------------------------------

def test_raw_key_maps_to_media_prefix():
    assert media.raw_key_to_media_key(f"uploads/raw/{UUID}.jpg") == f"media/u/{UUID}"
    assert media.raw_key_to_media_key(f"uploads/raw/{UUID.upper()}.png") == f"media/u/{UUID}"
    with pytest.raises(media.MediaError):
        media.raw_key_to_media_key("uploads/raw/not-a-uuid.jpg")


def _cfg_card_only(**over):
    return cfg(image_poll_interval_s=5, image_poll_timeout_s=90, **over)


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def test_ready_image_sets_imagekey_and_polls_thumb_webp():
    polled, api, clk = [], Api(), Clock()

    def fetch(url, max_bytes, **kw):
        if "cdn.example" not in url:
            raise OSError("offline")        # Commons lookup fails -> card
        polled.append(url)
        if len(polled) < 3:
            raise OSError("404")
        return b"x", "image/webp"
    item = media.process_article(_cfg_card_only(), article(), api, False, fetch, "https://cdn.example", clk.sleep, clk.now)
    assert item["imageKey"] == f"media/u/{UUID}" and item["image_source"] == "theme"
    assert polled[0] == f"https://cdn.example/media/u/{UUID}/thumb.webp" and len(polled) == 3
    name, ctype, size = api.uploads[0]
    assert ctype == "image/png" and name.endswith(".png") and size > 0


def test_poll_timeout_posts_without_image_and_marks_pending():
    api, clk, calls = Api(), Clock(), []

    def fetch(url, max_bytes, **kw):
        if "cdn.example" in url:
            calls.append(url)
        raise OSError("404")
    item = media.process_article(_cfg_card_only(), article(), api, False, fetch, "https://cdn.example", clk.sleep, clk.now)
    assert item["imageKey"] is None and item["image_source"] == "image_pending" and item["image_credit"] is None
    assert any("not ready on the CDN" in note for note in item["image_notes"])
    assert clk.t <= 90 and len(calls) >= 15
    payload = publisher.build_payload(cfg(), article(), item, "pending")
    assert "imageKey" not in payload


def test_no_cdn_means_image_pending():
    item = media.process_article(_cfg_card_only(), article(), Api(), False, no_net, None)
    assert item["image_source"] == "image_pending" and item["imageKey"] is None


def test_featured_image_never_sent():
    item = {"imageKey": f"media/u/{UUID}", "image_credit": "Photo: A, CC BY 4.0, via Wikimedia Commons",
            "image_source_url": "https://commons.wikimedia.org/wiki/File:A.jpg", "image_url": "https://x/y.jpg"}
    payload = publisher.build_payload(cfg(), article(), item, "pending")
    assert payload["imageKey"] == f"media/u/{UUID}" and "featuredImage" not in payload
    assert not any("http" in str(v) and k == "imageKey" for k, v in payload.items())


# ---- policy chain ------------------------------------------------------------------------

def test_og_gate_requires_image_ok_domains():
    topic = article()["topic"]
    assert media.og_candidate(cfg(), topic) is None                            # default: empty list
    assert media.og_candidate(cfg(image_ok_domains=["bbc.com"]), topic) is None  # BBC has no og image
    cand = media.og_candidate(cfg(image_ok_domains=["reuters.com"]), topic)
    assert cand["credit"] == "Photo: Reuters" and cand["page_url"] == "https://www.reuters.com/a"


def test_og_used_when_domain_cleared():
    fetched = []

    def fetch(url, max_bytes, **kw):
        fetched.append(url)
        return png_bytes(), "image/png"
    item = media.process_article(cfg(), article(), None, True, fetch)
    assert item["image_source"] == "source_image" and item["image_credit"] == "Photo: Reuters"      # any publisher, no cleared-domain list any more
    assert fetched == ["https://www.reuters.com/img.png"]      # no Commons call when the source image works


def test_og_not_fetched_when_domain_not_cleared():
    fetched = []

    def fetch(url, max_bytes, **kw):
        fetched.append(url)
        raise OSError("offline")
    item = media.process_article(cfg(), article(), None, True, fetch)
    assert item["image_source"] == "theme"       # source image fetch failed offline -> the fallbacks


def _info(lic, artist, nonfree="", restr="", mime="image/jpeg", width=2000, name="F"):
    ext = {"LicenseShortName": {"value": lic}, "Artist": {"value": artist}, "ImageDescription": {"value": "City skyline panorama"}}
    if lic.upper().startswith("CC BY"):
        ext["LicenseUrl"] = {"value": "https://creativecommons.org/licenses/by-sa/4.0"}
    if nonfree:
        ext["NonFree"] = {"value": nonfree}
    if restr:
        ext["Restrictions"] = {"value": restr}
    return {"thumburl": f"https://upload.wikimedia.org/{name}.jpg", "url": f"https://upload.wikimedia.org/o/{name}.jpg",
            "descriptionurl": f"https://commons.wikimedia.org/wiki/File:{name}.jpg", "mime": mime, "width": width,
            "extmetadata": ext}


def test_commons_license_filter_and_credit_text():
    assert all(media.commons_license_ok(x) for x in ("CC BY-SA 4.0", "CC BY 2.0", "CC0", "Public domain", "PD-old-70",
                                                      "cc-by-sa-3.0"))
    assert not any(media.commons_license_ok(x) for x in ("CC BY-NC 4.0", "CC BY-ND 2.0", "GFDL", "Fair use", "", None,
                                                         "CC BY-NC-SA 3.0"))
    assert media.commons_credit(_info("CC BY-SA 4.0", '<a href="//x">Jane Doe</a>')) == \
        ("Photo: Jane Doe, CC BY-SA 4.0 (https://creativecommons.org/licenses/by-sa/4.0), "
         "via Wikimedia Commons")
    assert media.commons_credit(_info("CC BY 4.0", "")) is None                # attribution licence needs an author
    assert media.commons_credit(_info("Public domain", "")) == "Photo: Unknown author, Public domain, via Wikimedia Commons"
    assert media.commons_credit(_info("CC BY 4.0", "J", nonfree="true")) is None
    assert media.commons_credit(_info("CC BY 4.0", "J", restr="personality")) is None


def test_commons_picks_first_free_file_uses_descriptive_ua_and_credit_in_footer():
    pages = {"1": {"index": 1, "imageinfo": [_info("CC BY-NC 4.0", "NC Guy", name="NC")]},
             "2": {"index": 2, "imageinfo": [_info("CC BY 4.0", "", name="NoAuthor")]},
             "3": {"index": 3, "imageinfo": [_info("CC BY 4.0", "Small", width=100, name="Small")]},
             "4": {"index": 4, "imageinfo": [_info("CC BY-SA 4.0", "<b>Jane Doe</b>", name="Good")]}}
    calls = []

    def fetch(url, max_bytes, **kw):
        calls.append((url, kw.get("ua")))
        if "api.php" in url:
            return json.dumps({"query": {"pages": pages}}).encode(), "application/json"
        return png_bytes(), "image/png"
    nosrc = article()
    nosrc["topic"] = dict(nosrc["topic"], sources=[dict(x, image=None, images=[]) for x in SRC])
    item = media.process_article(cfg(), nosrc, None, True, fetch)
    assert item["image_source"] == "commons"
    assert item["image_credit"] == ("Representative image: Jane Doe, CC BY-SA 4.0 (https://creativecommons.org/licenses/by-sa/4.0), "
                                    "via Wikimedia Commons")
    assert item["image_source_url"] == "https://commons.wikimedia.org/wiki/File:Good.jpg"
    assert all(ua and "https://pmstusnepal.com" in ua for _, ua in calls)       # Commons UA policy
    assert any("filetype%3Abitmap" in u or "filetype:bitmap" in u for u, _ in calls)
    content = publisher.build_payload(cfg(), article(), item, "pending")["content"]
    assert "https://creativecommons.org/licenses/by-sa/4.0" in content
    assert 'href="https://commons.wikimedia.org/wiki/File:Good.jpg"' in content
    assert content.count("via Wikimedia Commons") == 1                              # one place only


def test_card_is_1200x630_and_fallback_has_no_credit():
    img = media.make_card("A very long headline " * 12)
    assert img.size == (1200, 630)
    data, ctype, ext = media.prepare_upload(img, default_fmt="PNG")
    out = Image.open(io.BytesIO(data))
    assert out.size == (1200, 630) and ctype == "image/png" and ext == ".png"
    item = media.process_article(cfg(), article(), None, True, no_net)
    assert item["image_source"] == "theme" and item["image_credit"] is None
    content = publisher.build_payload(cfg(), article(), item, "pending")["content"]
    assert "Photo:" not in content


def test_non_allowed_types_converted_to_jpeg_and_size_cap(monkeypatch):
    gif = Image.open(io.BytesIO(png_bytes(fmt="GIF")))
    data, ctype, ext = media.prepare_upload(gif)
    assert ctype == "image/jpeg" and ext == ".jpg" and Image.open(io.BytesIO(data)).format == "JPEG"
    webp = Image.open(io.BytesIO(png_bytes(fmt="WEBP")))
    assert media.prepare_upload(webp)[1] == "image/webp"
    monkeypatch.setattr(media, "MAX_UPLOAD_BYTES", 10)
    with pytest.raises(media.MediaError):
        media.prepare_upload(gif)


def test_branded_layout_only_for_photos_keeps_photo_pixels():
    photo = Image.new("RGB", (800, 500), (1, 2, 3))
    framed = media.branded_layout(photo, "Photo: X")
    border = max(6, 800 // 100)
    assert framed.getpixel((border + 5, border + 5)) == (1, 2, 3) and framed.size[0] == 800 + 2 * border


def test_policy_none_does_nothing():
    item = media.process_article(cfg(image_policy="none"), article(), Api(), False, no_net)
    assert item["image_source"] == "none" and item["imageKey"] is None


# ---- summary -------------------------------------------------------------------------------

def test_summary_has_target_posted_and_image_sources(tmp_path):
    ctx = RunContext("s1", cfg(), tmp_path)
    ctx.write("media", {"items": [{"topic": "T1", "image_source": "commons"}, {"topic": "T2", "image_source": "image_pending"}]})
    ctx.write("publish", {"results": [{"topic": "T1", "result": "posted", "slug": "s-1", "id": 7, "status": "pending",
                                       "image_notes": ["image: first choice failed"]},
                                      {"topic": "T2", "result": "duplicate", "slug": "s-2"}]})
    runmod.write_summary(ctx, SimpleNamespace(spent=0.25), 0, "prod")
    doc = json.loads((ctx.run_dir / "summary.json").read_text())
    assert doc["target"] == "prod" and doc["spent_usd"] == 0.25
    assert doc["posted"] == [{"id": 7, "slug": "s-1", "status": "pending", "image_notes": ["image: first choice failed"]}]
    assert doc["images"][0]["reasons"] == ["image: first choice failed"]
    assert [i["image_source"] for i in doc["images"]] == ["commons", "image_pending"] and doc["image_pending"] == 1
