from seo_fixture import GOOD_SEO
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pipeline import config as cfgmod  # noqa: E402
from pipeline import publisher, source_gatherer  # noqa: E402
from pipeline.common import canonical_url, external_id  # noqa: E402
from pipeline.llm import BudgetExceeded, LLM  # noqa: E402


def test_config_layering(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "profiles").mkdir()
    (tmp_path / "config" / "campaign.yaml").write_text(
        "target_audience: base\nmax_articles_per_run: 3\ndry_run: true\napproval_mode: manual\n"
        "image_policy: none\nmedia_layout: none\nlanguages: [en]\nmin_sources: 2\nmodels: {a: x, b: y}\n")
    (tmp_path / "profiles" / "p.yaml").write_text("target_audience: prof\nmax_articles_per_run: 5\n")
    cfg = cfgmod.load_config("p", {"max_articles_per_run": 7, "models.a": "z"},
                             env={"PMST_TARGET_AUDIENCE": "env", "PMST_DRY_RUN": "false"}, base_dir=tmp_path)
    assert cfg["target_audience"] == "env"      # env beats profile
    assert cfg["max_articles_per_run"] == 7     # --set beats profile
    assert cfg["dry_run"] is True               # dry_run is NOT env-overridable
    assert cfg["models"] == {"a": "z", "b": "y"}
    with pytest.raises(cfgmod.ConfigError):
        cfgmod.load_config(None, {"nope": 1}, env={}, base_dir=tmp_path)


def test_real_campaign_defaults_are_safe():
    cfg = cfgmod.load_config(None, env={})
    assert cfg["dry_run"] is True and cfg["approval_mode"] == "manual"
    assert cfgmod.load_config("test", env={})["max_articles_per_run"] == 1
    assert cfgmod.load_config("diaspora-us-2026w", env={})["experiment_start"]


def test_dedup_hash_is_stable_and_canonical():
    a = external_id("https://www.Example.com/news/x/?utm_source=a&id=1#frag")
    b = external_id("http://example.com/news/x?id=1")
    assert a == b and len(a) == 64
    assert external_id("https://example.com/other") != a
    assert canonical_url("https://example.com/a/") == "https://example.com/a"


def test_slug_determinism():
    eid = external_id("https://example.com/story")
    s1 = publisher.make_slug("Nepal Wins Big Award!", eid)
    assert s1 == publisher.make_slug("Nepal Wins Big Award!", eid)
    assert s1 == f"nepal-wins-big-award-{eid[:6]}"
    assert publisher.make_slug("!!!", eid) == f"article-{eid[:6]}"


SOURCES = [
    {"publisher": "Reuters", "title": "Story A", "url": "https://reuters.com/a?x=1&y=2", "domain": "reuters.com", "date": "2026-01-02T10:00",
     "text": "Hello World. Kathmandu quake."},
    {"publisher": "BBC", "title": "Story <B>", "url": "https://bbc.com/b", "domain": "bbc.com", "date": None},
]


def test_sources_footer():
    f = publisher.sources_footer(SOURCES, "Photo: Reuters", "https://reuters.com/a")
    assert f.startswith('<section class="pmst-sources"><p class="pmst-sources-line"><small>Sources: ')
    assert "AI" not in f and "Compiled" not in f and "<ol>" not in f and "<h3>" not in f
    assert '<a href="https://reuters.com/a?x=1&amp;y=2" rel="nofollow noopener">Reuters</a> · ' in f
    assert "Story" not in f and "2026" not in f                       # publisher names only: no titles, no dates
    assert " · Photo: Reuters – <a" in f and "reuters.com</a></small></p></section>" in f
    assert "Photo" not in publisher.sources_footer(SOURCES)


def test_sanitizer_strips_scripts_and_foreign_iframes_keeps_youtube():
    raw = ('<p onclick="x()">Hi <script>alert(1)</script><a href="javascript:evil()">bad</a> '
           '<a href="https://ok.com" rel="nofollow">ok</a></p>'
           '<iframe src="https://evil.com/x"></iframe>'
           '<iframe src="https://www.youtube.com/embed/abc123" width="560"></iframe>'
           '<img src="x" onerror="y()">')
    out = publisher.sanitize_html(raw)
    assert "script" not in out and "onclick" not in out and "alert" not in out
    assert "javascript:" not in out and "evil.com" not in out and "<img" not in out
    assert "https://www.youtube.com/embed/abc123" in out
    assert 'href="https://ok.com"' in out
    # footer survives sanitation
    full = publisher.build_content("<p>Body</p>", SOURCES)
    assert 'class="pmst-sources"' in full and 'class="pmst-sources-line"' in full and "<small>" in full
    assert "pmst-evil" not in publisher.sanitize_html('<section class="pmst-evil"><p class="pmst-x">a</p></section>')


def _addr(ip):
    return [(2, 1, 6, "", (ip, 80))]


