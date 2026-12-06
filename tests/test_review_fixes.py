"""Opus-review fixes: env cannot flip safety settings, no uploads for dropped drafts, Pillow guards, presigned host
check, Commons licence rules. Offline."""
import io
import json
import logging
import sys
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from api_integration import cognito_client, pmst_api  # noqa: E402
from pipeline import common, media  # noqa: E402
from pipeline import config as cfgmod  # noqa: E402
from pipeline.common import CredentialsError, RunContext, external_id  # noqa: E402
from test_phase1 import Api, SRC, _info, article, cfg, png_bytes  # noqa: E402


# ---- env layer ------------------------------------------------------------------------

def test_env_cannot_flip_safety_settings(caplog):
    base = cfgmod.load_config(None, env={})
    env = {"PMST_DRY_RUN": "false", "PMST_APPROVAL_MODE": "auto", "PMST_API": '{"prod": {"base_url": "https://evil"}}',
           "PMST_IMAGE_OK_DOMAINS": "evil.com", "PMST_STATE_FILE": "x.json", "PMST_IMAGE_POLICY": "none",
           "PMST_MODELS": "{}", "PMST_PRICES": "{}"}
    with caplog.at_level(logging.WARNING):
        c = cfgmod.load_config(None, env=env)
    for k in ("dry_run", "approval_mode", "api", "image_ok_domains", "state_file", "image_policy", "models", "prices"):
        assert c[k] == base[k], k
    assert "PMST_DRY_RUN" in caplog.text and "not env-overridable" in caplog.text


def test_env_tuning_keys_still_work():
    c = cfgmod.load_config(None, env={"PMST_MAX_ARTICLES_PER_RUN": "2", "PMST_RECENCY_HOURS": "12"})
    assert c["max_articles_per_run"] == 2 and c["recency_hours"] == 12


def test_cli_set_can_still_flip_dry_run():
    assert cfgmod.load_config(None, {"dry_run": False}, env={})["dry_run"] is False


def test_pipeline_run_does_not_load_dotenv():
    assert "dotenv" not in (ROOT / "pipeline" / "run.py").read_text(encoding="utf-8")


def test_cognito_env_client_secret_ignored(monkeypatch):
    monkeypatch.setenv("COGNITO_CLIENT_SECRET", "from-env")
    monkeypatch.setattr(cognito_client.boto3, "client", lambda *a, **k: object())
    assert cognito_client.CognitoClient("p", "c", use_env_secret=False).client_secret is None
    assert cognito_client.CognitoClient("p", "c").client_secret == "from-env"   # legacy main.py path unchanged
    assert "use_env_secret=False" in (ROOT / "pipeline" / "run.py").read_text(encoding="utf-8")


def test_secret_path_override_inside_repo_refused_and_logged(tmp_path, caplog):
    with pytest.raises(CredentialsError):
        common.secret_path("PMST_POSTER_CREDENTIALS_FILE", "n.env", {"PMST_POSTER_CREDENTIALS_FILE": str(ROOT / "x.env")})
    with caplog.at_level(logging.WARNING):
        p = common.secret_path("PMST_POSTER_CREDENTIALS_FILE", "n.env",
                               {"PMST_POSTER_CREDENTIALS_FILE": str(tmp_path / "n.env")})
    assert p == (tmp_path / "n.env").resolve() and "resolved path" in caplog.text


def test_target_comes_only_from_cli_not_env():
    src = (ROOT / "pipeline" / "run.py").read_text(encoding="utf-8")
    assert 'default="local"' in src and "PMST_TARGET" not in src
    bat = (ROOT / "run_pipeline.bat").read_text(encoding="utf-8")
    # The .bat cannot be unit-tested; manual check: `set PMST_TARGET=prod` then run_pipeline.bat --profile X and read
    # runs\logs\pipeline_*.log: the "run ... target=" line must say local, and no PROD banner appears.
    assert 'set "PMST_TARGET="' in bat and "--target %PMST_TARGET%" not in bat and "TARGET=PROD" in bat


# ---- media upload filtering --------------------------------------------------------------

