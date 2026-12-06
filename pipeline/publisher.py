"""Stage 5: dedupe, sanitize, append Sources footer, POST as pending (or published only when the auto gate passes).

Never calls DELETE. 409 (duplicate slug) is treated as already posted; 400 is a hard error.
"""
import html as htmllib
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from . import freshness
import bleach
import requests
from bs4 import BeautifulSoup
from slugify import slugify

from .common import canonical_url, external_id, registrable_domain, sha256_hex

log = logging.getLogger(__name__)

AI_DISCLOSURE = "Compiled with AI assistance from the sources below."
YT_EMBED = re.compile(r"^https://www\.(youtube|youtube-nocookie)\.com/embed/[\w-]+(\?[\w=&%-]*)?$")
ALLOWED_TAGS = ["p", "h2", "h3", "h4", "ul", "ol", "li", "blockquote", "strong", "em", "b", "i", "br", "a",
                "section", "iframe"]
ALLOWED_PROTOCOLS = ["http", "https"]


POSTER_STATUS = "pending"  # the newsdesk poster never sends anything else


class PublishError(RuntimeError):
    """Hard failure (e.g. API 400)."""


class AlreadyPosted(Exception):
    pass


def _iframe_src_ok(tag: str, name: str, value: str) -> bool:
    if name == "src":
        return bool(YT_EMBED.match(value))
    return name in ("width", "height", "allowfullscreen", "frameborder", "allow", "title")


def _attr_filter(tag: str, name: str, value: str) -> bool:
    if tag == "iframe":
        return _iframe_src_ok(tag, name, value)
    if tag == "a":
        return name in ("href", "rel", "title")
    if tag in ("section", "p"):
        return name == "class" and value.startswith("pmst-")
    return False


def sanitize_html(raw: str) -> str:
    """Remove scripts/styles and any iframe that is not a YouTube embed, then bleach with a tag/attr allowlist."""
    soup = BeautifulSoup(raw or "", "lxml")
    for t in soup(["script", "style", "object", "embed", "form", "link", "meta"]):
        t.decompose()
    for fr in soup.find_all("iframe"):
        if not YT_EMBED.match(fr.get("src", "")):
            fr.decompose()
    body = "".join(str(c) for c in (soup.body.contents if soup.body else soup.contents))
    cleaned = bleach.clean(body, tags=ALLOWED_TAGS, attributes=_attr_filter, protocols=ALLOWED_PROTOCOLS, strip=True)
    return cleaned


def make_slug(title: str, ext_id: str) -> str:
    base = slugify(title, max_length=80, word_boundary=True) or "article"
    return f"{base}-{ext_id[:6]}"


def sources_footer(sources: List[Dict[str, Any]], image_credit: Optional[str] = None,
                   image_source_url: Optional[str] = None, publisher_for_image: Optional[str] = None) -> str:
    items = []
    for s in sources:
        label = htmllib.escape(f"{s.get('publisher') or s['domain']} – {s.get('title') or s['url']}")
        date = f" ({htmllib.escape(str(s['date'])[:10])})" if s.get("date") else ""
        if s.get("via"):  # syndicated wire copy: cite the kept member only, credit the wire
            date += f" (via {htmllib.escape(str(s['via']))})"
        items.append(f'<li><a href="{htmllib.escape(s["url"], quote=True)}" rel="nofollow noopener">{label}</a>{date}</li>')
    img = ""
    if image_credit:  # the single place image attribution is rendered (og / Commons; cards carry none)
        link = ""
        if image_source_url:
            link = (f' – <a href="{htmllib.escape(image_source_url, quote=True)}" rel="nofollow noopener">'
                    f'{htmllib.escape(urlparse(image_source_url).hostname or registrable_domain(image_source_url))}</a>')
        img = f'<p>{htmllib.escape(image_credit)}{link}</p>'
    return (f'<section class="pmst-sources"><h3>Sources</h3>'
            f'<p class="pmst-ai-disclosure">{AI_DISCLOSURE}</p><ol>{"".join(items)}</ol>{img}</section>')


def build_content(draft_html: str, sources: List[Dict[str, Any]], image_credit=None, image_source_url=None) -> str:
    return sanitize_html(draft_html + sources_footer(sources, image_credit, image_source_url))


def can_auto_publish(cfg: Dict[str, Any], verification: Dict[str, Any], n_independent_sources: int,
                     category: str) -> bool:
    """All conditions must hold; anything else falls back to pending."""
    return (
        cfg["approval_mode"] == "auto"
        and float(verification.get("quality_score", 0)) >= float(cfg["auto_publish_threshold"])
        and bool(verification.get("claims_verified"))
        and n_independent_sources >= int(cfg["min_sources"])
        and category in cfg["categories"]
    )


def decide_status(cfg, verification, n_sources, category) -> str:
    """Gate for the future reviewer only. publish_all does NOT call this: the poster always sends pending."""
    return "published" if can_auto_publish(cfg, verification, n_sources, category) else "pending"


def automation_enabled(env=None) -> bool:
    env = os.environ if env is None else env
    return str(env.get("AUTOMATION_ENABLED", "true")).strip().lower() not in ("false", "0", "no", "off")