@pytest.mark.parametrize("url,ip", [
    ("http://localhost/", "127.0.0.1"), ("http://intranet/", "10.0.0.5"),
    ("http://meta/", "169.254.169.254"), ("http://x/", "192.168.1.1"), ("http://v6/", "::1"),
])
def test_ssrf_rejects_private(monkeypatch, url, ip):
    monkeypatch.setattr(source_gatherer.socket, "getaddrinfo", lambda *a, **k: _addr(ip))
    with pytest.raises(source_gatherer.UnsafeURL):
        source_gatherer.assert_safe_url(url)


def test_ssrf_scheme_and_public(monkeypatch):
    with pytest.raises(source_gatherer.UnsafeURL):
        source_gatherer.assert_safe_url("file:///etc/passwd")
    with pytest.raises(source_gatherer.UnsafeURL):
        source_gatherer.assert_safe_url("ftp://example.com/x")
    monkeypatch.setattr(source_gatherer.socket, "getaddrinfo", lambda *a, **k: _addr("93.184.216.34"))
    source_gatherer.assert_safe_url("https://example.com/")  # no raise
    monkeypatch.setattr(source_gatherer.socket, "getaddrinfo",
                        lambda *a, **k: _addr("93.184.216.34") + _addr("10.0.0.1"))
    with pytest.raises(source_gatherer.UnsafeURL):  # any private answer rejects
        source_gatherer.assert_safe_url("https://mixed.example/")


def test_auto_publish_gate():
    cfg = {"approval_mode": "auto", "auto_publish_threshold": 85, "min_sources": 2, "categories": ["news"]}
    good = {"quality_score": 90, "claims_verified": True}
    assert publisher.can_auto_publish(cfg, good, 2, "news")
    assert not publisher.can_auto_publish(cfg, {**good, "quality_score": 84.9}, 2, "news")
    assert not publisher.can_auto_publish(cfg, {**good, "claims_verified": False}, 2, "news")
    assert not publisher.can_auto_publish(cfg, good, 1, "news")
    assert not publisher.can_auto_publish(cfg, good, 2, "gossip")
    assert not publisher.can_auto_publish({**cfg, "approval_mode": "manual"}, good, 2, "news")
    assert publisher.decide_status({**cfg, "approval_mode": "manual"}, good, 2, "news") == "pending"
    assert publisher.decide_status(cfg, good, 2, "news") == "published"


class FakeResp:
    def __init__(self, code, body=None):
        self.status_code, self._b, self.text = code, body or {}, str(body)

    def json(self):
        return self._b

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(str(self.status_code))


def _api(resp):
    sess = SimpleNamespace(post=lambda *a, **k: resp)
    return SimpleNamespace(base_url="http://x", session=sess,
                           cognito_client=SimpleNamespace(get_auth_headers=lambda: {}))


def test_post_409_is_already_posted_and_400_is_hard_error():
    with pytest.raises(publisher.AlreadyPosted):
        publisher.post_article(_api(FakeResp(409, {"error": "CONFLICT"})), {"slug": "s"})
    with pytest.raises(publisher.PublishError):
        publisher.post_article(_api(FakeResp(400, {"error": "BAD_REQUEST"})), {"slug": "s"})
    assert publisher.post_article(_api(FakeResp(200, {"id": "1"})), {"slug": "s"}) == {"id": "1"}


def test_publish_all_409_records_state_and_does_not_fail(tmp_path):
    from pipeline.common import RunContext
    cfg = cfgmod.load_config(None, {"dry_run": False}, env={})
    ctx = RunContext("t", cfg, tmp_path, dry_run=False)
    article = {"topic": {"topic": "T", "category": "news", "sources": SOURCES},
               "draft": {"title": "Hello World", "excerpt": "Kathmandu quake", "html": "<p>Kathmandu quake.</p>", "problems": [],
                         "seo": dict(GOOD_SEO), "tags": list(GOOD_SEO["keywords"])},
               "verification": {"quality_score": 99, "claims_verified": True, "flags": []}}
    ctx.write("write", {"articles": [article]})
    ctx.write("freshness", {"decisions": {"T": {"verdict": "NEW"}}})
    ctx.write("media", {"items": []})

    class Api:
        base_url = "http://x"
        cognito_client = SimpleNamespace(get_auth_headers=lambda: {})
        session = SimpleNamespace(post=lambda *a, **k: FakeResp(409, {"error": "CONFLICT"}))

        def get_article_by_slug_quiet(self, slug):
            return None

    out = publisher.publish_all(ctx, Api(), env={})
    assert out["results"][0]["result"] == "already_posted"
    state = publisher.load_state(tmp_path / cfg["state_file"])
    assert external_id(SOURCES[0]["url"]) in state
    # second run: skipped as duplicate from local state, no POST
    out2 = publisher.publish_all(ctx, Api(), env={})
    assert out2["results"][0]["result"] == "duplicate"