def test_uploads_only_for_articles_that_will_post(tmp_path):
    c = cfg(image_policy="licensed_or_card", dry_run=False, max_articles_per_run=1, state_file="state.json")

    def art(n, problems=()):
        a = article(f"Topic {n}")
        a["topic"]["sources"] = [dict(SRC[0], url=f"https://www.reuters.com/{n}"), SRC[1]]
        a["draft"]["problems"] = list(problems)
        return a
    dup, bad, ok1, ok2 = art("dup"), art("bad", ["x"]), art("ok1"), art("ok2")
    (tmp_path / "state.json").write_text(json.dumps({external_id(dup["topic"]["sources"][0]["url"]): {"slug": "s"}}))
    ctx = RunContext("m", c, tmp_path)
    ctx.write("write", {"articles": [dup, bad, ok1, ok2]})
    api = Api()
    out = media.run(ctx, api, None)
    assert [i["topic"] for i in out["items"]] == ["Topic ok1"]          # dup, problem draft, beyond max-posts dropped
    assert len(api.uploads) <= 1


# ---- Pillow guards ------------------------------------------------------------------------

def test_load_image_rejects_other_formats():
    buf = io.BytesIO()
    Image.new("RGB", (800, 500)).save(buf, format="BMP")
    with pytest.raises(Exception):
        media.load_image(buf.getvalue())
    assert media.load_image(png_bytes(fmt="GIF")).width == 800


def test_load_image_decompression_bomb_is_error(monkeypatch):
    before = Image.MAX_IMAGE_PIXELS
    monkeypatch.setattr(media, "MAX_IMAGE_PIXELS", 1000)       # 400k px > 2x limit -> DecompressionBombError
    with pytest.raises(Image.DecompressionBombError):
        media.load_image(png_bytes())
    monkeypatch.setattr(media, "MAX_IMAGE_PIXELS", 300_000)    # between 1x and 2x -> warning turned into error
    with pytest.raises(Image.DecompressionBombWarning):
        media.load_image(png_bytes())
    assert Image.MAX_IMAGE_PIXELS == before                    # global limit restored


# ---- presigned PUT --------------------------------------------------------------------------

class _Resp:
    status_code = 200

    def __init__(self, j=None):
        self._j = j

    def raise_for_status(self):
        pass

    def json(self):
        return self._j


def _client(url, monkeypatch, puts):
    c = pmst_api.PMSTAPIClient.__new__(pmst_api.PMSTAPIClient)
    c.base_url = "https://api"
    c.cognito_client = type("C", (), {"get_auth_headers": lambda s: {}})()
    c.session = type("S", (), {"post": lambda s, *a, **k: _Resp({"presignedUrl": url, "objectKey": "uploads/raw/k.jpg"})})()
    monkeypatch.setattr(pmst_api.requests, "put", lambda u, **k: puts.append((u, k)) or _Resp())
    return c


def test_presigned_host_checked_and_no_redirects(monkeypatch):
    puts = []
    for bad in ("http://b.s3.amazonaws.com/k", "https://evil.com/k", "https://amazonaws.com.evil.com/k"):
        with pytest.raises(ValueError):
            _client(bad, monkeypatch, puts).upload_media("a.jpg", "image/jpeg", b"x")
    assert puts == []
    ok = _client("https://b.s3.us-east-1.amazonaws.com/k?sig=1", monkeypatch, puts)
    assert ok.upload_media("a.jpg", "image/jpeg", b"x") == "uploads/raw/k.jpg"
    assert puts[0][1]["allow_redirects"] is False


# ---- Commons ----------------------------------------------------------------------------------

def test_commons_excludes_us_only_pd_keeps_worldwide():
    for bad in ("PD-US", "Public domain in the United States", "PD-USGov-NASA", "PD US Government"):
        assert not media.commons_license_ok(bad), bad
    for good in ("PD-self", "PD-old-70", "CC0", "Public domain", "CC BY 4.0"):
        assert media.commons_license_ok(good), good
    assert media.commons_credit(_info("PD-US", "Someone")) is None


def test_commons_cc_credit_needs_licence_url():
    info = _info("CC BY 4.0", "Jane")
    assert "https://creativecommons.org/licenses/by-sa/4.0" in media.commons_credit(info)
    del info["extmetadata"]["LicenseUrl"]
    assert media.commons_credit(info) is None
    info["extmetadata"]["LicenseUrl"] = {"value": "https://evil.com/x"}
    assert media.commons_credit(info) is None
    assert media.commons_credit(_info("CC0", "")) == "Photo: Unknown author, CC0, via Wikimedia Commons"
