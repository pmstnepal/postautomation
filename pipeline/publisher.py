"""Stage 5: dedupe, sanitize, append Sources footer, POST as pending (or published only when the auto gate passes).

Never calls DELETE. 409 (duplicate slug) is treated as already posted; 400 is a hard error.
"""
import html as htmllib
import json
import logging
import os
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from . import core_facts, date_checks, freshness, nepali_dates, source_policy
import bleach
import requests
from bs4 import BeautifulSoup
from slugify import slugify

from .config import category_limits
from .common import canonical_url, external_id, registrable_domain, sha256_hex

log = logging.getLogger(__name__)

# Retired 2026-12-06 (owner decision): the per-post AI line moved to the site-level Editorial Policy page. The constant
# stays ONLY so the publish gate and the reviewer can recognise and refuse / rewrite old-style footers.
LEGACY_AI_DISCLOSURE = "Compiled with AI assistance from the sources below."
SOURCES_CLASSES = ("pmst-sources", "pmst-sources-line")
YT_EMBED = re.compile(r"^https://www\.(youtube|youtube-nocookie)\.com/embed/[\w-]+(\?[\w=&%-]*)?$")
ALLOWED_TAGS = ["p", "h2", "h3", "h4", "ul", "ol", "li", "blockquote", "strong", "em", "b", "i", "br", "a",
                "section", "small", "iframe", "figure", "img", "figcaption"]
PHOTO_CLASS = "pmst-photo"
UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
ALLOWED_PROTOCOLS = ["http", "https"]


POSTER_STATUS = "pending"  # the newsdesk poster never sends anything else


class PublishError(RuntimeError):
    """Hard failure (e.g. API 400)."""


class ArticleRejected(PublishError):
    """The API rejected the request before creating an article."""


class AlreadyPosted(Exception):
    pass


def _iframe_src_ok(tag: str, name: str, value: str) -> bool:
    if name == "src":
        return bool(YT_EMBED.match(value))
    return name in ("width", "height", "allowfullscreen", "frameborder", "allow", "title")


def cdn_hosts(cfg: Dict[str, Any]) -> List[str]:
    """Hosts of every configured media CDN (img src may point only at these)."""
    from .common import host_of
    out = []
    for t in (cfg.get("api") or {}).values():
        h = host_of(str((t or {}).get("media_cdn") or ""))
        if h and h not in out:
            out.append(h)
    return out


def cdn_img_re(hosts) -> Optional["re.Pattern"]:
    hs = [re.escape(h) for h in hosts if h]
    if not hs:
        return None
    return re.compile(r"^https://(?:%s)/media/u/%s/(?:card|hero|thumb)\.webp\Z" % ("|".join(hs), UUID_RE))


def _attr_filter(tag: str, name: str, value: str, img_re=None) -> bool:
    if tag == "iframe":
        return _iframe_src_ok(tag, name, value)
    if tag == "a":
        return name in ("href", "rel", "title")
    if tag == "figure":
        return name == "class" and value == PHOTO_CLASS
    if tag == "img":
        if name == "src":
            return bool(img_re and img_re.match(value))
        return name == "alt"
    if tag in ("section", "p"):
        return name == "class" and value in SOURCES_CLASSES
    return False


def strip_media(raw: str) -> str:
    """Remove figure/img/figcaption AND any sources section/line from model-written html: images and the footer are only
    ever built by our code (a forged 'Source: PMST US-Nepal reporting' footer must not survive)."""
    soup = BeautifulSoup(raw or "", "lxml")
    for t in soup(["figure", "img", "figcaption"]):
        t.decompose()
    for t in soup.find_all(class_=lambda c: c and any(x in SOURCES_CLASSES or x.startswith("pmst-") for x in
                                                      (c if isinstance(c, list) else str(c).split()))):
        t.decompose()
    return "".join(str(c) for c in (soup.body.contents if soup.body else soup.contents))


def credit_caption_text(fig: Dict[str, Any]) -> str:
    return str(fig.get("caption") or "").strip()


def credit_caption(fig: Dict[str, Any]) -> str:
    from .brief import credit_label
    return f"{str(fig.get('caption') or '').strip()} — {credit_label(fig.get('credit') or '')}".strip(" —")


