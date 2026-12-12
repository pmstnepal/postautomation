"""Optional, opportunistic photo gallery (owner decision 2026-12-09). The FEATURED image is the default flow; a gallery is added only when extra good
images are ALREADY available on what the pipeline fetched for this post: the other in-article images / og images of the post's source pages (primary
first; the sources already passed the relevance gate) and the official YouTube thumbnail if one was already found. NO new searches, NO new page fetches
(only the image downloads, capped by gallery_max_fetches_per_post). Same technical guards as the featured image (SSRF-guarded size/bomb-limited fetch,
decodable, >= gallery_min_width px, imgguard low-information), dHash de-dup against each other and the featured image. A gallery needs at least
gallery_min_images good images (else none); at most gallery_max_images. Never blocks: any problem -> no gallery + a note.

Site format (read-only check of pmst-api-service + news-detail.component.ts): ArticleRequest.galleryImages is a STRING holding a JSON array of image
keys ("media/u/<uuid>"), rendered by galleryUrls() (keys starting "media/" -> imageMapper, max 6, the featured image is skipped, no caption support), so
the credits go to the footer sources line as a compact " · Gallery: <credit>; <credit>" segment."""
import json
import logging
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image

from . import image_relevance, imgguard, publisher, source_images
from .handout import DEFAULT_NAME
from .promo import SKIP_SRC, filename_of

