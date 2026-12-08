"""Official promotional images (film / event / artist / team posters) for entertainment stories (owner decision 2026-12-08).

A promo image is used only when it is clearly a POSTER of the story's own subject: portrait poster aspect AND a poster keyword (poster,
first look, key art, फर्स्ट लुक, पोस्टर) in its file name / alt / caption, about the story's subject, with nothing pointing to a press agency
or a named photographer, and no event wording (launch, premiere, press meet, shooting, ceremony, "at the ...", cast/group photos). It is
placed unaltered inside our designed frame (cards.poster_card). Hard news never gets one. No bypass for official sites: the same shape
and keyword rules apply to everyone.
Credit: "Poster: <subject> / via <publisher>" (or "Image: <organiser>" when the page is an official site, exact host match).
"""
import logging
import re
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse

from PIL import Image

from . import relevance, source_policy
from .core_facts import normalize

log = logging.getLogger(__name__)
MAX_CANDIDATES = 6
POSTER_ASPECT = (0.55, 0.86)          # width / height of a portrait poster (2:3 = 0.67, 4:5 = 0.8)
MIN_SIDE = 400
POSTER_KW = re.compile(r"poster|first[- ]look|key[- ]art|फर्स्ट\s*लुक|पोस्टर|पोष्टर", re.I)
EVENT_RE = re.compile(r"launch|premiere|press[- ]?(?:meet|conference|release event)|shooting|ceremony|\bevent\b|\bat the\b|\bat a\b|group photo|"
                      r"\bcast\b|\bteam photo\b|screening|red carpet|rally|meeting|\bvisit|attend|inaugurat|mahurat|मुहूर्त|प्रेस|सम्मेलन|समारोह|कार्यक्रम", re.I)
AGENCY_SHORT = re.compile(r"\b(?:AP|AFP|EPA|PTI|ANI|IANS|AAP|UPI)\b")
AGENCY_LONG = re.compile(r"associated press|reuters|agence france|getty|xinhua|shutterstock|alamy|bloomberg|anadolu|kyodo|nurphoto|"
                         r"zuma ?press|imago|pa media|istock|depositphotos|dreamstime|pexels|unsplash|file photo|stock photo|"
                         r"staff photographer|rastriya samachar", re.I)
CREDIT_LEAD = re.compile(r"\b(?:photo|photograph|picture|pic|image|credit|courtesy|shot by|captured by)\s*(?:by|:|/|-)\s*(?P<who>\S+(?:\s+\S+){0,2})", re.I)
NEPALI_CREDIT = re.compile(r"(?:तस्बिर|तस्वीर|फोटो|छायाचित्र|छायांकन|कृति)\s*(?:[:ः/-]|बाट)\s*(?P<who>\S+(?:\s+\S+){0,2})")
SAFE_CREDIT_LEAD = re.compile(r"^(?:poster|official|the (?:makers|producers)|film makers|production)\b", re.I)
SKIP_SRC = re.compile(r"logo|icon|avatar|sprite|pixel|placeholder|banner-ad|/ads?/|gravatar|emoji|\.svg|\.gif", re.I)


def _named_credit(blob: str, subject: Tuple[str, ...]) -> Optional[str]:
    """A 'Photo: <person>' / 'तस्बिर: <person>' credit. Prefer safety: reject unless the credited text clearly IS the subject."""
    for rx in (CREDIT_LEAD, NEPALI_CREDIT):
        for m in rx.finditer(blob):
            who = m.group("who").strip()
            if SAFE_CREDIT_LEAD.match(who):
                continue
            nw = normalize(who)
            if any(sub and (nw.startswith(sub) or sub.startswith(nw)) for sub in subject):
                continue
            return m.group(0)
    return None