def embed_figures(html: str, figures: List[Dict[str, Any]]) -> str:
    """Insert <figure class="pmst-photo"> blocks after the paragraph that best matches each caption (else at the end,
    i.e. before the sources line, which is appended later)."""
    if not figures:
        return html
    soup = BeautifulSoup(html or "", "lxml")
    root = soup.body or soup
    paras = [p for p in root.find_all("p", recursive=False)] or root.find_all("p")
    toks = lambda t: {w for w in re.findall(r"\w+", str(t).lower()) if len(w) > 3}   # noqa: E731
    used = set()
    tail = []
    for fig in figures:
        f = soup.new_tag("figure", attrs={"class": PHOTO_CLASS})
        img = soup.new_tag("img", attrs={"src": fig["src"], "alt": str(fig.get("caption") or "")[:300]})
        cap = soup.new_tag("figcaption")
        cap.string = credit_caption(fig)
        f.append(img)
        f.append(cap)
        best, best_n = None, 0
        ct = toks(fig.get("caption"))
        for i, p in enumerate(paras):
            n = len(ct & toks(p.get_text(" ")))
            if i not in used and n > best_n:
                best, best_n = i, n
        if best is not None:
            used.add(best)
            paras[best].insert_after(f)
        else:
            tail.append(f)
    for f in tail:
        root.append(f)
    return "".join(str(c) for c in root.contents)


def sanitize_html(raw: str, hosts=()) -> str:
    """Remove scripts/styles and any iframe that is not a YouTube embed, then bleach with a tag/attr allowlist. An img
    survives only with src https://<media cdn host>/media/u/<uuid>/(card|hero|thumb).webp inside figure.pmst-photo."""
    img_re = cdn_img_re(hosts)
    soup = BeautifulSoup(raw or "", "lxml")
    for t in soup(["script", "style", "object", "embed", "form", "link", "meta"]):
        t.decompose()
    for fr in soup.find_all("iframe"):
        if not YT_EMBED.match(fr.get("src", "")):
            fr.decompose()
    for im in soup.find_all("img"):
        fgp = im.find_parent("figure")
        if not (img_re and img_re.match(im.get("src", ""))) or fgp is None or (fgp.get("class") or []) != [PHOTO_CLASS]:
            im.decompose()
    for fg in soup.find_all("figure"):
        if fg.find("img") is None or (fg.get("class") or []) != [PHOTO_CLASS]:
            fg.decompose()
    for cp in soup.find_all("figcaption"):
        if cp.find_parent("figure") is None:
            cp.decompose()
    body = "".join(str(c) for c in (soup.body.contents if soup.body else soup.contents))
    cleaned = bleach.clean(body, tags=ALLOWED_TAGS, attributes=lambda t, n, v: _attr_filter(t, n, v, img_re),
                           protocols=ALLOWED_PROTOCOLS, strip=True)
    return cleaned


def make_slug(title: str, ext_id: str) -> str:
    base = slugify(title, max_length=80, word_boundary=True) or "article"
    return f"{base}-{ext_id[:6]}"


ORIGINAL_LEAD = "Source: PMST US-Nepal reporting"


def sources_line(links: List[Tuple[str, str]], credit: Optional[str] = None, credit_url: Optional[str] = None,
                 credit_label: Optional[str] = None, original: bool = False, gallery: Optional[str] = None) -> str:
    """THE footer builder: one compact line, publisher display names only (no titles, no dates, no AI text).
    links = [(url, publisher name)]; credit = e.g. "Photo: Reuters" (rendered once; cards carry none)."""
    parts = " · ".join(f'<a href="{htmllib.escape(u, quote=True)}" rel="nofollow noopener">{htmllib.escape(n)}</a>'
                       for u, n in links)
    out = f"{ORIGINAL_LEAD}{' · ' + parts if parts else ''}" if original else f"Sources: {parts}"
    if credit:
        c = str(credit).strip()
        c = c if re.match(r"(?i)^(photo|poster|image|representative image|images|illustration)", c) else f"Photo: {c}"
        link = ""
        if credit_url:
            lab = credit_label or urlparse(credit_url).hostname or registrable_domain(credit_url)
            link = (f' – <a href="{htmllib.escape(credit_url, quote=True)}" rel="nofollow noopener">'
                    f'{htmllib.escape(lab)}</a>')
        out += f" · {htmllib.escape(c)}{link}"
    if gallery and gallery.strip():
        out += f" · Gallery: {htmllib.escape(gallery.strip())}"   # optional gallery credits (the site has no gallery captions)
    return f'<section class="pmst-sources"><p class="pmst-sources-line"><small>{out}</small></p></section>'