log = logging.getLogger("pipeline.gallery")
DEFAULTS = {"gallery_enabled": True, "gallery_min_images": 2, "gallery_max_images": 6, "gallery_min_width": 600, "gallery_max_fetches_per_post": 8}
_PREFIX = re.compile(r"^(?:Photo|Image)s?:\s*", re.I)
KEY_RE = re.compile(r"media/u/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)


def setting(cfg: Dict[str, Any], name: str) -> Any:
    v = cfg.get(name)
    return DEFAULTS[name] if v is None else v


def enabled(cfg: Dict[str, Any]) -> bool:
    return bool(setting(cfg, "gallery_enabled"))


def dhash(img: Image.Image) -> int:
    g = img.convert("L").resize((9, 8), Image.BILINEAR)
    px = list(g.tobytes())
    bits = 0
    for r in range(8):
        for c in range(8):
            bits = (bits << 1) | (1 if px[r * 9 + c] > px[r * 9 + c + 1] else 0)
    return bits


def near(a: int, b: int, dist: int = 6) -> bool:
    return bin(a ^ b).count("1") <= dist


def ahash(img: Image.Image) -> int:
    """8x8 average hash: robust to resizing/recompression (complements the gradient dHash)."""
    g = img.convert("L").resize((8, 8), Image.BILINEAR)
    px = list(g.tobytes())
    avg = sum(px) / 64.0
    bits = 0
    for v in px:
        bits = (bits << 1) | (1 if v > avg else 0)
    return bits


def fingerprint(img: Image.Image) -> Tuple[int, int]:
    return dhash(img), ahash(img)


def same_picture(a: Tuple[int, int], b: Tuple[int, int]) -> bool:
    """Perceptual near-duplicate (Flow v3): resized / recompressed / lightly cropped copies of one picture. Either hash very close, or both
    reasonably close."""
    dd, da = bin(a[0] ^ b[0]).count("1"), bin(a[1] ^ b[1]).count("1")
    return dd <= 6 or da <= 3 or (dd <= 10 and da <= 6)


def candidates(cfg: Dict[str, Any], topic: Dict[str, Any], featured_url: Optional[str], yt: Optional[Dict[str, Any]],
               featured_is_yt: bool = False, dropped: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """In-article images first, then og/twitter, per source (primary first), from the ALREADY fetched pages; then the YouTube thumbnail."""
    min_w = int(setting(cfg, "gallery_min_width"))
    def key(u):   # URL dedupe ignores query/fragment (resize parameters)
        return str(u or "").split("#")[0].split("?")[0]
    dropped = dropped if dropped is not None else []
    out, seen = [], {key(featured_url)} if featured_url else set()
    for s in topic.get("sources") or []:
        if s.get("from_brief") or not s.get("url"):
            continue
        items = list(s.get("images") or []) + ([{"src": s.get("image"), "alt": "", "caption": ""}] if s.get("image") else [])
        for it in items:
            src = it.get("src")
            if not src or key(src) in seen or SKIP_SRC.search(src) or DEFAULT_NAME.search(filename_of(src)):
                continue
            w = int(it.get("w") or 0)
            if 0 < w < min_w:
                continue
            pre = image_relevance.prefilter(it)   # ads / sponsors / logos / banners: dropped before any fetch (owner 2026-12-12)
            if pre:
                dropped.append({"src": src, "decision": "dropped", "stage": "prefilter", "reason": pre})
                continue
            seen.add(key(src))
            out.append(dict(it, source=s))
    if yt and yt.get("videoId") and not featured_is_yt:
        out.append({"src": f"https://i.ytimg.com/vi/{yt['videoId']}/maxresdefault.jpg", "alt": "", "caption": "", "youtube": yt})
    return out[:int(setting(cfg, "gallery_max_fetches_per_post"))]


def find(cfg: Dict[str, Any], topic: Dict[str, Any], fetch: Callable, max_bytes: int, featured: Optional[Image.Image] = None,
         featured_url: Optional[str] = None, yt: Optional[Dict[str, Any]] = None, featured_is_yt: bool = False,
         llm: Any = None, story: Optional[Tuple[str, str, List[str]]] = None) -> Dict[str, Any]:
    """-> {'items': [{'image','credit','image_url'}], 'skipped': [reasons]}. Items are only returned when >= gallery_min_images are good."""
    from .media import load_image
    skipped: List[str] = []
    records: List[Dict[str, Any]] = []
    min_w, mx, mn = int(setting(cfg, "gallery_min_width")), int(setting(cfg, "gallery_max_images")), int(setting(cfg, "gallery_min_images"))
    hashes: List[Tuple[int, int]] = []
    if featured is not None:
        try:
            hashes.append(fingerprint(featured))
        except Exception:
            pass
    items: List[Dict[str, Any]] = []
    for c in candidates(cfg, topic, featured_url, yt, featured_is_yt, records):
        if len(items) >= mx:
            break
        try:
            data, _ct = fetch(c["src"], max_bytes)
            img = load_image(data)
        except Exception as e:
            skipped.append(f"{filename_of(c['src'])[:40]}: {type(e).__name__}")
            continue
        why = (f"too narrow ({img.width}px)" if img.width < min_w else None) or image_relevance.shape_reason(img.width, img.height) \
            or imgguard.low_information(img)
        if why:
            skipped.append(f"{filename_of(c['src'])[:40]}: {why}")
            records.append({"src": c["src"], "decision": "dropped", "stage": "prefilter", "reason": why})
            continue
        try:
            h = fingerprint(img)
        except Exception as e:   # an image problem drops only this image
            skipped.append(f"{filename_of(c['src'])[:40]}: fingerprint failed ({type(e).__name__})")
            continue
        if any(same_picture(h, o) for o in hashes):
            skipped.append(f"{filename_of(c['src'])[:40]}: duplicate of another image")
            records.append({"src": c["src"], "decision": "dropped", "stage": "dup", "reason": "duplicate of another image"})
            continue
        hashes.append(h)
        if c.get("youtube"):
            credit = f"Image: {c['youtube'].get('channel') or 'official channel'} / YouTube"
        else:
            s = c["source"]
            pub = publisher.display_name(s["url"], s.get("publisher"), cfg.get("publisher_names"))
            credit = source_images.credit_line(source_images.caption_photographer(c.get("caption"), c.get("alt")) or source_images.meta_artist(img), pub)
        items.append({"image": img, "credit": credit, "image_url": c["src"]})
    if len(items) >= mn:   # content relation (ONE batched vision call; fail closed: error -> no gallery, the post goes on)
        verdicts = image_relevance.verdicts_or_none(llm, cfg, story or ("", "", []), [i["image"] for i in items])
        kept = []
        for n, it in enumerate(items):
            v = verdicts[n] if verdicts else None
            ok = bool(v) and image_relevance.keep(v)
            reason = (f"{v.get('kind')}: {v.get('reason', '')}"[:160] if v else "vision check unavailable: extra images dropped")
            records.append({"src": it["image_url"], "decision": "kept" if ok else "dropped", "stage": "vision", "reason": reason})
            if ok:
                kept.append(it)
            else:
                skipped.append(f"{filename_of(it['image_url'])[:40]}: not related ({reason[:60]})")
        items = kept
    if len(items) < mn:
        skipped.append(f"only {len(items)} good extra image(s) (< {mn}): no gallery")
        return {"items": [], "skipped": skipped, "images": records}
    return {"items": items, "skipped": skipped, "images": records}


def credit_text(credits: List[str], featured_credit: Optional[str] = None) -> str:
    """Compact deduplicated 'A / Pub; B / Pub' (the 'Photo:' lead is dropped; the footer segment says 'Gallery:')."""
    seen = {_PREFIX.sub("", featured_credit or "").strip().lower()} - {""}
    out: List[str] = []
    for c in credits:
        t = _PREFIX.sub("", str(c or "")).strip()
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return "; ".join(out)


def valid_keys(keys: Any) -> List[str]:
    return [k for k in (keys or []) if isinstance(k, str) and KEY_RE.fullmatch(k)] if isinstance(keys, list) else []


def payload_value(keys: List[str]) -> str:
    """ArticleRequest.galleryImages: a JSON array string of image keys."""
    return json.dumps(list(keys))


def add(cfg: Dict[str, Any], topic: Dict[str, Any], result: Dict[str, Any], api: Any, dry_run: bool, fetch: Callable, max_bytes: int,
        featured: Optional[Image.Image], featured_url: Optional[str], yt: Optional[Dict[str, Any]], featured_is_yt: bool,
        upload: Callable[[Image.Image], Optional[str]], llm: Any = None, story: Optional[Tuple[str, str, List[str]]] = None) -> None:
    """Fill result['galleryImages'] / ['gallery_credits'] / ['gallery'] summary. Never raises."""
    info: Dict[str, Any] = {"count": 0, "credits": [], "skipped": [], "status": "none"}
    result["gallery"] = info
    try:
        if not enabled(cfg):
            info["skipped"].append("gallery_enabled is off")
            return
        found = find(cfg, topic, fetch, max_bytes, featured, featured_url, yt, featured_is_yt, llm, story)
        info["skipped"] = found["skipped"][:12]
        info["images"] = found.get("images", [])
        items = found["items"]
        if not items:
            return
        if dry_run or api is None:
            info.update(count=len(items), credits=[i["credit"] for i in items], status="skipped upload (dry run)")
            return
        keys, credits = [], []
        for it in items:
            try:
                k = upload(it["image"])
            except Exception as e:
                info["skipped"].append(f"upload failed ({type(e).__name__})")
                continue
            if k:
                keys.append(k)
                credits.append(it["credit"])
            else:
                info["skipped"].append("upload not ready on the CDN")
        if len(keys) < int(setting(cfg, "gallery_min_images")):
            info["skipped"].append(f"only {len(keys)} gallery image(s) ready: no gallery")
            return
        result.update(galleryImages=keys, gallery_credits=credits)
        info.update(count=len(keys), credits=credits, status="added")
    except Exception as e:   # never blocks
        log.warning("gallery skipped: %s", e)
        info["skipped"].append(f"gallery error: {type(e).__name__}")
        result.pop("galleryImages", None)
        result.pop("gallery_credits", None)
        info.update(count=0, credits=[], status="none")