def agency_hit(*texts: Any, subject: Tuple[str, ...] = ()) -> Optional[str]:
    """The agency / named-photographer marker found in any of the texts (credit, caption, alt, file name, EXIF/IPTC), else None."""
    blob = " ".join(str(t) for t in texts if t)
    for rx in (AGENCY_SHORT, AGENCY_LONG):
        m = rx.search(blob)
        if m:
            return m.group(0)
    return _named_credit(blob, subject)


def agency_only(*texts: Any) -> Optional[str]:
    """Press-agency markers only (a licensed photo credit may legitimately name its CC author; a promo candidate may not)."""
    blob = " ".join(str(t) for t in texts if t)
    for rx in (AGENCY_SHORT, AGENCY_LONG):
        m = rx.search(blob)
        if m:
            return m.group(0)
    return None


def metadata_text(img: Image.Image) -> str:
    """Credit-bearing metadata of the image itself: EXIF Artist/Copyright/ImageDescription and IPTC by-line/credit/source/caption."""
    parts: List[str] = []
    try:
        ex = img.getexif()
        parts += [str(ex.get(t) or "") for t in (0x013B, 0x8298, 0x010E, 0x9C9D)]
    except Exception:
        pass
    try:
        from PIL import IptcImagePlugin
        iptc = IptcImagePlugin.getiptcinfo(img) or {}
        for key in ((2, 80), (2, 110), (2, 115), (2, 120), (2, 116)):
            v = iptc.get(key)
            if isinstance(v, bytes):
                parts.append(v.decode("utf-8", "ignore"))
            elif isinstance(v, list):
                parts += [x.decode("utf-8", "ignore") if isinstance(x, bytes) else str(x) for x in v]
    except Exception:
        pass
    return " ".join(p for p in parts if p)


def filename_of(url: str) -> str:
    return unquote(urlparse(url).path.rsplit("/", 1)[-1])


def subject_name(topic: Dict[str, Any]) -> str:
    ents = relevance.entities(topic)
    return (ents[0].title() if ents else str(topic.get("focus_keyword") or topic.get("topic") or "")[:50]).strip()


def _words(text: str) -> str:
    return re.sub(r"[-_.]+", " ", text)


def discovery_pages(topic: Dict[str, Any], fetch_page: Optional[Callable], limit: int = 3) -> List[Dict[str, Any]]:
    """Pages the discovery feeds pointed at (any portal, not only allowlisted ones): fetched through the SSRF-guarded page fetch, ONLY to look
    for posters. They are never evidence and never used for text."""
    if fetch_page is None:
        return []
    from .common import registrable_domain
    from .source_gatherer import extract_images
    have = {s.get("url") for s in topic.get("sources") or []}
    out = []
    for u in list(topic.get("discovery_links") or [])[:limit]:
        if u in have:
            continue
        try:
            final, html = fetch_page(u)
            m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
            og = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', html, re.I)
            out.append({"url": final, "domain": registrable_domain(final), "publisher": registrable_domain(final), "title": (m.group(1).strip() if m else ""),
                        "image": og.group(1) if og else None, "images": extract_images(final, html), "from_discovery": True})
        except Exception as e:
            log.info("discovery page skipped %s: %s", u[:60], e)
    return out