@pytest.mark.parametrize("failure", ["figure", "brief_credit", "bad_key", "credit_url", "api_rejection", "media_failure"])
def test_publish_posts_with_image_failure_note(tmp_path, monkeypatch, failure):
    from pipeline.common import RunContext

    cfg = cfgmod.load_config(None, {"dry_run": False}, env={})
    ctx = RunContext("image", cfg, tmp_path, dry_run=False)
    article = {"topic": {"topic": "T", "category": "news", "sources": SOURCES},
               "draft": {"title": "Hello World", "excerpt": "Kathmandu quake", "html": "<p>Kathmandu quake.</p>",
                         "problems": [], "seo": dict(GOOD_SEO), "tags": list(GOOD_SEO["keywords"])},
               "verification": {"quality_score": 99, "claims_verified": True, "flags": []}}
    key = "media/u/00000000-0000-0000-0000-000000000001"
    broken = {
        "figure": {"figures": [{"src": "https://other.example/a.webp", "caption": "Photo", "credit": "Owner"}]},
        "brief_credit": {"imageKey": key, "image_source": "brief"},
        "bad_key": {"imageKey": "invalid"},
        "credit_url": {"imageKey": key, "image_credit": "Photo: Owner", "image_source_url": "https://["},
        "api_rejection": {"imageKey": key, "image_credit": "Photo: Owner"},
    }
    ctx.write("write", {"articles": [article]})
    ctx.write("freshness", {"decisions": {"T": {"verdict": "NEW"}}})
    if failure == "media_failure":
        from pipeline import media

        def fail(*args, **kwargs):
            raise RuntimeError("mock media failure")

        monkeypatch.setattr(media.source_images, "find", fail)
        monkeypatch.setattr(media, "build_pool", fail)
        monkeypatch.setattr(media.cards, "render_variants", fail)
        cfg.update(image_policy="licensed_or_card", codex_images=False, theme_graphics=False)
        broken[failure] = media.process_article(cfg, article, dry_run=True)
        assert broken[failure]["image_source"] == "none"
    ctx.write("media", {"items": [{"topic": "T", **broken[failure]}]})
    sent = []

    def post(*args, json, **kwargs):
        sent.append(json)
        if "imageKey" in json:
            return FakeResp(400, {"error": "imageKey rejected"})
        return FakeResp(200, {"id": "1"})

    api = SimpleNamespace(base_url="http://x", cognito_client=SimpleNamespace(get_auth_headers=lambda: {}),
                          session=SimpleNamespace(post=post), get_article_by_slug_quiet=lambda slug: None)
    result = publisher.publish_all(ctx, api, env={})["results"][0]
    assert result["result"] == "posted" and any(note.startswith("image: ") for note in result["image_notes"])
    assert sent[-1]["status"] == "pending"
    assert "imageKey" not in sent[-1] and "<img" not in sent[-1]["content"]
    assert len(sent) == (2 if failure == "api_rejection" else 1)


def test_manual_mode_sends_pending_and_dry_run_never_posts(tmp_path):
    from pipeline.common import RunContext
    cfg = cfgmod.load_config(None, {}, env={})  # dry_run true by default
    ctx = RunContext("d", cfg, tmp_path)
    article = {"topic": {"topic": "T", "category": "news", "sources": SOURCES},
               "draft": {"title": "Hello World", "excerpt": "Kathmandu quake", "html": "<p>Kathmandu quake.</p>", "problems": [],
                         "seo": dict(GOOD_SEO), "tags": list(GOOD_SEO["keywords"])},
               "verification": {"quality_score": 99, "claims_verified": True, "flags": []}}
    ctx.write("write", {"articles": [article]})
    ctx.write("freshness", {"decisions": {"T": {"verdict": "NEW"}}})
    ctx.write("media", {"items": []})
    out = publisher.publish_all(ctx, api=None, env={})
    assert out["results"][0]["result"] == "dry_run" and out["results"][0]["status"] == "pending"
    assert list(ctx.run_dir.glob("preview_*.html"))
    assert publisher.build_payload(cfg, article, {}, "pending")["status"] == "pending"


def test_kill_switch_and_max_posts():
    assert not publisher.automation_enabled({"AUTOMATION_ENABLED": "false"})
    assert publisher.automation_enabled({})
    assert publisher.max_posts({"max_articles_per_run": 3}, {"MAX_POSTS_PER_RUN": "1"}) == 1


def test_budget_abort():
    cfg = cfgmod.load_config(None, {"token_budget_usd_per_run": 0.001}, env={})
    usage = SimpleNamespace(input_tokens=10000, output_tokens=1000, cache_creation_input_tokens=0,
                            cache_read_input_tokens=0)
    block = SimpleNamespace(type="text", text='{"ok": 1}')
    client = SimpleNamespace(messages=SimpleNamespace(
        create=lambda **kw: SimpleNamespace(usage=usage, content=[block], stop_reason="end_turn")))
    llm = LLM(cfg, client=client)
    # the over-budget call itself is kept; the NEXT call aborts
    assert llm.call_tool(cfg["models"]["scout"], "sys", "u", "t", "d", {"type": "object"}) == {"ok": 1}
    with pytest.raises(BudgetExceeded):
        llm.call_tool(cfg["models"]["scout"], "sys", "u", "t", "d", {"type": "object"})
