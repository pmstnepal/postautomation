"""The post image is the SOURCE article's own main image (owner decision 2026-12-08 night; owner accepts the copyright risk): og:image / twitter:image /
the first large in-article <img> of the post's sources (primary source first, then the others), any publisher incl. agencies - NO licence, poster, handout or
agency filtering. Only technical guards: SSRF-guarded size/bomb-limited fetch, decodable, >= 600 px wide, not a blank / logo / placeholder / og-default image.
It is re-hosted through the normal upload (never hotlinked). Credit "Photo: <photographer> / <publisher>" (photographer from the caption / alt / IPTC / EXIF),
else "Photo: <publisher>". Trailer / song / release topics use the official YouTube thumbnail instead (see media.py)."""
import logging
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image

from . import imgguard, publisher
from .handout import DEFAULT_NAME
from .promo import CREDIT_LEAD, NEPALI_CREDIT, SKIP_SRC, filename_of

log = logging.getLogger("pipeline.source_images")
MIN_WIDTH = 600
MAX_FETCHES = 8
PER_SOURCE = 2
RELEASE_RE = re.compile(r"trailer|teaser|\bsong\b|music video|\bmv\b|official video|lyric|movie release|film release|releases?\b|\balbum\b|\bsingle\b|"
                        r"first look|गीत|ट्रेलर|रिलिज", re.I)
_CUT = re.compile(r"\s*(?:[/|,(]|\bvia\b|\bcourtesy\b|\bfile\b|\.\s|\s-\s).*$", re.I)


def is_release_topic(topic: Dict[str, Any]) -> bool:
    return bool(RELEASE_RE.search(f"{topic.get('topic', '')} {topic.get('search_query', '')}"))


def _clean_who(who: str) -> Optional[str]:
    w = _CUT.sub("", str(who or "")).strip(" .:;-/|,\"'")
    if not (2 <= len(w) <= 60) or w.isdigit() or re.search(r"(?i)all rights|copyright|©|unknown|^photo$|^image$", w):
        return None
    return w


def meta_artist(img: Image.Image) -> Optional[str]:
    """EXIF Artist / IPTC by-line or credit of the image file itself."""
    names: List[str] = []
    try:
        ex = img.getexif()
        names.append(str(ex.get(0x013B) or ""))
    except Exception:
        pass
    try:
        from PIL import IptcImagePlugin
        iptc = IptcImagePlugin.getiptcinfo(img) or {}
        for key in ((2, 80), (2, 110)):
            v = iptc.get(key)
            if isinstance(v, bytes):
                names.append(v.decode("utf-8", "ignore"))
            elif isinstance(v, list) and v:
                names.append(v[0].decode("utf-8", "ignore") if isinstance(v[0], bytes) else str(v[0]))
    except Exception:
        pass
    for n in names:
        c = _clean_who(n)
        if c:
            return c
    return None


def caption_photographer(*texts: Any) -> Optional[str]:
    """'Photo: <name>' / 'Photo by <name>' / 'तस्बिर: <name>' / 'फोटो: <name>' in the caption / figcaption / alt near the image."""
    blob = " ".join(str(t) for t in texts if t)
    for rx in (CREDIT_LEAD, NEPALI_CREDIT):
        for m in rx.finditer(blob):
            c = _clean_who(m.group("who"))
            if c:
                return c
    return None


def credit_line(who: Optional[str], pub: str) -> str:
    if who and who.lower().replace(" ", "") != pub.lower().replace(" ", ""):
        return f"Photo: {who} / {pub}"
    return f"Photo: {pub}"


def candidates(topic: Dict[str, Any]) -> List[Dict[str, Any]]:
    """og/twitter image + the first large in-article image of each source, primary source first."""
    out, seen = [], set()
    for s in topic.get("sources") or []:
        if s.get("from_brief") or not s.get("url"):
            continue
        items = ([{"src": s.get("image"), "alt": "", "caption": ""}] if s.get("image") else []) + list(s.get("images") or [])
        n = 0
        for it in items:
            src = it.get("src")
            if not src or src in seen or SKIP_SRC.search(src) or DEFAULT_NAME.search(filename_of(src)):
                continue
            seen.add(src)
            out.append(dict(it, source=s))
            n += 1
            if n >= PER_SOURCE:
                break
    return out[:MAX_FETCHES]


def find(cfg: Dict[str, Any], topic: Dict[str, Any], fetch: Callable, max_bytes: int, notes: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """-> {'image', 'credit', 'page_url', 'image_url'} - the largest valid candidate - or None."""
    from .media import load_image
    best: Optional[Tuple[int, Dict[str, Any], Image.Image]] = None
    for c in candidates(topic):
        try:
            data, _ct = fetch(c["src"], max_bytes)
            img = load_image(data)
        except Exception as e:
            log.info("source image skipped: %s", e)
            continue
        why = f"too narrow ({img.width}px)" if img.width < MIN_WIDTH else imgguard.low_information(img)
        if why:
            if notes is not None:
                notes.append(f"source image skipped ({c['source'].get('domain')}): {why}")
            continue
        area = img.width * img.height
        if best is None or area > best[0]:
            best = (area, c, img)
    if best is None:
        if notes is not None:
            notes.append("source image: none usable on the post's sources")
        return None
    _a, c, img = best
    s = c["source"]
    pub = publisher.display_name(s["url"], s.get("publisher"), cfg.get("publisher_names"))
    who = caption_photographer(c.get("caption"), c.get("alt")) or meta_artist(img)
    return {"image": img, "credit": credit_line(who, pub), "page_url": s["url"], "image_url": c["src"]}