def max_posts(cfg: Dict[str, Any], env=None) -> int:
    env = os.environ if env is None else env
    limit = int(cfg["max_articles_per_run"])
    raw = env.get("MAX_POSTS_PER_RUN")
    if raw and raw.strip().isdigit():
        limit = min(limit, int(raw))
    return limit


# ---- local posted-state -----------------------------------------------------------

def load_state(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def mark_posted(path: Path, ext_id: str, slug: str, status: str) -> None:
    state = load_state(path)
    state[ext_id] = {"slug": slug, "status": status, "at": datetime.now(timezone.utc).isoformat()}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


# ---- API posting ----------------------------------------------------------------------

def post_article(api, payload: Dict[str, Any]) -> Dict[str, Any]:
    """POST /articles. Raises AlreadyPosted on 409 and PublishError on 400 / other failures."""
    headers = api.cognito_client.get_auth_headers()
    r = api.session.post(f"{api.base_url}/articles", json=payload, headers=headers, timeout=30)
    if r.status_code == 409:
        raise AlreadyPosted(payload["slug"])
    if r.status_code == 400:
        raise PublishError(f"API rejected article (400): {r.text[:300]}")
    try:
        r.raise_for_status()
    except requests.HTTPError as e:
        raise PublishError(f"POST /articles failed: {e}") from e
    return r.json()


def article_ext_id(topic: Dict[str, Any]) -> str:
    """Dedupe key. A follow-up gets its own key (so it is not blocked by the earlier article's URL)."""
    fu = topic.get("follow_up")
    url = topic["sources"][0]["url"]
    return sha256_hex(f"{canonical_url(url)}|update|{fu['prior_slug']}") if fu else external_id(url)


def follow_up_slug(title: str, ext: str, fu: Dict[str, Any]) -> str:
    slug = f"{make_slug(title, ext)}-update-{datetime.now(timezone.utc).strftime('%Y%m%d')}"[:600]
    return slug if slug != fu["prior_slug"] else slug + "-2"


def build_payload(cfg, article, media, status) -> Dict[str, Any]:
    topic, draft = article["topic"], article["draft"]
    sources = topic["sources"]
    ext = article_ext_id(topic)
    content = build_content(draft["html"], sources, media.get("image_credit"), media.get("image_source_url"))
    seo = draft["seo"]
    payload = {
        "title": draft["title"][:500],
        "slug": make_slug(draft["title"], ext)[:600] if not topic.get("follow_up") else follow_up_slug(draft["title"], ext, topic["follow_up"]),
        "excerpt": draft["excerpt"][:300],
        "content": content,
        "category": topic["category"],
        "status": status,  # always explicit: an admin-role bot would otherwise get whatever default applies
        "seoTitle": seo["title"][:70],
        "seoDescription": seo["description"][:160],
        "seoFocusKeyword": seo["focus_keyword"][:100],
    }
    if media.get("imageKey"):
        payload["imageKey"] = media["imageKey"]
    if media.get("youtubeLink"):
        payload["youtubeLink"] = media["youtubeLink"]
    return payload


def preview_html(payload: Dict[str, Any], meta: Dict[str, Any]) -> str:
    return (f"<!doctype html><meta charset='utf-8'><title>{htmllib.escape(payload['title'])}</title>"
            f"<pre style='background:#eee;padding:8px'>{htmllib.escape(json.dumps(meta, indent=2, ensure_ascii=False))}</pre>"
            f"<h1>{htmllib.escape(payload['title'])}</h1><p><em>{htmllib.escape(payload['excerpt'])}</em></p>"
            f"{payload['content']}")


def refused_preview_html(payload: Dict[str, Any], reasons: List[str], verification: Optional[Dict[str, Any]]) -> str:
    """Dry-run only: the draft with a red banner. Never used for posting."""
    v = verification or {}
    items = [f"gate: {r}" for r in reasons]
    items += [f"failing claim {c.get('index')} ({c.get('verdict')}): {c.get('note')}" for c in v.get("failing_claims", [])]
    items += [str(f) for f in v.get("flags", [])]
    lis = "".join(f"<li>{htmllib.escape(str(i))}</li>" for i in items)
    banner = ("<div style='background:#c00;color:#fff;padding:12px;font:bold 18px sans-serif'>"
              f"REFUSED &mdash; not publishable<ul style='font-weight:normal;font-size:14px'>{lis}</ul></div>")
    return preview_html(payload, {"refused": True, "quality_score": v.get("quality_score")}).replace("<pre", banner + "<pre", 1)


def gate_check(cfg: Dict[str, Any], article: Dict[str, Any], decisions: Dict[str, Any], payload: Dict[str, Any],
               allow: Dict[str, int]) -> Optional[str]:
    """Mandatory publish gates. Returns the refusal reason, or None when every gate passes."""
    topic = article["topic"]
    d = decisions.get(topic["topic"])
    if not isinstance(d, dict) or d.get("verdict") not in ("NEW", "FOLLOW_UP"):
        return "no freshness verdict (NEW/FOLLOW_UP)"
    from .common import allow_lookup
    max_tier = int(cfg["max_trust_tier"])
    sources = topic.get("sources") or []
    bad = [s.get("domain") for s in sources
           if (m := allow_lookup(s.get("url") or s.get("domain") or "", allow)) is None or m[1] > max_tier]
    if bad:
        return f"sources not on the allowlist: {sorted(set(map(str, bad)))}"
    groups = min(len({s.get("domain") for s in sources}), int(topic.get("independent_groups", len(sources))))
    if groups < int(cfg["min_sources"]):
        return f"{groups} independent syndication group(s) < min_sources {cfg['min_sources']}"
    v = article.get("verification")
    if not v or not v.get("claims_verified") or v.get("follow_up_rejected"):
        return "verifier result missing or not passed"
    content = payload.get("content") or ""
    if 'class="pmst-sources"' not in content or AI_DISCLOSURE not in content:
        return "sources footer / AI disclosure missing"
    if payload.get("status") != POSTER_STATUS:
        return f"status must be {POSTER_STATUS!r}"
    return None


def publish_all(ctx, api=None, env=None) -> Dict[str, Any]:
    cfg = ctx.cfg
    results = []
    refusals: List[Dict[str, Any]] = []
    if not automation_enabled(env):
        out = {"results": [], "skipped": "AUTOMATION_ENABLED is false"}
        ctx.write("publish", out)
        return out
    if cfg.get("approval_mode") == "auto":
        log.warning("approval_mode=auto is configured, but auto-publish belongs to the (future) reviewer; "
                    "the poster still sends status=%r", POSTER_STATUS)
    state_path = ctx.root / cfg["state_file"]
    state = load_state(state_path)
    media_items = {m["topic"]: m for m in ctx.read("media")["items"]}
    from .source_gatherer import build_allowlist
    allow = build_allowlist(cfg)
    decisions = ctx.read("freshness")["decisions"] if ctx.has("freshness") else {}
    limit = max_posts(cfg, env)
    posted = 0
    for article in ctx.read("write")["articles"]:
        topic = article["topic"]
        ext = article_ext_id(topic)
        if article["draft"].get("problems"):
            if ctx.dry_run:
                pl = build_payload(cfg, article, media_items.get(topic["topic"], {}), POSTER_STATUS)
                (ctx.run_dir / f"preview_{pl['slug']}.html").write_text(
                    refused_preview_html(pl, [str(p) for p in article["draft"]["problems"]], article.get("verification")),
                    encoding="utf-8")
            results.append({"topic": topic["topic"], "result": "skipped", "reason": article["draft"]["problems"]})
            continue
        if ext in state:
            results.append({"topic": topic["topic"], "result": "duplicate", "external_id": ext, "slug": state[ext]["slug"]})
            continue
        if posted >= limit:
            results.append({"topic": topic["topic"], "result": "skipped", "reason": "MAX_POSTS_PER_RUN reached"})
            continue
        n_dom = len({s["domain"] for s in topic["sources"]})
        status = POSTER_STATUS  # the poster never publishes; auto-publish belongs to the (future) reviewer
        payload = build_payload(cfg, article, media_items.get(topic["topic"], {}), status)
        slug = payload["slug"]
        why = gate_check(cfg, article, decisions, payload, allow)
        if why:
            log.warning("publish gate refused %r: %s", topic["topic"], why)
            refusals.append({"topic": topic["topic"], "reason": why})
            if ctx.dry_run:
                (ctx.run_dir / f"preview_{slug}.html").write_text(
                    refused_preview_html(payload, [why], article.get("verification")), encoding="utf-8")
            results.append({"topic": topic["topic"], "result": "refused", "reason": why})
            continue
        meta = {"external_id": ext, "status": status, "quality_score": article["verification"]["quality_score"],
                "claims_verified": article["verification"]["claims_verified"], "flags": article["verification"]["flags"]}
        if ctx.dry_run:
            (ctx.run_dir / f"preview_{slug}.html").write_text(preview_html(payload, meta), encoding="utf-8")
            results.append({"topic": topic["topic"], "result": "dry_run", "slug": slug, **meta})
            freshness.record_history(ctx, article, ext, slug, None, True)   # flagged dry_run: never blocks real posts
            continue
        if api.get_article_by_slug_quiet(slug) is not None:
            mark_posted(state_path, ext, slug, "exists")
            results.append({"topic": topic["topic"], "result": "duplicate", "slug": slug})
            continue
        try:
            created = post_article(api, payload)
        except AlreadyPosted:
            mark_posted(state_path, ext, slug, "exists")
            results.append({"topic": topic["topic"], "result": "already_posted", "slug": slug})
            continue
        mark_posted(state_path, ext, slug, status)
        freshness.record_history(ctx, article, ext, slug, created.get("id"), False)
        posted += 1
        results.append({"topic": topic["topic"], "result": "posted", "slug": slug, "id": created.get("id"), **meta})
    out = {"results": results, "gate_refusals": refusals}
    ctx.write("publish", out)
    return out


def run(ctx, api=None) -> Dict[str, Any]:
    return publish_all(ctx, api)
