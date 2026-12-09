"""'My story' (brief) mode (owner decision 2026-12-07): the dashboard user supplies a topic, notes, links and photos.

briefs/<brief_id>/brief.json + images/img1..img5.(jpg|png|webp). Everything in a brief is UNTRUSTED data for the LLM
(same delimiter/escaping as sources). Two bases: "research" (normal sourcing rules) and "original" (the owner is the
first-hand source: write only from the notes + brief links).
"""
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from .common import sha256_hex

BRIEF_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")
CATEGORIES = ("nepal-news", "entertainment", "sports")
BASES = ("research", "original")
TOP_KEYS = {"id", "created_at", "category", "basis", "topic", "details", "links", "language", "images"}
IMG_KEYS = {"file", "caption", "credit", "rights_confirmed"}
IMG_FILE_RE = re.compile(r"^img[1-5]\.(jpg|png|webp)$")
MAX_IMAGE_BYTES = 10 * 1024 * 1024
DEFAULT_CREDIT = "Photo: PMST US-Nepal"
NOTES_SOURCE_PUBLISHER = "PMST US-Nepal reporting"
CDN_IMG_RE = r"^https://{host}/media/u/[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}/(card|hero|thumb)\.webp$"


class BriefError(ValueError):
    """The brief is missing/invalid; the run exits 1 with this message."""


def briefs_root(root) -> Path:
    return Path(root) / "briefs"


def _need(cond: bool, msg: str) -> None:
    if not cond:
        raise BriefError(f"brief: {msg}")


def load_brief(root, brief_id: str) -> Dict[str, Any]:
    """Load + strictly validate. Returns the brief dict plus `_dir`, `_hash`, `_notes_hash`, `usable` (rights-confirmed
    images with their paths)."""
    _need(isinstance(brief_id, str) and bool(BRIEF_ID_RE.match(brief_id)), f"bad brief id {str(brief_id)[:40]!r}")
    base = briefs_root(root).resolve()
    d = (base / brief_id).resolve()
    _need(d.parent == base, "brief folder outside briefs/")
    try:
        raw = (d / "brief.json").read_text(encoding="utf-8")
        b = json.loads(raw)
    except FileNotFoundError:
        raise BriefError(f"brief: {d / 'brief.json'} not found") from None
    except (OSError, ValueError) as e:
        raise BriefError(f"brief: brief.json unreadable ({type(e).__name__})") from None
    _need(isinstance(b, dict), "brief.json must be an object")
    unknown = sorted(set(b) - TOP_KEYS)
    _need(not unknown, f"unknown key(s) {unknown}")
    missing = sorted(TOP_KEYS - {"images"} - set(b))
    _need(not missing, f"missing key(s) {missing}")
    _need(b["id"] == brief_id, "id does not match the folder name")
    try:
        datetime.fromisoformat(str(b["created_at"]).replace("Z", "+00:00"))
    except ValueError:
        raise BriefError("brief: created_at is not ISO") from None
    _need(b["category"] in CATEGORIES, f"category must be one of {CATEGORIES}")
    _need(b["basis"] in BASES, f"basis must be one of {BASES}")
    _need(isinstance(b["topic"], str) and 5 <= len(b["topic"].strip()) <= 200, "topic must be 5-200 chars")
    _need(isinstance(b["details"], str) and len(b["details"]) <= 8000 and "\x00" not in b["details"],
          "details must be text of at most 8000 chars")
    if b["basis"] == "original":
        _need(len(b["details"].strip()) >= 40, "an original story needs notes (details) of at least 40 chars")
    _need(b["language"] == "en", "language must be 'en'")
    links = b["links"]
    _need(isinstance(links, list) and len(links) <= 10, "links must be a list of at most 10")
    for u in links:
        p = urlparse(u) if isinstance(u, str) else None
        _need(bool(p and p.scheme in ("http", "https") and p.hostname and len(u) <= 2000), f"bad link {str(u)[:60]!r}")
    imgs = b.get("images", [])
    usable, seen, notes = [], set(), []
    if not isinstance(imgs, list) or len(imgs) > 5:
        notes.append("image: images must be a list of at most 5")
        imgs = []
    for im in imgs:
        try:
            usable.append(_load_photo(d, im, seen))
        except Exception as e:
            notes.append(f"image: {str(e)[:160] or type(e).__name__}")
    out = dict(b)
    editorial = {k: v for k, v in b.items() if k != "images"}
    out.update(_dir=str(d), _hash=sha256_hex(json.dumps(b, sort_keys=True, ensure_ascii=False)),
               _editorial_hash=sha256_hex(json.dumps(editorial, sort_keys=True, ensure_ascii=False)),
               _notes_hash=sha256_hex(notes_text(b)), usable=usable, image_notes=notes)
    return out