def display_name(url: str, fallback: Optional[str] = None, names: Optional[Dict[str, str]] = None) -> str:
    """Footer publisher name: configured name (longest matching host suffix) > the RSS/site title > a prettified domain
    label (never a bare domain with a TLD)."""
    host = (urlparse(url).hostname or url or "").lower()
    host = host[4:] if host.startswith("www.") else host
    best = None
    for dom, nm in (names or {}).items():
        d = str(dom).lower()
        if (host == d or host.endswith("." + d)) and (best is None or len(d) > len(best[0])):
            best = (d, nm)
    if best:
        return str(best[1])
    fb = (fallback or "").strip()
    if fb and "." not in fb.replace(" ", ""):
        return fb
    base = registrable_domain(host).split(".")[0] if host else ""
    return (fb if fb and " " in fb else base.replace("-", " ").title()) or "Source"


def sources_footer(sources: List[Dict[str, Any]], image_credit: Optional[str] = None,
                   image_source_url: Optional[str] = None, publisher_for_image: Optional[str] = None,
                   names: Optional[Dict[str, str]] = None, original: bool = False, gallery: Optional[str] = None) -> str:
    if original:   # the owner's notes are source 0 (no link); fetched brief links follow
        links = [(s["url"], display_name(s["url"], s.get("publisher"), names)) for s in sources if s.get("from_brief")]
        return sources_line(links, image_credit, image_source_url, original=True, gallery=gallery)
    links = [(s["url"], display_name(s["url"], s.get("publisher"), names)) for s in sources]   # wire copy: kept member only
    return sources_line(links, image_credit, image_source_url, gallery=gallery)


def build_content(draft_html: str, sources: List[Dict[str, Any]], image_credit=None, image_source_url=None,
                  names: Optional[Dict[str, str]] = None, original: bool = False, figures=None, hosts=(),
                  brief_links: Optional[List[str]] = None, gallery: Optional[str] = None) -> str:
    body = embed_figures(strip_media(draft_html), figures or [])
    if original and brief_links is not None:   # footer lists every brief link (publisher names), reachable or not
        links = [(u, display_name(u, None, names)) for u in brief_links]
        foot = sources_line(links, image_credit, image_source_url, original=True, gallery=gallery)
    else:
        foot = sources_footer(sources, image_credit, image_source_url, names=names, original=original, gallery=gallery)
    return sanitize_html(body + foot, hosts)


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
    if r.status_code in (400, 422):
        raise ArticleRejected(f"API rejected article ({r.status_code}): {r.text[:300]}")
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


def norm_text(s: Any, keep_joiners: bool = False) -> str:
    """Mirror the API: NFC, any Unicode separator -> space, format chars (zero-width) stripped, trim, collapse.
    keep_joiners keeps ZWNJ/ZWJ (needed for correct Indic/Persian display in tags)."""
    s = unicodedata.normalize("NFC", str(s if s is not None else ""))
    s = "".join(" " if unicodedata.category(c) in ("Zs", "Zl", "Zp") else c
                for c in s
                if unicodedata.category(c) != "Cf" or (keep_joiners and c in "‌‍"))
    return re.sub(r"\s+", " ", s).strip()


def tag_key(t: str) -> str:
    """Dedupe/compare key, matching the API slug: NFC, all Cf stripped, lowercase, space/hyphen runs -> '-'."""
    return re.sub(r"[\s-]+", "-", norm_text(t).lower()).strip("-")


def tag_ok(t: str) -> bool:
    if any(c in t for c in "<>#") or re.search(r"https?:|www\.", t, re.I):
        return False
    return not any(unicodedata.category(c) in ("Cc", "Cs", "Co", "Cn") for c in t)


def clean_tags(raw: Any) -> List[str]:
    """Normalise, drop unsafe tags, dedupe by tag_key. Never pads or truncates."""
    out, seen = [], set()
    for t in raw or []:
        # control chars (e.g. newline/tab) are rejected before whitespace collapsing
        if not isinstance(t, str) or any(unicodedata.category(c) == "Cc" for c in t):
            continue
        n, k = norm_text(t, keep_joiners=True), tag_key(t)
        if n and k and tag_ok(n) and k not in seen:
            seen.add(k)
            out.append(n)
    return out


