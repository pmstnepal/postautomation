"""Stage 4: featured image via the licensed-first chain, then upload through /media/upload.

image_policy "licensed_or_card" order:
  a) source og:image, ONLY when the source's domain is in cfg["image_ok_domains"]  -> "Photo: <Publisher>"
  b) Wikimedia Commons (PD / CC0 / CC BY / CC BY-SA)                                 -> "Photo: <Author>, <License>, via Wikimedia Commons"
  c) branded 1200x630 title card made with Pillow                                    -> no credit needed
Never AI images, never a hotlinked URL, never featuredImage: only imageKey = media/u/<uuid> is sent, and only after the
image processor's thumb.webp is live on the CDN (otherwise the article is posted without an image: "image_pending").
All network fetches use the SSRF-guarded fetch_bytes.
"""
import io
import json
import logging
import re
import time
import warnings
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, unquote, urlencode, urlparse

from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import cards, promo, source_policy, yt_embed
from .common import external_id, registrable_domain
from . import codex_images, gallery, imgguard, photo_fit, source_images
from .source_gatherer import fetch_bytes, fetch_html

log = logging.getLogger(__name__)
BRAND_RGB = (0xFE, 0x52, 0x52)  # #fe5252
CARD_SIZE = (1200, 630)
MAX_FETCH_BYTES = 10 * 1024 * 1024
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MIN_WIDTH = 400
MAX_IMAGE_PIXELS = 40_000_000
ALLOWED_FORMATS = ("JPEG", "PNG", "WEBP", "GIF")
FORMATS = {"JPEG": ("image/jpeg", ".jpg"), "PNG": ("image/png", ".png"), "WEBP": ("image/webp", ".webp")}
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
COMMONS_UA = "PMSTNewsBot/1.0 (https://pmstusnepal.com; editorial image lookup) python-requests"
STOPWORDS = {"the", "a", "an", "of", "in", "on", "at", "to", "for", "and", "or", "is", "are", "was", "with", "by",
             "from", "as", "after", "over", "new", "says", "say"}
# Free-licence short names Commons reports in extmetadata.LicenseShortName (NC/ND/GFDL/fair-use never match).
_FREE_LICENSE = re.compile(r"^(cc0\b.*|public domain.*|pd[-\s].*|pdm\b.*|cc[- ]by(-sa)?[- ]\d.*)$", re.I)
_RAW_KEY = re.compile(r"^uploads/raw/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.[a-z0-9]+$", re.I)


class MediaError(RuntimeError):
    pass


def raw_key_to_media_key(raw_key: str) -> str:
    """uploads/raw/<uuid>.<ext> -> media/u/<uuid> (mirrors rawKeyToMediaKey in the Angular media-upload.service.ts and
    the image processor's output prefix)."""
    m = _RAW_KEY.match(raw_key or "")
    if not m:
        raise MediaError(f"unexpected upload key: {raw_key!r}")
    return f"media/u/{m.group(1).lower()}"


# ---- image handling ----------------------------------------------------------------

def load_image(data: bytes) -> Image.Image:
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)  # warning -> error, scoped to this call
        old = Image.MAX_IMAGE_PIXELS
        Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
        try:
            img = Image.open(io.BytesIO(data), formats=ALLOWED_FORMATS)
            img.load()
        finally:
            Image.MAX_IMAGE_PIXELS = old
    if img.width < MIN_WIDTH:
        raise ValueError(f"image too small ({img.width}px)")
    return img