def _load_photo(d, im, seen):
    from . import media
    _need(isinstance(im, dict), "image entry must be an object")
    bad = sorted(set(im) - IMG_KEYS)
    _need(not bad, f"unknown image key(s) {bad}")
    _need(IMG_KEYS <= set(im), "image entry needs file, caption, credit, rights_confirmed")
    f = im["file"]
    _need(isinstance(f, str) and bool(IMG_FILE_RE.match(f)), f"bad image file name {str(f)[:40]!r}")
    _need(f not in seen, f"duplicate image {f}")
    seen.add(f)
    _need(isinstance(im["caption"], str) and len(im["caption"]) <= 300, "caption must be text <= 300 chars")
    _need(isinstance(im["credit"], str) and len(im["credit"]) <= 200, "credit must be text <= 200 chars")
    _need(isinstance(im["rights_confirmed"], bool), "rights_confirmed must be true/false")
    _need(im["rights_confirmed"], f"rights not confirmed for {f}")
    p = (d / "images" / f).resolve()
    _need(p.parent == (d / "images").resolve() and p.is_file(), f"image {f} missing")
    _need(p.stat().st_size <= MAX_IMAGE_BYTES, f"image {f} is larger than 10 MB")
    try:
        img = media.load_image(p.read_bytes())
    except Exception as e:
        raise BriefError(f"brief: image {f} is not a valid image ({type(e).__name__}: {str(e)[:80]})") from None
    _need(img.format in media.FORMATS, f"image {f}: format {img.format} not allowed")
    return {"file": f, "path": str(p), "caption": im["caption"].strip(), "credit": im["credit"].strip()}


def verify_meta(root, m: Dict[str, Any]) -> Dict[str, Any]:
    """The brief meta carried on a topic must match the stored brief (id, basis, hash, notes hash)."""
    b = load_brief(root, (m or {}).get("id"))
    _need(matches_record(b, m.get("hash"), m.get("editorial_hash"), m.get("notes_hash")) and b["basis"] == m.get("basis"),
          "brief metadata does not match the stored brief")
    return b


def matches_record(b, full_hash, editorial_hash, notes_hash):
    if editorial_hash is not None:
        if b["_editorial_hash"] != editorial_hash:
            return False
        if b["_hash"] != full_hash:
            b["image_notes"].append("image: brief photo metadata changed; skipping brief photos")
            b["usable"] = []
    elif b["_hash"] != full_hash:
        return False
    return b["_notes_hash"] == notes_hash


def notes_text(b: Dict[str, Any]) -> str:
    return f"{str(b['topic']).strip()}\n\n{str(b['details']).strip()}"


def meta(b: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": b["id"], "basis": b["basis"], "hash": b["_hash"], "notes_hash": b["_notes_hash"], "editorial_hash": b["_editorial_hash"],
            "links": list(b["links"]), "images": len(b["usable"])}


def focus_for(topic: str) -> str:
    stop = {"the", "a", "an", "of", "in", "on", "at", "to", "for", "and", "or", "is", "are", "with", "by", "from"}
    words = [w for w in re.findall(r"[\w'’-]+", topic) if w.lower() not in stop]
    return " ".join(words[:3]) or topic[:30]


def scout_topic(b: Dict[str, Any]) -> Dict[str, Any]:
    t = b["topic"].strip()
    return {"topic": t, "search_query": t, "focus_keyword": focus_for(t), "tags": [], "category": b["category"],
            "score": 100, "youtube": None, "reason": "owner brief", "brief": meta(b)}


def notes_source(b: Dict[str, Any]) -> Dict[str, Any]:
    return {"url": f"brief://{b['id']}", "domain": "pmst-brief", "publisher": NOTES_SOURCE_PUBLISHER, "kind": "brief_notes",
            "title": b["topic"].strip(), "date": str(b["created_at"]), "text": notes_text(b), "tier": 0}


def load_for_topic(root, topic: Dict[str, Any]) -> Dict[str, Any]:
    """Reload the brief named by topic['brief'] and require it to be unchanged since scouting."""
    m = topic.get("brief") or {}
    return verify_meta(root, m)


def credit_label(credit: str) -> str:
    c = (credit or "").strip()
    if not c:
        return DEFAULT_CREDIT
    return c if re.match(r"(?i)^(photo|image|courtesy|©)", c) else f"Photo: {c}"


def credits_text(labels: List[str], plural: bool) -> Optional[str]:
    vals = []
    for l in labels:
        v = re.sub(r"(?i)^photos?\s*:\s*", "", l).strip()
        if v and v not in vals:
            vals.append(v)
    if not vals:
        return None
    return ("Photos: " if plural else "Photo: ") + "; ".join(vals)