def candidates(topic: Dict[str, Any], extra_pages: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Image candidates worth downloading: a poster keyword in the file name / alt / caption is REQUIRED (no blind downloads of news photos),
    and declared width/height attributes, when present, must be portrait."""
    out, seen = [], set()
    for s in list(topic.get("sources") or []) + list(extra_pages or []):
        if s.get("from_brief") or not s.get("url"):
            continue
        items = [{"src": s.get("image"), "alt": "", "caption": "", "og": True}] + list(s.get("images") or [])
        for it in items:
            src = it.get("src")
            if not src or src in seen or SKIP_SRC.search(src):
                continue
            seen.add(src)
            text = f"{_words(filename_of(src))} {it.get('alt') or ''} {it.get('caption') or ''}"
            if not POSTER_KW.search(text) or EVENT_RE.search(text):
                continue
            w, h = int(it.get("w") or 0), int(it.get("h") or 0)
            if w and h and not (POSTER_ASPECT[0] <= w / h <= POSTER_ASPECT[1]):
                continue
            out.append(dict(it, source=s))
    return out[:MAX_CANDIDATES * 2]


def evaluate(cfg: Dict[str, Any], topic: Dict[str, Any], cand: Dict[str, Any], data: bytes) -> Tuple[Optional[Image.Image], str]:
    """-> (image, "") when the candidate is acceptable promo material, else (None, reason). Poster aspect AND poster keyword, always."""
    from .media import load_image
    try:
        img = load_image(data)
    except Exception as e:
        return None, f"not a usable image ({str(e)[:60]})"
    from .imgguard import low_information
    li = low_information(img)
    if li:
        return None, f"low-information image: {li}"
    ents = tuple(relevance.entities(topic))
    meta = metadata_text(img)
    fname = filename_of(cand["src"])
    text = f"{_words(fname)} {cand.get('alt') or ''} {cand.get('caption') or ''}"
    hit = agency_hit(cand.get("alt"), cand.get("caption"), fname, cand["src"], meta, subject=ents)
    if hit:
        return None, f"agency/photographer credit marker {hit!r}"
    if EVENT_RE.search(text):
        return None, "event / launch / cast photo, not a poster"
    aspect = img.width / img.height
    if not (POSTER_ASPECT[0] <= aspect <= POSTER_ASPECT[1]):
        return None, f"not portrait poster-shaped (aspect {aspect:.2f})"
    if not POSTER_KW.search(text):
        return None, "no poster / first look / key art wording"
    if img.width < MIN_SIDE and img.height < MIN_SIDE:
        return None, "too small"
    hay = normalize(f"{text} {(cand['source'] or {}).get('title') or ''}")
    about = (not ents) or any(e in hay or sum(1 for w in e.split() if w in hay.split()) / len(e.split()) >= 0.7 for e in ents)
    if not about:
        return None, "the image/page is not about the story's subject"
    return img, ""


def find(cfg: Dict[str, Any], topic: Dict[str, Any], fetch: Callable, max_bytes: int, hard: bool = False,
         fetch_page: Optional[Callable] = None, notes: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """The first POSTER of the story's own subject from ANY page (sources, discovery pages, entertainment portals), or None. Posters are meant
    to be published (owner decision 2026-12-08); detection still requires a poster. `fetch(url, max_bytes) -> (bytes, ctype)`."""
    why_not = ("hard news" if hard else "not an entertainment/sports story" if topic.get("category") not in ("entertainment", "sports")
               else "promo_images is off" if not cfg.get("promo_images", True) else "")
    if why_not:
        if notes is not None:
            notes.append(f"poster: not used ({why_not})")
        return None
    tried = 0
    cs = candidates(topic, discovery_pages(topic, fetch_page))
    if not cs and notes is not None:
        notes.append("poster: no portrait image with poster wording (poster / first look / key art) on the source or discovery pages")
    for cand in cs:
        if tried >= MAX_CANDIDATES:
            break
        tried += 1
        try:
            data, _ct = fetch(cand["src"], max_bytes)
        except Exception as e:
            log.info("promo candidate not fetched: %s", e)
            continue
        img, why = evaluate(cfg, topic, cand, data)
        if img is None:
            log.info("promo candidate rejected (%s): %s", why, cand["src"][:80])
            if notes is not None and len(notes) < 8:
                notes.append(f"poster candidate rejected: {why}")
            continue
        src = cand["source"]
        publisher = src.get("publisher") or src.get("domain") or "the publisher"
        official = source_policy.is_official(src["url"], cfg)    # exact host / label-boundary match, never a substring
        credit = f"Image: {publisher}" if official else f"Poster: {subject_name(topic)} / via {publisher}"
        return {"image": img, "credit": credit, "page_url": src.get("url"), "origin": "promo", "image_url": cand["src"]}
    return None