def branded_layout(img: Image.Image, credit: str) -> Image.Image:
    """Extend the canvas with a brand-colour frame and credit strip. The photo pixels are never modified."""
    img = img.convert("RGB")
    border = max(6, img.width // 100)
    strip = max(28, img.height // 14)
    canvas = Image.new("RGB", (img.width + 2 * border, img.height + border + strip), BRAND_RGB)
    canvas.paste(img, (border, border))
    draw = ImageDraw.Draw(canvas)
    draw.text((border + 6, border + img.height + strip // 4), credit, fill=(255, 255, 255),
              font=_font(max(12, strip // 2)))
    return canvas


def encode(img: Image.Image, fmt: str) -> bytes:
    buf = io.BytesIO()
    if fmt == "JPEG":
        img.convert("RGB").save(buf, format="JPEG", quality=88)
    elif fmt == "WEBP":
        img.save(buf, format="WEBP", quality=88)
    else:
        img.save(buf, format=fmt)
    return buf.getvalue()


def prepare_upload(img: Image.Image, layout_credit: Optional[str] = None,
                   default_fmt: str = "JPEG") -> Tuple[bytes, str, str]:
    """-> (bytes, content_type, extension). Only jpeg/png/webp are uploaded; anything else (GIF, TIFF, BMP, ...) and
    anything with a branded frame becomes JPEG. Raises MediaError above 50 MB."""
    fmt = img.format if img.format in FORMATS else default_fmt
    if layout_credit is not None:
        img, fmt = branded_layout(img, layout_credit), "JPEG"
    data = encode(img, fmt)
    if len(data) > MAX_UPLOAD_BYTES:
        raise MediaError(f"image is {len(data)} bytes, above the {MAX_UPLOAD_BYTES} byte upload limit")
    ctype, ext = FORMATS[fmt]
    return data, ctype, ext


_FONT_CANDIDATES = ("NirmalaUI.ttf", "segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf", "arial.ttf")


def _font(size: int):
    for name in _FONT_CANDIDATES:  # Nirmala UI first: it also renders Devanagari headlines on Windows
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, width: int, max_lines: int) -> List[str]:
    lines: List[str] = []
    cur = ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if draw.textlength(trial, font=font) <= width or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(" .,") + "..."
    return lines


def make_card(headline: str) -> Image.Image:
    """Branded 1200x630 title card: dark background, #fe5252 accent bar, headline, 'PMST US-Nepal' mark."""
    w, h = CARD_SIZE
    img = Image.new("RGB", CARD_SIZE, (24, 24, 27))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 24, h], fill=BRAND_RGB)
    d.rectangle([80, 96, 200, 104], fill=BRAND_RGB)
    font = _font(64)
    lines = _wrap(d, headline.strip() or "PMST US-Nepal", font, w - 80 - 80, 5)
    y = 140
    for line in lines:
        d.text((80, y), line, fill=(255, 255, 255), font=font)
        y += 80
    d.text((80, h - 90), "PMST US-Nepal", fill=BRAND_RGB, font=_font(40))
    return img


# ---- sources a) og:image  b) Wikimedia Commons ---------------------------------------

def og_candidate(cfg: Dict[str, Any], topic: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """First source (best tier first) with an og:image whose domain the owner cleared in image_ok_domains."""
    ok = {registrable_domain(d) for d in (cfg.get("image_ok_domains") or [])}
    for s in topic["sources"]:
        if s.get("image") and registrable_domain(s["url"]) in ok:
            return {"image_url": s["image"], "credit": f"Photo: {s.get('publisher') or s['domain']}",
                    "page_url": s["url"]}
    return None


# Public-domain variants that are US-only (not worldwide PD) are excluded; PD-self, PD-old, CC0 stay.
_US_ONLY_PD = re.compile(r"\bpd[-\s]?us|united states|\bu\.?s\.? (government|gov)", re.I)
_CC_BY = re.compile(r"^cc[- ]by", re.I)


def commons_license_ok(short_name: Optional[str]) -> bool:
    s = (short_name or "").strip()
    return bool(s and _FREE_LICENSE.match(s) and not _US_ONLY_PD.search(s))


def _meta(info: Dict[str, Any], key: str) -> str:
    return str((info.get("extmetadata", {}).get(key) or {}).get("value") or "").strip()


def commons_credit(info: Dict[str, Any]) -> Optional[str]:
    """'Photo: <Author>, <License>, via Wikimedia Commons', or None when the file is not freely reusable."""
    lic = _meta(info, "LicenseShortName")
    if not commons_license_ok(lic) or _meta(info, "NonFree").lower() in ("true", "1", "yes") \
            or _meta(info, "Restrictions"):
        return None
    lic_url = _meta(info, "LicenseUrl")
    if _CC_BY.match(lic):  # CC BY / BY-SA credit must carry the licence link; fail closed without a valid one
        u = urlparse(lic_url)
        if u.scheme not in ("http", "https") or not (u.hostname or "").endswith("creativecommons.org"):
            return None
        lic = f"{lic} ({lic_url})"
    author = BeautifulSoup(_meta(info, "Artist"), "lxml").get_text(" ", strip=True)[:120]
    if not author:
        if not re.match(r"(?i)^(cc0|public domain|pd|pdm)", lic):
            return None  # CC BY / BY-SA require attribution; no author, no use
        author = "Unknown author"
    return f"Photo: {author}, {lic}, via Wikimedia Commons"


def commons_queries(topic_text: str) -> List[str]:
    words = [w for w in re.findall(r"[\w'-]+", topic_text) if w.lower() not in STOPWORDS]
    qs = [" ".join(words[:6])]
    if len(words) > 3:
        qs.append(" ".join(words[:3]))
    return [q for q in qs if q]


def commons_search(query: str, fetch: Callable = fetch_bytes) -> List[Dict[str, Any]]:
    params = {"action": "query", "format": "json", "generator": "search", "gsrnamespace": 6, "gsrlimit": 10,
              "gsrsearch": f"{query} filetype:bitmap", "prop": "imageinfo",
              "iiprop": "url|mime|size|extmetadata", "iiurlwidth": 1600,
              "iiextmetadatafilter": "LicenseShortName|LicenseUrl|Artist|NonFree|Restrictions|ImageDescription|ObjectName|Categories|DateTimeOriginal|DateTime"}
    data, _ = fetch(f"{COMMONS_API}?{urlencode(params, quote_via=quote)}", 2_000_000, ua=COMMONS_UA)
    pages = (json.loads(data).get("query") or {}).get("pages") or {}
    out = []
    for p in sorted(pages.values(), key=lambda p: p.get("index", 0)):
        info = (p.get("imageinfo") or [None])[0]
        if info:
            out.append(info)
    return out


def commons_candidate(topic: Dict[str, Any], fetch: Callable = fetch_bytes) -> Optional[Dict[str, str]]:
    for q in commons_queries(topic["topic"]):
        for info in commons_search(q, fetch):
            credit = commons_credit(info)
            url = info.get("thumburl") or info.get("url")
            if credit and url and info.get("mime") in ("image/jpeg", "image/png", "image/webp") \
                    and int(info.get("width") or 0) >= MIN_WIDTH:
                from . import relevance
                fname = unquote(str(info.get("descriptionurl") or url).rsplit("/", 1)[-1]).lower().replace("_", " ")
                return {"image_url": url, "credit": credit, "page_url": info.get("descriptionurl") or url,
                        "ua": COMMONS_UA, "subject_hit": any(e in fname for e in relevance.entities(topic))}
    return None


OPENVERSE_API = "https://api.openverse.org/v1/images/"
_OV_LICENSE = {"cc0": "CC0 1.0", "by": "CC BY", "by-sa": "CC BY-SA"}


def openverse_credit(r: Dict[str, Any]) -> Optional[str]:
    """'Photo: <creator>, CC BY 4.0 (<licence url>), via Openverse' - CC0 / BY / BY-SA only; BY/BY-SA need creator + a creativecommons.org
    licence link (fail closed)."""
    lic = str(r.get("license") or "").lower()
    if lic not in _OV_LICENSE:
        return None
    ver = str(r.get("license_version") or "").strip()
    name = f"{_OV_LICENSE[lic]} {ver}".strip() if lic != "cc0" else "CC0 1.0"
    creator = re.sub(r"\s+", " ", str(r.get("creator") or "")).strip()[:100]
    if lic != "cc0":
        u = urlparse(str(r.get("license_url") or ""))
        if not creator or u.scheme not in ("http", "https") or not (u.hostname or "").endswith("creativecommons.org"):
            return None
        return f"Photo: {creator}, {name} ({r['license_url']}), via Openverse"
    return f"Photo: {creator or 'Unknown author'}, {name}, via Openverse"


def openverse_candidate(topic: Dict[str, Any], fetch: Callable = fetch_bytes) -> Optional[Dict[str, str]]:
    from . import relevance
    ents = relevance.entities(topic)
    if not ents:
        return None
    params = {"q": ents[0], "license": "cc0,by,by-sa", "page_size": 8, "category": "photograph", "mature": "false"}
    data, _ = fetch(f"{OPENVERSE_API}?{urlencode(params)}", 2_000_000, ua=COMMONS_UA)
    for r in (json.loads(data).get("results") or []):
        credit = openverse_credit(r)
        url = r.get("url")
        if credit and url and int(r.get("width") or 0) >= MIN_WIDTH and urlparse(url).scheme == "https":
            return {"image_url": url, "credit": credit, "page_url": r.get("foreign_landing_url") or url, "ua": COMMONS_UA,
                    "subject_hit": ents[0] in " ".join(str(r.get(k) or "") for k in ("title", "url")).lower()}
    return None



# ---- the ALLOWED image pool for collages / single photos (owner decision 2026-12-08) --------------------------------------------------------
# official YouTube thumbnail (from the official channel yt_embed found), Wikimedia Commons / Openverse CC0 / BY / BY-SA photos of the
# people / places / venue, public-domain flags. NEVER publisher / agency / staff news photos.

def short_credit(credit: str) -> str:
    c = re.sub(r"^(?:Photo|Image|Representative image)s?:\s*", "", str(credit or "")).strip()
    c = re.sub(r"\s*\(https?://[^)]*\)", "", c)
    return c.replace("via Wikimedia Commons", "Wikimedia Commons").replace(", via Openverse", " / Openverse")[:90]


def _strip_tags(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html or "")).strip()


def commons_infos(query: str, fetch: Callable = fetch_bytes, limit: int = 3) -> List[Dict[str, Any]]:
    out = []
    for info in commons_search(query, fetch):
        credit = commons_credit(info)
        url = info.get("thumburl") or info.get("url")
        if credit and url and info.get("mime") in ("image/jpeg", "image/png", "image/webp") and int(info.get("width") or 0) >= MIN_WIDTH:
            fname = unquote(str(info.get("descriptionurl") or url).rsplit("/", 1)[-1])
            cats = _meta(info, "Categories").replace("|", " ; ")
            out.append({"image_url": url, "credit": credit, "page_url": info.get("descriptionurl") or url, "ua": COMMONS_UA,
                        "origin": "commons", "title": str(info.get("descriptionurl") or url),
                        "text": f"{fname} {_strip_tags(_meta(info, 'ImageDescription'))} {_strip_tags(_meta(info, 'ObjectName'))}", "cats": cats,
                        "taken": _meta(info, "DateTimeOriginal") or ""})
            if len(out) >= limit:
                break
    return out


def openverse_infos(query: str, fetch: Callable = fetch_bytes, limit: int = 3) -> List[Dict[str, Any]]:
    params = {"q": query, "license": "cc0,by,by-sa", "page_size": 8, "category": "photograph", "mature": "false"}
    data, _ = fetch(f"{OPENVERSE_API}?{urlencode(params)}", 2_000_000, ua=COMMONS_UA)
    out = []
    for r in (json.loads(data).get("results") or []):
        credit = openverse_credit(r)
        url = r.get("url")
        if credit and url and int(r.get("width") or 0) >= MIN_WIDTH and urlparse(url).scheme == "https":
            tags = " ".join(str(t.get("name") if isinstance(t, dict) else t) for t in (r.get("tags") or []))
            out.append({"image_url": url, "credit": credit, "page_url": r.get("foreign_landing_url") or url, "ua": COMMONS_UA,
                        "origin": "openverse", "title": f"{r.get('title') or ''} {url}",
                        "text": f"{r.get('title') or ''} {tags} {unquote(url.rsplit('/', 1)[-1])}", "taken": str(r.get("created_on") or "")[:10]})
            if len(out) >= limit:
                break
    return out


def flag_info(team: str, fetch: Callable = fetch_bytes) -> Optional[Dict[str, Any]]:
    """A public-domain / CC0 flag file from Commons ('Flag of <team>')."""
    for info in commons_search(f"Flag of {team}", fetch):
        lic = _meta(info, "LicenseShortName")
        url = info.get("thumburl") or info.get("url")
        if re.match(r"(?i)^(pd|public domain|cc0)", lic) and commons_license_ok(lic) and url and "flag" in str(info.get("descriptionurl") or url).lower() \
                and info.get("mime") in ("image/jpeg", "image/png", "image/webp"):
            return {"image_url": url, "credit": f"Image: Flag of {team}, {lic}, via Wikimedia Commons", "page_url": info.get("descriptionurl") or url,
                    "ua": COMMONS_UA, "origin": "flag", "title": "flag"}
    return None


def _load(fetch: Callable, info: Dict[str, Any]) -> Optional[Image.Image]:
    try:
        kw = {"ua": info["ua"]} if info.get("ua") else {}
        data, _ct = fetch(info["image_url"], MAX_FETCH_BYTES, **kw)
        im = load_image(data)
        li = imgguard.low_information(im)
        if li:
            log.info("pool image skipped (%s): %s", info.get("origin"), li)
            return None
        return im
    except Exception as e:
        log.info("pool image skipped (%s): %s", info.get("origin"), e)
        return None


def build_pool(cfg: Dict[str, Any], topic: Dict[str, Any], fetch: Callable, hard: bool, yt: Optional[Dict[str, str]],
               limit: int = 4, notes: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """-> [{image, credit, short, page_url, origin, subject_hit}] (<= limit). Hard news: photos of PLACES only, no thumbnail, no people."""
    from . import core_facts, relevance
    pool: List[Dict[str, Any]] = []
    seen: set = set()

    def add(info: Dict[str, Any], subject_hit: bool = False) -> None:
        if len(pool) >= limit or info["image_url"] in seen:
            return
        seen.add(info["image_url"])
        im = _load(fetch, info)
        if im is not None:
            pool.append({"image": im, "credit": info["credit"], "short": short_credit(info["credit"]), "page_url": info["page_url"],
                         "origin": info["origin"], "subject_hit": subject_hit})
    if yt and not hard:   # the official channel's own thumbnail (maxres, then hq)
        for variant in ("maxresdefault", "hqdefault"):
            before = len(pool)
            add({"image_url": f"https://i.ytimg.com/vi/{yt['videoId']}/{variant}.jpg", "credit": f"Image: {yt.get('channel') or 'official channel'} / YouTube",
                 "page_url": yt.get("url"), "origin": "youtube", "ua": None}, True)
            if len(pool) > before:
                break
    text = f"{topic.get('topic', '')} {topic.get('search_query', '')}"
    places = list(dict.fromkeys(d for _c, d in core_facts.find_places(text)))
    ents = [] if hard else [e.title() for e in relevance.entities(topic)]
    terms = [] if hard else photo_fit.story_terms(topic)[:2]
    combos = [f"{pl} {t}" for pl in places[:1] for t in terms]          # "Kathmandu summit": story-specific before the bare place
    queries = (ents + combos + places)[:5] or ([] if hard else commons_queries(str(topic.get("topic", "")))[:2])   # generic fallback
    ov_left = 2 if cfg.get("openverse", True) else 0
    cands: List[Tuple[Dict[str, Any], bool, Dict[str, Any]]] = []
    seen_c: set = set()

    def consider(infos: List[Dict[str, Any]], q: str) -> None:
        for info in infos:
            if info["image_url"] in seen_c:
                continue
            seen_c.add(info["image_url"])
            fit_ = photo_fit.assess(topic, info.get("text") or info.get("title") or "", info.get("taken") or "", info.get("cats") or "")
            if not fit_["ok"]:
                if notes is not None:
                    notes.append(f"photo skipped ({info['origin']} {info['page_url'][-60:]}): {fit_['why']}")
                continue
            cands.append((info, q.lower() in info["title"].lower().replace("_", " "), fit_))
    for q in queries:
        if len(cands) >= 12 or (len(cands) >= 6 and any(c[2]["neutral"] for c in cands)):
            break
        try:
            consider(commons_infos(q, fetch, 6), q)
        except Exception as e:
            log.info("commons pool query %r failed: %s", q, e)
        if sum(1 for c in cands if c[2]["story"] >= 1) < 2 and ov_left:
            ov_left -= 1
            try:
                consider(openverse_infos(q, fetch, 6), q)
            except Exception as e:
                log.info("openverse pool query %r failed: %s", q, e)
    story = sorted([c for c in cands if c[2]["story"] >= max(1, c[2]["need"]) and not hard], key=lambda c: -c[2]["story"])
    story = story[:1] + [c for c in story[1:] if c[2]["story"] >= 2 or c[2]["neutral"]]   # only the MAIN tile may rest on a single story term
    neutral = [c for c in cands if c[2]["neutral"] and c not in story]
    if story or pool:           # a MAIN tile that matches the story (or an official thumbnail), then neutral skyline/landscape fillers
        order = story + neutral
    else:                       # no story-specific photo: ONE neutral skyline/landscape, or none at all (designed card)
        order = neutral[:1]
        if not order and notes is not None:
            notes.append("no photo matched a story-specific term beyond the place name: designed card instead")
    for info, hit, _f in order:
        if len(pool) >= limit:
            break
        add(info, hit and _f["story"] >= 1)
    if topic.get("category") == "sports" and not hard and len(pool) < limit:   # team / country flags (public domain only)
        from . import cards
        m = cards._RESULT.search(str(topic.get("topic", ""))) or cards._VS.search(str(topic.get("topic", "")))
        for team in ([m.group("a").strip(), m.group("b").strip()] if m else [])[:2]:
            try:
                fi = flag_info(team, fetch)
            except Exception:
                fi = None
            if fi:
                add(fi, True)
    return pool[:limit]


# ---- upload + readiness poll ------------------------------------------------------------

def wait_until_ready(cdn: Optional[str], image_key: str, interval: float, timeout: float,
                     fetch: Callable = fetch_bytes, sleep: Callable = time.sleep,
                     clock: Callable = time.monotonic) -> bool:
    """Poll <cdn>/<imageKey>/thumb.webp (the image processor's marker output) until it exists or timeout."""
    if not cdn:
        return False
    url = f"{cdn.rstrip('/')}/{image_key}/thumb.webp"
    deadline = clock() + timeout
    while True:
        try:
            fetch(url, MAX_FETCH_BYTES)
            return True
        except Exception as e:  # 403/404 until the processor finishes
            log.debug("image not ready yet (%s): %s", url, e)
        if clock() + interval > deadline:
            return False
        sleep(interval)


def cdn_for(cfg: Dict[str, Any], media_cdn: Optional[str]) -> str:
    """The CDN base the embedded <img> points at: the target's media_cdn, else (dry runs on local) the prod CDN."""
    if media_cdn:
        return media_cdn.rstrip("/")
    for t in (cfg.get("api") or {}).values():
        if (t or {}).get("media_cdn"):
            return str(t["media_cdn"]).rstrip("/")
    return "https://media.invalid"


def process_brief_images(cfg, article, brief, api, dry_run, fetch, media_cdn, sleep, clock, result) -> bool:
    """Owner photos (rights_confirmed only): first = featured imageKey, the rest = figures embedded in the article.
    -> True when brief images were handled (the og/Commons/card chain is then skipped)."""
    from . import brief as briefmod
    imgs = brief["usable"]
    if not imgs:
        return False
    cdn = cdn_for(cfg, media_cdn)
    labels, figures = [], []
    original = brief["basis"] == "original"
    for i, im in enumerate(imgs):
        try:
            img = load_image(open(im["path"], "rb").read())
            fmt0 = img.format
            img = ImageOps.exif_transpose(img)   # apply the camera orientation; re-encoding then drops all EXIF/GPS
            img.format = fmt0
            data, ctype, ext = prepare_upload(img, None, "JPEG")
            if dry_run or api is None:
                key, ready = f"media/u/00000000-0000-0000-0000-{i:012d}", True
            else:
                key = raw_key_to_media_key(api.upload_media(f"pmst-brief-{im['file']}".rsplit(".", 1)[0] + ext, ctype, data))
                ready = wait_until_ready(media_cdn, key, float(cfg["image_poll_interval_s"]),
                                         float(cfg["image_poll_timeout_s"]), fetch, sleep, clock)
        except Exception as e:   # one bad photo never fails the article
            log.warning("brief image %s skipped: %s", im["file"], e)
            result.setdefault("image_errors", []).append(f"{im['file']}: {e}")
            result.setdefault("image_notes", []).append(f"image: brief photo {im['file']} skipped ({type(e).__name__})")
            continue
        label = briefmod.credit_label(im["credit"])
        if i == 0:
            if ready:
                result.update(imageKey=key if not (dry_run or api is None) else None, image_source="brief")
                labels.append(label)
            else:
                result.update(image_source="image_pending", pending_image_key=key)
                result.setdefault("image_notes", []).append(f"image: brief photo {im['file']} is not ready on the CDN")
        elif ready:
            figures.append({"src": f"{cdn}/{key}/card.webp", "caption": im["caption"], "credit": im["credit"],
                            "file": im["file"]})
            labels.append(label)
        else:
            result.setdefault("image_errors", []).append(f"{im['file']}: not ready on the CDN, not embedded")
            result.setdefault("image_notes", []).append(f"image: brief photo {im['file']} is not ready on the CDN")
    if dry_run or api is None:
        result["upload"] = "skipped (dry run)"
    result.update(figures=figures, image_credit=briefmod.credits_text(labels, plural=original),
                  image_origin="brief", brief_images=len(imgs))
    if result.get("image_source") != "brief" and not figures:
        result["image_credit"] = None
    return True


def _gallery(cfg, topic, result, api, dry_run, fetch, media_cdn, sleep, clock, feat_pil, feat_url, yt, feat_yt, llm=None, story=None) -> None:
    """Optional gallery from already-fetched sources only (see gallery.py); never blocks, never raises."""
    def upload(im):
        data, ctype, ext = prepare_upload(im, default_fmt="JPEG")
        key = raw_key_to_media_key(api.upload_media(f"pmst-gallery{ext}", ctype, data))
        ok = wait_until_ready(media_cdn, key, float(cfg["image_poll_interval_s"]), float(cfg["image_poll_timeout_s"]), fetch, sleep, clock)
        return key if ok else None
    try:
        gallery.add(cfg, topic, result, api, dry_run, fetch, MAX_FETCH_BYTES, feat_pil, feat_url, yt, feat_yt, upload, llm, story)
    except Exception as e:
        result["gallery"] = {"count": 0, "credits": [], "skipped": [f"gallery error: {type(e).__name__}"], "status": "none"}


def process_article(cfg: Dict[str, Any], article: Dict[str, Any], api=None, dry_run: bool = True,
                    fetch: Callable = fetch_bytes, media_cdn: Optional[str] = None,
                    sleep: Callable = time.sleep, clock: Callable = time.monotonic, root=None, out_dir=None,
                    yt_key: Optional[str] = None, fetch_page: Optional[Callable] = None, llm=None) -> Dict[str, Any]:
    topic = article["topic"]
    from . import image_relevance
    _d = article.get("draft") or {}
    story = image_relevance.story_text(str(_d.get("title") or topic.get("topic") or ""), str(_d.get("html") or _d.get("content") or ""))
    yt = None
    result: Dict[str, Any] = {"topic": topic["topic"], "imageKey": None, "image_credit": None,
                              "image_source_url": None, "image_source": "none",
                              "youtubeLink": (topic.get("youtube") or {}).get("url")}
    try:   # source-embedded video first, then (release stories) the official-channel search; never blocks the post
        if not result["youtubeLink"]:
            from . import yt_link
            hard_ = source_policy.is_hard(cfg, topic)
            found = yt_link.pick(cfg, topic, topic.get("sources") or [], yt_key, hard=hard_, draft_title=str(article.get("draft", {}).get("title") or ""))
            if found:
                result.update(youtubeLink=found["url"], youtube_channel=found["channel"], youtube_title=found["title"][:120],
                              youtube_origin=found.get("origin"))
                if found.get("official"):
                    yt = found   # the official thumbnail step may use it (image chain order unchanged)
    except Exception as e:
        log.warning("youtube embed skipped for %r: %s", topic["topic"], e)
    notes = result["image_notes"] = list(cfg.get("_image_config_notes") or [])
    if cfg.get("image_policy") == "none":
        return result
    if topic.get("brief") and root is not None:
        try:
            from . import brief as briefmod
            b = briefmod.load_for_topic(root, topic)
            notes.extend(b.get("image_notes", []))
            if process_brief_images(cfg, article, b, api, dry_run, fetch, media_cdn, sleep, clock, result):
                if result.get("image_source") == "brief" or result.get("figures"):
                    return result
        except Exception as e:   # unreadable/changed brief: fall back to the licensed chain
            log.warning("brief images unavailable for %r: %s", topic["topic"], e)
            notes.append(f"image: brief images unavailable ({type(e).__name__})")
            result.update(imageKey=None, figures=[], image_credit=None, image_source="none")
    try:
        from . import core_facts
        draft = article["draft"]
        corpus = core_facts.corpus_for_topic(topic, cfg)
        hard = source_policy.is_hard(cfg, topic)   # hard news: a designed card only (no promo, no photos of people/events)
        base = {"headline": str(draft.get("title") or topic["topic"]), "category": topic.get("category", "")}
        origin, cand, img, layout, data_ = "card", {"credit": None, "page_url": None}, None, "default", dict(base)
        feat_pil, feat_url, feat_yt = None, None, False
        # 1. trailer / song / release topics: the OFFICIAL YouTube thumbnail of the official-channel video (maxresdefault, then hqdefault)
        try:
            release = yt and not hard and source_images.is_release_topic(topic)
        except Exception as e:
            notes.append(f"image: YouTube thumbnail selection failed ({type(e).__name__})")
            release = False
        if release:
            for variant in ("maxresdefault", "hqdefault"):
                try:
                    info = {"image_url": f"https://i.ytimg.com/vi/{yt['videoId']}/{variant}.jpg", "ua": None, "origin": "youtube"}
                    im = _load(fetch, info)
                    if im is not None:
                        layout, data_ = "photo", {"photo": im, "credit": f"Image: {yt.get('channel') or 'official channel'} / YouTube"}
                        origin, cand = "youtube", {"credit": data_["credit"], "page_url": yt.get("url")}
                        feat_pil, feat_url, feat_yt = im, info["image_url"], True
                        break
                except Exception as e:
                    notes.append(f"image: YouTube thumbnail failed ({type(e).__name__})")
        # 2. every other post: the SOURCE article's main image (og / twitter / first large in-article image), any publisher; re-hosted, credited
        if layout == "default":
            try:
                si = source_images.find(cfg, topic, fetch, MAX_FETCH_BYTES, notes)
                if si:
                    cand = {"credit": si["credit"], "page_url": si["page_url"]}
                    layout, data_ = "photo", {"photo": si["image"], "credit": si["credit"]}
                    origin = "source_image"
                    feat_pil, feat_url = si["image"], si["image_url"]
            except Exception as e:
                notes.append(f"image: source image unavailable ({type(e).__name__})")
        # 1c. CODEX ILLUSTRATION (B, publishable): entertainment / sports / soft news only, never hard news; any failure -> next step
        cx_prompts: Dict[str, str] = {}
        cx_info: Dict[str, Any] = {"status": "skipped", "reason": "", "seconds": 0.0, "paths": {}}
        cx_folder = None
        try:
            cx_on, cx_why = codex_images.enabled(cfg, dry_run)
            if cx_on:
                cx_folder = codex_images.post_folder(cfg, topic)
                codex_images.clear_review_outputs(cx_folder)
                cx_prompts = codex_images.build_prompts(topic, corpus, hard)
                if not codex_images.Budget.take(cfg):
                    cx_on, cx_why = False, f"codex_max_posts_per_run ({cfg.get('codex_max_posts_per_run', 4)}) reached"
        except Exception as e:
            cx_on, cx_why = False, f"Codex setup failed ({type(e).__name__})"
            notes.append(f"image: {cx_why}")
        if cx_on and layout == "default" and not hard:
            try:
                rb = codex_images.generate(cfg, cx_folder, "B-policy.png", cx_prompts["B"])
            except Exception as e:
                rb = {"status": "failed", "reason": type(e).__name__, "seconds": 0.0, "path": None}
            cx_info.update(B={k: rb[k] for k in ("status", "reason", "seconds", "path")})
            if rb["status"] == "ok":
                layout, data_ = "illustration", {"photo": rb["image"], "credit": codex_images.CREDIT}
                origin, cand = codex_images.ORIGIN, {"credit": codex_images.CREDIT, "page_url": None}
                cx_info["paths"]["B"] = rb["path"]
            else:
                result.setdefault("image_notes", []).append(f"image: Codex illustration: {rb['reason']}")
        elif cx_on and hard:
            cx_info["B"] = {"status": "skipped", "reason": "hard news keeps the code-drawn theme graphic"}
        elif not cx_on:
            cx_info["reason"] = cx_why
        # 2. COLLAGE (2-4 allowed images) or a SINGLE licensed photo with a source strip; never agency/staff photos
        if img is None and layout == "default" and cfg.get("image_policy") != "none":
            img_notes: List[str] = []
            try:
                pool = build_pool(cfg, topic, fetch, hard, yt, 4, img_notes)
            except Exception as e:
                notes.append(f"image: licensed photo lookup failed ({type(e).__name__})")
                pool = []
            result.setdefault("image_notes", []).extend(img_notes[:8])
            if len(pool) >= 2:
                caption = "Images: " + "; ".join(p["short"] for p in pool)
                layout, data_ = "collage", dict(base, images=[p["image"] for p in pool], caption=caption)
                credits = "; ".join(re.sub(r"^(?:Photo|Image|Representative image)s?:\s*", "", p["credit"]) for p in pool)
                origin, cand = "collage", {"credit": f"Images: {credits}", "page_url": None}
            elif len(pool) == 1:
                p = pool[0]
                generic = p["origin"] in ("commons", "openverse") and not p["subject_hit"]
                credit_ = p["credit"].replace("Photo:", "Representative image:", 1) if generic else p["credit"]
                layout, data_ = "photo", dict(base, photo=p["image"], label="Representative image" if generic else "", caption=p["short"])
                origin, cand = p["origin"], {"credit": credit_, "page_url": p["page_url"]}
        # 3. last resort: a designed card from VERIFIED facts (big number / quote / scoreline) or the headline card
        if img is None and layout == "default":
            try:
                layout, data_ = cards.pick_layout(cfg, topic, draft, corpus, hard)
            except Exception as e:
                notes.append(f"image: story card selection failed ({type(e).__name__})")
                layout, data_ = "default", dict(base)
            origin, cand = "card", {"credit": None, "page_url": None}
            if layout == "default" and cfg.get("theme_graphics", True):
                # 4. CODE-DRAWN THEME GRAPHIC (owner 2026-12-08): icons + subject name from verified facts; the plain headline card only if this fails
                try:
                    from . import theme
                    tkey, icons = theme.pick(topic, hard)
                    layout, data_ = "theme", dict(base, icons=icons, subject=theme.subject_name(topic, corpus))
                    cards.render("theme", data_)                      # fail early (missing icon files etc.) -> the plain card below
                    origin = "theme"
                    result.setdefault("image_notes", []).append(f"theme graphic: {tkey} icons {icons}")
                except Exception as e:
                    log.warning("theme graphic failed for %r: %s", topic["topic"], e)
                    notes.append(f"image: theme graphic failed ({type(e).__name__})")
                    layout, data_ = "default", dict(base)
        if img is None:   # designed card (layouts above, or the default headline card): render both variants
            data_ = dict(base, **data_)            # headline + credit always reach the layout (the band was empty when a branch forgot them)
            try:
                variants = cards.render_variants(layout, data_)
            except Exception as e:
                if layout == "default":
                    raise
                notes.append(f"image: {layout} rendering failed ({type(e).__name__}); using headline card")
                layout, data_ = "default", dict(base)
                origin, cand = "card", {"credit": None, "page_url": None}
                variants = cards.render_variants(layout, data_)
            img = variants["square"]
            result["card_layout"] = layout
            if out_dir is not None:
                try:
                    out_dir.mkdir(parents=True, exist_ok=True)
                    stem = re.sub(r"[^a-z0-9]+", "-", str(topic["topic"]).lower())[:50] or "card"
                    for variant in variants.values():
                        variant.save(out_dir / f"{stem}-{variant.width}x{variant.height}.png")
                except Exception as e:
                    notes.append(f"image: preview could not be saved ({type(e).__name__})")
        if cx_on and cx_folder is not None:   # A: creative image, saved for the owner's review ONLY (never uploaded / published)
            try:
                if codex_images.skip_a_same_as_b(topic, corpus, hard):
                    cx_info["A"] = {"status": "skipped", "reason": "A skipped: same as B"}
                else:
                    ra = codex_images.generate(cfg, cx_folder, "A-creative.png", cx_prompts["A"])
                    cx_info["A"] = {k: ra[k] for k in ("status", "reason", "seconds", "path")}
                    if ra["status"] == "ok":
                        cx_info["paths"]["A"] = ra["path"]
                if origin == codex_images.ORIGIN:
                    img_final = cards.render("illustration", data_, cards.SQUARE)
                    img_final.save(cx_folder / "B-final.png")
                    cx_info["paths"]["B-final"] = str(cx_folder / "B-final.png")
            except Exception as e:
                notes.append(f"image: Codex review files skipped ({type(e).__name__})")
            if all(v.get("status") != "ok" for v in (cx_info.get("A") or {}, cx_info.get("B") or {})):
                cx_info["status"] = "failed" if any(v.get("status") == "failed" for v in (cx_info.get("A") or {}, cx_info.get("B") or {})) else "skipped"
            else:
                cx_info["status"] = "ok"
            try:
                codex_images.write_prompts_md(cx_folder, cx_prompts, "B-final.png" if origin == codex_images.ORIGIN else origin, origin, cand["credit"], cx_info)
            except Exception as e:
                notes.append(f"image: Codex prompt report could not be saved ({type(e).__name__})")
        result["codex"] = cx_info
        credit = cand["credit"]
        try:
            data, ctype, ext = prepare_upload(img, default_fmt="PNG" if origin in ("card", "theme") else "JPEG")
        except Exception as e:
            if layout == "default":
                raise
            notes.append(f"image: {origin} encoding failed ({type(e).__name__}); using headline card")
            img = cards.render("default", base, cards.SQUARE)
            origin, cand, credit = "card", {"page_url": None}, None
            result["card_layout"] = "default"
            data, ctype, ext = prepare_upload(img, default_fmt="PNG")
        result.update(image_origin=origin, content_type=ctype, bytes=len(data))
        if dry_run or api is None:
            result.update(image_source=origin, image_credit=credit, image_source_url=cand["page_url"],
                          upload="skipped (dry run)")
            _gallery(cfg, topic, result, api, dry_run, fetch, media_cdn, sleep, clock, feat_pil, feat_url, yt, feat_yt, llm, story)
            return result
        raw_key = api.upload_media(f"pmst-{origin}{ext}", ctype, data)
        image_key = raw_key_to_media_key(raw_key)
        ready = wait_until_ready(media_cdn, image_key, float(cfg["image_poll_interval_s"]),
                                 float(cfg["image_poll_timeout_s"]), fetch, sleep, clock)
        if ready:
            result.update(imageKey=image_key, image_source=origin, image_credit=credit,
                          image_source_url=cand["page_url"])
        else:  # never post a key that does not resolve yet; also no credit for an image that is not shown
            log.warning("image for %r not ready on the CDN; posting without image (%s)", topic["topic"], image_key)
            result.update(image_source="image_pending", pending_image_key=image_key)
            notes.append("image: upload is not ready on the CDN; posting without a featured image")
        if ready:
            _gallery(cfg, topic, result, api, dry_run, fetch, media_cdn, sleep, clock, feat_pil, feat_url, yt, feat_yt, llm, story)
    except Exception as e:  # the image is optional; never fail the article for it
        log.warning("image skipped for %r: %s", topic["topic"], e)
        result["image_error"] = str(e)
        notes.append(f"image: {type(e).__name__}; posting without a featured image")
    return result


def uploadable_articles(ctx) -> List[Dict[str, Any]]:
    """Articles the publish stage will actually POST: not already in the state file, no draft problems, within the
    max-posts limit. Mirrors publisher.publish_all's skip order so no image is uploaded for an article it drops."""
    from . import publisher
    state = publisher.load_state(ctx.root / ctx.cfg["state_file"])
    limit = publisher.max_posts(ctx.cfg)
    from .config import category_limits
    limits, by_cat = category_limits(ctx.cfg), {}
    out = []
    for a in ctx.read("write")["articles"]:
        if a["draft"].get("problems"):
            continue
        if a.get("verification") is not None and not a["verification"].get("claims_verified"):
            continue   # the publish gate will refuse it: no image upload
        if external_id(a["topic"]["sources"][0]["url"]) in state:
            continue
        if len(out) >= limit:
            break
        cat = a["topic"].get("category")
        if limits and by_cat.get(cat, 0) >= limits.get(cat, 0):
            continue
        by_cat[cat] = by_cat.get(cat, 0) + 1
        out.append(a)
    return out


def run(ctx, api=None, media_cdn: Optional[str] = None, yt_key: Optional[str] = None) -> Dict[str, Any]:
    yt_embed.reset()
    codex_images.Budget.reset()
    items = [process_article(ctx.cfg, a, api, ctx.dry_run, media_cdn=media_cdn, root=ctx.root, out_dir=ctx.run_dir / "cards", yt_key=yt_key, llm=getattr(ctx, "llm", None))
             for a in uploadable_articles(ctx)]
    out = {"items": items}
    ctx.write("media", out)
    return out