def _has_phrase(haystack: str, kw: str) -> bool:
    return re.search(r"(?<!\w)" + re.escape(kw) + r"(?!\w)", haystack, re.I) is not None


def build_payload(cfg, article, media, status) -> Dict[str, Any]:
    from . import gallery
    topic, draft = article["topic"], article["draft"]
    sources = topic["sources"]
    ext = article_ext_id(topic)
    bm = topic.get("brief") or {}
    original = bm.get("basis") == "original"
    content = build_content(draft["html"], sources, media.get("image_credit"), media.get("image_source_url"),
                           names=cfg.get("publisher_names"), original=original, figures=media.get("figures"),
                           hosts=cdn_hosts(cfg),
                           gallery=gallery.credit_text(media.get("gallery_credits") or [], media.get("image_credit")) if media.get("galleryImages") else None,
                           brief_links=[s["url"] for s in sources if s.get("from_brief")] if original else None)
    seo = draft["seo"]
    payload = {
        "title": draft["title"][:500],
        "slug": make_slug(draft["title"], ext)[:600] if not topic.get("follow_up") else follow_up_slug(draft["title"], ext, topic["follow_up"]),
        "excerpt": draft["excerpt"][:300],
        "content": content,
        "category": topic["category"],
        "status": status,  # always explicit: an admin-role bot would otherwise get whatever default applies
        "seoTitle": seo["title"][:70],
        "seoDescription": norm_text(seo["description"]),
        "seoFocusKeyword": norm_text(seo["focus_keyword"]),
        "tags": clean_tags(draft.get("tags") or seo.get("keywords") or []),
    }
    if media.get("imageKey"):
        payload["imageKey"] = media["imageKey"]
    if media.get("galleryImages"):
        payload["galleryImages"] = gallery.payload_value(media["galleryImages"])   # JSON array string of image keys (ArticleRequest.galleryImages)
    if media.get("youtubeLink"):
        payload["youtubeLink"] = media["youtubeLink"]
    return payload


def seo_box_html(payload: Dict[str, Any]) -> str:
    t, d = payload.get("seoTitle") or "", payload.get("seoDescription") or ""
    e = htmllib.escape
    return ("<div style='border:2px solid #36a;padding:8px;margin:8px 0;font:14px sans-serif'><b>SEO</b><br>"
            f"Title ({len(t)}): {e(t)}<br>Description ({len(d)}): {e(d)}<br>"
            f"Focus keyword: {e(str(payload.get('seoFocusKeyword') or ''))}<br>"
            f"Tags: {e(', '.join(payload.get('tags') or []))}<br>"
            f"Canonical: https://pmstusnepal.com/news/{e(str(payload.get('slug') or ''))}</div>")


