"""Shared-handout images (owner rule 2026-12-08): an image that the SAME story carries on >= 2 independent outlets, with no agency or named
photographer credit anywhere, is treated as a handout and may be used as-is. Matching is by perceptual hash of the pixels (dHash after
resize), never by file name. Not for hard news. All downloads go through the caller's SSRF-guarded byte fetch, capped per topic."""
import logging
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image

from .common import registrable_domain
from . import imgguard, syndication
from .promo import (CREDIT_LEAD, NEPALI_CREDIT, SKIP_SRC, SAFE_CREDIT_LEAD, agency_hit, filename_of, metadata_text, _words)

log = logging.getLogger("pipeline.handout")
MAX_FETCHES = 6          # extra image downloads per topic
HASH_DISTANCE = 4        # of 64 bits: strict
MIN_SIDE = 400
BITS_BAND = (20, 44)     # a sane dHash has 20-44 set bits of 64: flat / logo-on-white images hash to ~0 or ~64 and would "match" anything
DEFAULT_NAME = re.compile(r"og[-_]?default|default[-_]?(?:share|og|image|img|thumb)|share[-_]?default|logo|placeholder|no[-_]?image|noimage|fallback|"
                          r"site[-_]?image|brand|favicon|sprite", re.I)
_DEFAULTS: Dict[str, Optional[int]] = {}   # registrable domain -> dHash of the outlet's homepage og:image (once per domain per run)


def reset_cache() -> None:
    _DEFAULTS.clear()


def dhash(img: Image.Image) -> int:
    g = img.convert("L").resize((9, 8), Image.LANCZOS)
    px = list(g.getdata())
    bits = 0
    for r in range(8):
        for c in range(8):
            bits = (bits << 1) | (1 if px[r * 9 + c] > px[r * 9 + c + 1] else 0)
    return bits


def distance(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def _page_credit(page: Dict[str, Any], it: Dict[str, Any]) -> Optional[str]:
    """Any credit marker on the page or around the image: agency (anywhere in caption/alt/file name/URL) or a named photo credit in the caption /
    alt / page text. Any single hit rejects the image."""
    near = " ".join(str(x) for x in (it.get("alt"), it.get("caption"), filename_of(it["src"]), it["src"]) if x)
    hit = agency_hit(near)
    if hit:
        return hit
    for rx in (CREDIT_LEAD, NEPALI_CREDIT):
        for m in rx.finditer(f"{near} {page.get('text') or ''}"):
            if not SAFE_CREDIT_LEAD.match(m.group("who").strip()):
                return m.group(0)
    return None


def candidates(topic: Dict[str, Any], pages: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """One og image + the first in-article image per page, one page per registrable domain, ordered page by page."""
    out, seen_dom = [], set()
    for p in list(topic.get("sources") or []) + list(pages or []):
        if p.get("from_brief") or not p.get("url"):
            continue
        dom = registrable_domain(p["url"])
        if dom in seen_dom:
            continue
        seen_dom.add(dom)
        items = ([{"src": p["image"], "alt": "", "caption": ""}] if p.get("image") else []) + list(p.get("images") or [])[:1]
        for it in items:
            if it.get("src") and not SKIP_SRC.search(it["src"]) and not DEFAULT_NAME.search(filename_of(it["src"])):
                out.append(dict(it, page=p, domain=dom))
    return out


def _group_keys(rows: List[Tuple], cfg: Dict[str, Any]) -> int:
    """Number of INDEPENDENT outlets among the rows: media-group / registrable-domain families count once, and so do near-identical reposts."""
    owner = {}
    for name, doms in (cfg.get("media_groups") or {}).items():
        for d in doms or []:
            owner[registrable_domain(d)] = name
    parent = list(range(len(rows)))

    def find_(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    keys = [owner.get(r[0]["domain"], r[0]["domain"]) for r in rows]
    sh = [syndication.shingles((r[0]["page"].get("text") or "")) for r in rows]
    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            if keys[i] == keys[j] or (sh[i] and sh[j] and syndication.jaccard(sh[i], sh[j]) >= syndication.TEXT_JACCARD):
                parent[find_(j)] = find_(i)
    return len({find_(i) for i in range(len(rows))})


def _outlet_default(domain: str, fetch: Callable, fetch_page: Optional[Callable], max_bytes: int, budget: List[int]) -> Optional[int]:
    """dHash of the outlet's homepage og:image (its default share image), fetched once per domain per run, inside the image-fetch cap."""
    from .media import load_image
    if domain in _DEFAULTS:
        return _DEFAULTS[domain]
    h = None
    if fetch_page is not None and budget[0] > 0:
        try:
            final, html = fetch_page(f"https://{domain}/")
            m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', html, re.I)
            if m:
                from urllib.parse import urljoin
                budget[0] -= 1
                data, _ct = fetch(urljoin(final, m.group(1)), max_bytes)
                h = dhash(load_image(data))
        except Exception as e:
            log.info("homepage default image of %s unavailable: %s", domain, e)
    _DEFAULTS[domain] = h
    return h


def find(cfg: Dict[str, Any], topic: Dict[str, Any], fetch: Callable, max_bytes: int, hard: bool = False,
         pages: Optional[List[Dict[str, Any]]] = None, fetch_page: Optional[Callable] = None,
         notes: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """-> {'image', 'credit': 'Image: via A, B', 'page_url'} or None."""
    from .media import load_image
    def note(msg: str) -> None:
        if notes is not None:
            notes.append("handout: " + msg)
    if hard or not cfg.get("handout_images", True):
        note("not used (hard news or switched off)")
        return None
    cands = candidates(topic, pages)[:4]
    if len({c["domain"] for c in cands}) < 2:
        note(f"images found on {len({c['domain'] for c in cands})} outlet(s); at least 2 independent outlets needed")
        return None
    budget = [MAX_FETCHES]
    rows = []
    for c in cands:
        if budget[0] <= 0:
            break
        budget[0] -= 1
        try:
            data, _ct = fetch(c["src"], max_bytes)
            img = load_image(data)
        except Exception as e:
            log.info("handout candidate skipped: %s", e)
            continue
        bad = _page_credit(c["page"], c) or agency_hit(metadata_text(img))   # a credit on ANY copy of the image rejects the image
        if not bad and (imgguard.low_information(img) or max(img.size) < MIN_SIDE):
            bad = "low information"                                            # blank / logo-on-white / tiny / extreme shape: never a match
        h = dhash(img)
        if not bad and not (BITS_BAND[0] <= bin(h).count("1") <= BITS_BAND[1]):
            bad = "implausible hash"
        rows.append((c, img, h, bad))
        if bad:
            note(f"{c['domain']} image rejected ({bad})")
    for c, img, h, _b in rows:
        group = [r for r in rows if distance(h, r[2]) <= HASH_DISTANCE]
        if any(r[3] for r in group) or _group_keys(group, cfg) < 2:
            continue
        # the matching image must not be the outlets' own default share image
        if any((d := _outlet_default(dom, fetch, fetch_page, max_bytes, budget)) is not None and distance(h, d) <= HASH_DISTANCE
               for dom in {r[0]["domain"] for r in group}):
            continue
        names = list(dict.fromkeys(r[0]["page"].get("publisher") or r[0]["domain"] for r in group))[:3]
        best = max(group, key=lambda r: r[1].width * r[1].height)
        return {"image": best[1], "credit": "Image: via " + ", ".join(names), "page_url": best[0]["page"]["url"]}
    note("no image shared by two independent outlets without a credit")
    return None
