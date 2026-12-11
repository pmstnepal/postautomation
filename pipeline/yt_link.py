"""YouTube link for the post's existing `youtubeLink` field (owner request 2026-12-11). Never blocks, never raises.

1. SOURCE LINKS FIRST (no API key): YouTube videos the source article itself embeds/links inside its main content (nav, footer,
   aside, related/sidebar/subscribe blocks ignored), checked via oEmbed (no key) for availability and relevance to the story.
2. SEARCH FALLBACK: trailer / teaser / song / release stories only -> yt_embed.find_official (official channels, needs the key;
   skipped silently when youtube.env is missing).
3. Nothing found -> None (field stays empty).
"""
import json
import logging
import re
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import parse_qs, quote, urlparse

from bs4 import BeautifulSoup

from . import relevance, yt_embed
from .core_facts import normalize

log = logging.getLogger(__name__)
_VID = re.compile(r"^[\w-]{11}$")
_NOISE_TAGS = ("nav", "footer", "aside", "header", "form", "script", "style", "noscript")
_NOISE_ATTR = re.compile(r"related|sidebar|widget|subscribe|promo|trending|recommend|more-stories|newsletter|comments|footer|menu|social|share", re.I)
WANT = re.compile(r"official|trailer|teaser|music video|video song|\bsong\b|\bmv\b|highlights|press conference", re.I)
KEY_NOTE = {"logged": False}


def video_id(url: str) -> Optional[str]:
    try:
        p = urlparse(str(url).strip())
        host = (p.hostname or "").lower().removeprefix("www.").removeprefix("m.")
        parts = [x for x in p.path.split("/") if x]
        vid = None
        if host in ("youtube.com", "youtube-nocookie.com"):
            if parts[:1] == ["watch"]:
                vid = (parse_qs(p.query).get("v") or [None])[0]
            elif parts[:1] in (["embed"], ["shorts"], ["v"], ["live"]) and len(parts) > 1:
                vid = parts[1]
        elif host == "youtu.be" and parts:
            vid = parts[0]
        return vid if vid and _VID.match(vid) else None
    except Exception:
        return None


def watch_url(vid: str) -> str:
    return f"https://www.youtube.com/watch?v={vid}"


def extract_links(html: str) -> List[Dict[str, Any]]:
    """-> [{videoId, url, embedded}] from the article's main content only, in document order, de-duplicated."""
    try:
        soup = BeautifulSoup(html or "", "lxml")
        for t in soup.find_all(_NOISE_TAGS):
            t.decompose()
        for t in soup.find_all(True):
            if t.attrs is None:
                continue
            ident = " ".join([" ".join(t.get("class") or []), str(t.get("id") or "")])
            if ident.strip() and _NOISE_ATTR.search(ident) and t.name not in ("html", "body", "article", "main"):
                t.decompose()
        root = soup.find("article") or soup.find("main") or soup.body or soup
        out, seen = [], set()
        for el in root.find_all(["iframe", "a", "lite-youtube", "div"]):
            if el.name == "div" and not el.get("data-youtube-id"):
                continue
            if el.name == "lite-youtube":
                raw = f"https://youtu.be/{el.get('videoid') or ''}"
            elif el.name == "div":
                raw = f"https://youtu.be/{el.get('data-youtube-id')}"
            elif el.name == "iframe":
                raw = el.get("src") or el.get("data-src") or ""
            else:
                raw = el.get("href") or ""
                if "sub_confirmation" in raw or re.search(r"subscribe", el.get_text(" ") or "", re.I):
                    continue
            vid = video_id(raw)
            if vid and vid not in seen:
                seen.add(vid)
                out.append({"videoId": vid, "url": watch_url(vid), "embedded": el.name != "a"})
        return out[:6]
    except Exception:
        return []


def oembed(vid: str, fetch_bytes: Callable) -> Optional[Dict[str, Any]]:
    """-> {title, channel} or None when unavailable/private/unreachable."""
    try:
        data, _ = fetch_bytes(f"https://www.youtube.com/oembed?url={quote(watch_url(vid), safe='')}&format=json", 100_000, 10)
        j = json.loads(data.decode("utf-8", "replace"))
        return {"title": str(j.get("title") or ""), "channel": str(j.get("author_name") or "")}
    except Exception as e:
        log.info("youtube oembed unavailable for a video: %s", type(e).__name__)
        return None


def is_available(url: str, fetch_bytes: Callable) -> Optional[bool]:
    """True/False when YouTube answered clearly (200 vs 401/403/404); None when unknown (network error)."""
    vid = video_id(url)
    if not vid:
        return None
    try:
        fetch_bytes(f"https://www.youtube.com/oembed?url={quote(watch_url(vid), safe='')}&format=json", 100_000, 10)
        return True
    except Exception as e:
        code = getattr(getattr(e, "response", None), "status_code", None)
        return False if code in (401, 403, 404) else None


def _entity_hit(topic: Dict[str, Any], text: str) -> bool:
    t = " " + normalize(text) + " "
    ents = relevance.entities(topic)
    return any(f" {e} " in t or any(len(w) >= 4 and f" {w} " in t for w in e.split()) for e in ents)


def is_release(topic: Dict[str, Any], draft_title: str = "") -> bool:
    from . import source_images
    return bool(source_images.is_release_topic(dict(topic, topic=f"{topic.get('topic', '')} {draft_title}")))


def from_sources(topic: Dict[str, Any], sources: List[Dict[str, Any]], fetch_bytes: Callable) -> Optional[Dict[str, Any]]:
    best, best_score = None, 0
    for s in sources or []:
        for l in s.get("yt_links") or []:
            info = oembed(l["videoId"], fetch_bytes)
            if not info:
                continue
            hit = _entity_hit(topic, f"{info['title']} {info['channel']}")
            if not (hit or l.get("embedded")):
                continue
            score = (3 if WANT.search(info["title"]) else 0) + (2 if hit else 0) + (1 if l.get("embedded") else 0)
            if score > best_score:
                chan_official = any(w in normalize(info["channel"]).split() for e in relevance.entities(topic) for w in e.split() if len(w) >= 3)
                best_score = score
                best = {"url": l["url"], "videoId": l["videoId"], "title": info["title"], "channel": info["channel"],
                        "origin": "source", "official": bool(chan_official and WANT.search(info["title"]))}
    return best


def pick(cfg: Dict[str, Any], topic: Dict[str, Any], sources: List[Dict[str, Any]], yt_key: Optional[str], hard: bool = False,
         draft_title: str = "", fetch_bytes: Optional[Callable] = None, search: Optional[Callable] = None) -> Optional[Dict[str, Any]]:
    """Never raises. -> {url, videoId, title, channel, origin, official} or None."""
    try:
        if not cfg.get("youtube_embed", True):
            return None
        if fetch_bytes is None:
            from .source_gatherer import fetch_bytes as fetch_bytes   # SSRF-guarded
        r = from_sources(topic, sources, fetch_bytes)
        if r:
            return r
        if hard or not (topic.get("category") == "entertainment" or is_release(topic, draft_title)):
            return None
        if not yt_key:
            if not KEY_NOTE["logged"]:
                KEY_NOTE["logged"] = True
                log.info("youtube.env missing: search fallback off")
            return None
        r = yt_embed.find_official(yt_key, cfg, topic, search=search, hard=hard, allow_release=True)
        return dict(r, origin="search", official=True) if r else None
    except Exception as e:
        log.warning("youtube link pick skipped: %s", type(e).__name__)
        return None