def preview_html(payload: Dict[str, Any], meta: Dict[str, Any]) -> str:
    return (f"<!doctype html><meta charset='utf-8'><title>{htmllib.escape(payload['title'])}</title>"
            f"<pre style='background:#eee;padding:8px'>{htmllib.escape(json.dumps(meta, indent=2, ensure_ascii=False))}</pre>"
            f"{seo_box_html(payload)}<h1>{htmllib.escape(payload['title'])}</h1><p><em>{htmllib.escape(payload['excerpt'])}</em></p>"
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


def seo_check(payload: Dict[str, Any], raw_tags: Optional[List[Any]] = None) -> Optional[str]:
    """Deterministic SEO gate (no LLM). Returns the refusal reason or None."""
    title, desc = norm_text(payload.get("seoTitle")), norm_text(payload.get("seoDescription"))
    kw = norm_text(payload.get("seoFocusKeyword"))
    tags_in = list(payload.get("tags") or [])
    raw = list(raw_tags if raw_tags is not None else tags_in)
    dropped = len(raw) - len(clean_tags(raw))
    if dropped:
        return f"seo: {dropped} tag(s) dropped by cleaning (duplicate/unsafe/invalid); refusing instead of shortening"
    tags = clean_tags(tags_in)
    if len(tags) != len(tags_in):
        return "seo: payload tags contain duplicates or unsafe entries"
    if len(kw) > 100:
        return f"seo: focus keyword must be <=100 chars (got {len(kw)})"
    if not str(payload.get("excerpt") or "").strip():
        return "seo: excerpt missing"
    if not title or len(title) > 60:
        return f"seo: seoTitle must be 1-60 chars (got {len(title)})"
    if not 120 <= len(desc) <= 160:
        return f"seo: seoDescription must be 120-160 chars (got {len(desc)})"
    if not kw:
        return "seo: focus keyword missing"
    if not _has_phrase(norm_text(payload.get("title")), kw) and not _has_phrase(norm_text(payload.get("excerpt")), kw):
        return "seo: focus keyword not in headline or excerpt"
    m = re.search(r"<p[^>]*>(.*?)</p>", payload.get("content") or "", re.S | re.I)
    first = norm_text(BeautifulSoup(m.group(1), "html.parser").get_text(" ")) if m else ""
    if not _has_phrase(first, kw):
        return "seo: focus keyword not in first paragraph"
    if not (5 <= len(tags) <= 8) or any(not isinstance(t, str) or not 2 <= len(t) <= 50 for t in tags):
        return f"seo: need 5-8 tags of 2-50 chars (got {len(tags)})"
    return None


def parse_line(line) -> Tuple[List[Tuple[str, str]], Optional[Dict[str, Optional[str]]]]:
    """-> ([(href, publisher)] before the credit, {"text","url","label"} or None) from a p.pmst-sources-line tag.
    The credit is only the plain-text segment after a " · " separator OUTSIDE any <a> that starts with "Photo"
    (publisher names such as "AP Photo" live inside links and never count)."""
    from bs4 import NavigableString, Tag
    links: List[Tuple[str, str]] = []
    credit: Optional[Dict[str, Optional[str]]] = None
    prev_sep = False
    for node in line.descendants:
        if isinstance(node, NavigableString):
            if node.find_parent("a") is not None:
                continue
            t = str(node)
            segs = t.split(" · ") if prev_sep else t.split(" · ")[1:]
            for seg in segs:
                if credit is None and re.match(r"\s*(?:Photo|Poster|Image|Representative image|Illustration)", seg):
                    credit = {"text": re.sub(r"\s*[–-]\s*$", "", seg.strip()).strip(), "url": None, "label": None}
            if t.strip():
                prev_sep = t.rstrip().endswith("·")
        elif isinstance(node, Tag) and node.name == "a" and node.get("href"):
            if credit is None:
                links.append((node["href"], " ".join(node.get_text(" ").split())))
            else:
                credit["url"], credit["label"] = node["href"], " ".join(node.get_text(" ").split())
    return links, credit


def parse_gallery_credit(line) -> Optional[str]:
    """The optional ' · Gallery: A; B' segment of a p.pmst-sources-line (None when absent)."""
    m = re.search(r" · Gallery: (.+)$", " ".join(line.get_text(" ").split()).replace(" · ", " · "))
    return m.group(1).strip() if m else None


def figures_check(content: str, hosts) -> Optional[str]:
    """Every <img> must be one of ours (CDN host + media/u/<uuid>/...webp) inside figure.pmst-photo with alt + caption."""
    soup = BeautifulSoup(content or "", "lxml")
    img_re = cdn_img_re(hosts)
    for im in soup.find_all("img"):
        fg = im.find_parent("figure")
        if not (img_re and img_re.match(im.get("src", ""))):
            return f"image not served from our media CDN: {str(im.get('src'))[:80]}"
        if fg is None or (fg.get("class") or []) != [PHOTO_CLASS] or not (im.get("alt") or "").strip():
            return "embedded image without figure.pmst-photo wrapper or alt text"
        cap = fg.find("figcaption")
        if cap is None or not cap.get_text(" ").strip() or "Photo" not in cap.get_text(" ") and "—" not in cap.get_text(" "):
            return "embedded image without caption and credit"
    return None


def footer_check(cfg, content: str, allow, max_tier: int, media: Optional[Dict[str, Any]] = None,
                 basis: Optional[str] = None, brief_links: Optional[List[str]] = None, category: Optional[str] = None,
                 need: Optional[int] = None) -> Optional[str]:
    """Check the source links and structure of the compact footer."""
    from .common import allow_lookup
    soup = BeautifulSoup(content or "", "lxml")
    if len(soup.select("section.pmst-sources")) > 1 or len(soup.select("p.pmst-sources-line")) > 1:
        return "sources footer: more than one pmst-sources section or line (only the code-built footer is allowed)"
    sec = soup.select_one("section.pmst-sources")
    if sec is not None and ("AI assistance" in sec.get_text(" ") or sec.select_one(".pmst-ai-disclosure")):
        return "old-style AI disclosure footer present (retired 2026-12-06)"
    line = sec.select_one("p.pmst-sources-line") if sec else None
    if line is None:
        return "sources footer: pmst-sources line missing"
    is_orig_line = " ".join(line.get_text(" ").split()).startswith(ORIGINAL_LEAD)
    if basis == "original":
        if not is_orig_line:
            return f"original story footer must start with {ORIGINAL_LEAD!r}"
        links, _credit = parse_line(line)
        allowed = {canonical_url(u) for u in (brief_links or [])}
        stray = [h for h, _l in links if canonical_url(h) not in allowed]
        if stray:
            return f"original story footer links not from the brief: {stray[:2]}"

        return None
    if is_orig_line:
        return "'Source: PMST US-Nepal reporting' footer is only allowed for original stories"
    doms, bad = set(), []
    links, _credit = parse_line(line)
    for href, _label in links:
        if category is not None:   # per-category policy (entertainment tier 3, sports official bodies)
            ok = source_policy.evidence_tier(href, cfg, category, allow) is not None
        else:
            m = allow_lookup(href, allow)
            ok = m is not None and m[1] <= max_tier
        if not ok:
            bad.append(href)
        else:
            doms.add(registrable_domain(href))
    if bad:
        return f"pmst-sources line links not on the allowlist: {bad[:2]}"
    need = int(cfg["min_sources"]) if need is None else int(need)
    if len(doms) < need:
        return f"pmst-sources line has {len(doms)} independent allowlisted link(s) < required {need}"

    return None


def gate_check(cfg: Dict[str, Any], article: Dict[str, Any], decisions: Dict[str, Any], payload: Dict[str, Any],
               allow: Dict[str, int], media: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Mandatory publish gates. Returns the refusal reason, or None when every gate passes."""
    topic = article["topic"]
    d = decisions.get(topic["topic"])
    if not isinstance(d, dict) or d.get("verdict") not in ("NEW", "FOLLOW_UP"):
        return "no freshness verdict (NEW/FOLLOW_UP)"
    from .common import allow_lookup
    max_tier = int(cfg["max_trust_tier"])
    sources = topic.get("sources") or []
    bm = topic.get("brief") or {}
    basis = bm.get("basis")
    if basis == "original":   # the owner is the first-hand source: notes = source 0, brief links may support
        if not sources or sources[0].get("kind") != "brief_notes":
            return "original story without the owner's notes as source 0"
    else:
        cat = topic.get("category")
        tiered = [dict(s, tier=source_policy.evidence_tier(s.get("url") or s.get("domain") or "", cfg, cat, allow)) for s in sources]
        bad = [s.get("domain") for s in tiered if s["tier"] is None]
        if bad:
            return f"sources not on the allowlist for {cat}: {sorted(set(map(str, bad)))}"
        groups = min(len({s.get("domain") for s in sources}), int(topic.get("independent_groups", len(sources))))
        need_src, rule = source_policy.required(cfg, topic, tiered)
        if groups < need_src:
            return f"{groups} independent syndication group(s) < required {need_src} ({rule})"
    v = article.get("verification")
    if not v or not v.get("claims_verified") or v.get("follow_up_rejected"):
        return "verifier result missing or not passed"
    dp = nepali_dates.check_draft(nepali_dates.payload_fields(payload), nepali_dates.source_texts(sources),
                                 date_checks.sourced_weekdays(sources))["problems"]
    if dp:
        return "date: " + "; ".join(nepali_dates.describe_problem(p) for p in dp[:3])
    content = payload.get("content") or ""
    why = footer_check(cfg, content, allow, max_tier, media, basis, [s["url"] for s in sources if s.get("from_brief")],
                       topic.get("category") if basis != "original" else None, need_src if basis != "original" else None)
    if why:
        return why

    from .common import DISCLAIMER_RE
    bad_sent = next((x for x in re.split(r"(?<=[.!?])\s+", core_facts.plain_text(content)) if DISCLAIMER_RE.search(x)), None)
    if bad_sent:   # footer rule: no AI / translation lines inside a post
        return f"disclaimer: an AI/translation disclaimer is in the body: {bad_sent[:100]!r}"
    facts = core_facts.check_fields(core_facts.payload_fields(payload), core_facts.corpus_for_topic(topic, cfg),
                                    include_dates=False)
    why = core_facts.refusal_reason(facts)
    if why:
        return why
    if payload.get("status") != POSTER_STATUS:
        return f"status must be {POSTER_STATUS!r}"
    draft = article.get("draft") or {}
    raw = draft.get("tags") or (draft.get("seo") or {}).get("keywords") or []
    return seo_check(payload, raw_tags=raw)


def prepare_media(cfg, article, media):
    from . import gallery
    """Validate optional media before building the pending article."""
    clean = dict(media)
    notes = clean["image_notes"] = list(media.get("image_notes") or [])
    topic = article["topic"]
    original = (topic.get("brief") or {}).get("basis") == "original"
    key, credit = media.get("imageKey"), media.get("image_credit")
    figures = []
    supplied = media.get("figures") or []
    if not isinstance(supplied, list):
        notes.append("image: invalid figure list")
        supplied = []
    for fig in supplied:
        try:
            why = figures_check(embed_figures("", [fig]), cdn_hosts(cfg))
            if why is None:
                caption = credit_caption_text(fig)
                facts = core_facts.check_fields({"caption": caption}, core_facts.corpus_for_topic(topic, cfg),
                                                include_dates=False)
                why = core_facts.refusal_reason(facts)
                if why is None:
                    from .common import DISCLAIMER_RE
                    dates = nepali_dates.check_draft({"caption": caption}, nepali_dates.source_texts(topic["sources"]),
                                                     date_checks.sourced_weekdays(topic["sources"]))["problems"]
                    if dates or DISCLAIMER_RE.search(caption):
                        why = "embedded image caption failed the date or disclosure check"
            if why:
                notes.append(f"image: {why}")
            else:
                figures.append(fig)
        except Exception as e:
            notes.append(f"image: unusable figure ({type(e).__name__})")
    if key is not None and (not isinstance(key, str) or not re.fullmatch(
            r"media/u/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", key, re.I)):
        notes.append("image: invalid imageKey")
        key = None
    if media.get("image_source") == "brief" or figures:
        if not isinstance(credit, str) or not credit.strip() or (original and not credit.startswith("Photos:")):
            notes.append("image: brief photos are missing their footer credit")
            key, figures = None, []
    if credit is not None and (not isinstance(credit, str) or not credit.strip()):
        notes.append("image: invalid image credit")
        key, figures = None, []
    if media.get("image_source_url"):
        try:
            url = urlparse(media["image_source_url"])
            if url.scheme not in ("https", "http") or not url.hostname:
                raise ValueError("invalid image credit URL")
        except (ValueError, TypeError, AttributeError):
            notes.append("image: invalid image credit URL")
            key, figures = None, []
    if not key and not figures and len(notes) > len(media.get("image_notes") or []):
        clean.update(image_credit=None, image_source_url=None, image_source="none")
    gk = media.get("galleryImages")
    if gk:
        good = gallery.valid_keys(gk)
        if good and len(good) == len(gk) and len(good) <= int(gallery.setting(cfg, "gallery_max_images")):
            clean["galleryImages"] = good
        else:
            notes.append("gallery: invalid keys; posting without a gallery")
            clean.pop("galleryImages", None)
            clean.pop("gallery_credits", None)
    clean.update(imageKey=key, figures=figures)
    return clean


def drop_media(item, reason):
    item["image_notes"].append(f"image: {reason}")
    item.update(imageKey=None, figures=[], image_credit=None, image_source_url=None, image_source="none")
    item.pop("galleryImages", None)
    item.pop("gallery_credits", None)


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
    limits = category_limits(cfg)
    by_cat: Dict[str, int] = {}
    for article in ctx.read("write")["articles"]:
        topic = article["topic"]
        ext = article_ext_id(topic)
        if topic.get("brief"):   # never trust the basis recorded on the topic alone: reload the stored brief
            from . import brief as briefmod
            try:
                b = briefmod.verify_meta(ctx.root, topic["brief"])
                if b.get("image_notes"):
                    item = media_items.setdefault(topic["topic"], {})
                    item.setdefault("image_notes", []).extend(b["image_notes"])
                    if item.get("image_origin") == "brief" and len(b["usable"]) != item.get("brief_images"):
                        item.update(imageKey=None, figures=[], image_credit=None, image_source_url=None, image_source="none")
            except briefmod.BriefError as e:
                refusals.append({"topic": topic["topic"], "reason": f"brief: {e}"})
                results.append({"topic": topic["topic"], "result": "refused", "reason": f"brief: {e}"})
                continue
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
        cat = topic.get("category")
        if limits and by_cat.get(cat, 0) >= limits.get(cat, 0):
            results.append({"topic": topic["topic"], "result": "skipped", "reason": f"category count for {cat} reached"})
            continue
        n_dom = len({s["domain"] for s in topic["sources"]})
        status = POSTER_STATUS  # the poster never publishes; auto-publish belongs to the (future) reviewer
        item = prepare_media(cfg, article, media_items.get(topic["topic"], {}))
        try:
            payload = build_payload(cfg, article, item, status)
        except Exception as e:
            drop_media(item, f"payload could not include media ({type(e).__name__})")
            payload = build_payload(cfg, article, item, status)
        slug = payload["slug"]
        why = gate_check(cfg, article, decisions, payload, allow)
        if why and (item.get("figures") or item.get("image_credit")):
            without_images = dict(item, imageKey=None, figures=[], image_credit=None, image_source_url=None)
            fallback = build_payload(cfg, article, without_images, status)
            if gate_check(cfg, article, decisions, fallback, allow) is None:
                drop_media(item, why)
                payload, why = fallback, None
        if why:
            log.warning("publish gate refused %r: %s", topic["topic"], why)
            refusals.append({"topic": topic["topic"], "reason": why})
            if ctx.dry_run:
                (ctx.run_dir / f"preview_{slug}.html").write_text(
                    refused_preview_html(payload, [why], article.get("verification")), encoding="utf-8")
            results.append({"topic": topic["topic"], "result": "refused", "reason": why})
            continue
        meta = {"external_id": ext, "status": status, "quality_score": article["verification"]["quality_score"],
                "claims_verified": article["verification"]["claims_verified"], "flags": article["verification"]["flags"],
                "image_notes": item["image_notes"], "image_source": item.get("image_source", "none"),
                "image_credit": item.get("image_credit"), "gallery": item.get("gallery")}
        if ctx.dry_run:
            (ctx.run_dir / f"preview_{slug}.html").write_text(preview_html(payload, meta), encoding="utf-8")
            results.append({"topic": topic["topic"], "result": "dry_run", "slug": slug, **meta})
            freshness.record_history(ctx, article, ext, slug, None, True, item)   # flagged dry_run: never blocks real posts
            continue
        if api.get_article_by_slug_quiet(slug) is not None:
            mark_posted(state_path, ext, slug, "exists")
            results.append({"topic": topic["topic"], "result": "duplicate", "slug": slug})
            continue
        try:
            try:
                created = post_article(api, payload)
            except ArticleRejected:
                if not (item.get("imageKey") or item.get("figures") or item.get("image_credit")):
                    raise
                drop_media(item, "API rejected the request with media; retried without images")
                payload = build_payload(cfg, article, item, status)
                created = post_article(api, payload)
                meta.update(image_source="none", image_credit=None)
        except AlreadyPosted:
            mark_posted(state_path, ext, slug, "exists")
            results.append({"topic": topic["topic"], "result": "already_posted", "slug": slug})
            continue
        mark_posted(state_path, ext, slug, status)
        api_back = created.get("tags") if isinstance(created, dict) else None
        tag_drift = None
        if isinstance(api_back, list):   # the API stores/returns its own tag rows: record any difference for triage
            sent, got = {tag_key(t) for t in payload["tags"]}, {tag_key(str(t)) for t in api_back}
            tag_drift = {"sent": payload["tags"], "api": [str(t) for t in api_back],
                         "missing": sorted(sent - got), "extra": sorted(got - sent)} if sent != got or len(api_back) != len(payload["tags"]) else None
            if tag_drift:
                log.warning("API tags differ from the tags sent for %s: missing %s extra %s", slug, tag_drift["missing"], tag_drift["extra"])
        freshness.record_history(ctx, article, ext, slug, created.get("id"), False, item)
        posted += 1
        by_cat[cat] = by_cat.get(cat, 0) + 1
        results.append({"topic": topic["topic"], "result": "posted", "slug": slug, "id": created.get("id"), **meta,
                        **({"tag_drift": tag_drift} if tag_drift else {})})
    out = {"results": results, "gate_refusals": refusals}
    ctx.write("publish", out)
    return out


def run(ctx, api=None) -> Dict[str, Any]:
    return publish_all(ctx, api)
