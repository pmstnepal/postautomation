"""Designed story cards (Pillow, no AI): the brand look of PMST post images (owner request 2026-12-08: "we need interesting graphics").

Palette = config's color-palette rules: off-white/neutral backgrounds (#f3f4f6 / #e5e7eb / #d1d5db / white), text #4a4a6a (never the
deprecated #1a1a2e), muted #6b7280, brand #fe5252 ONLY as accents (badge, thin bars, marks - never large text or big backgrounds).
Fonts: Mukta (SIL OFL, Latin + Devanagari) bundled in assets/fonts. Pillow here has no libraqm: Devanagari renders but conjunct
shaping is approximate (headlines are English; Nepali only appears when a source title is quoted).

Layouts, chosen from VERIFIED facts only (every string on a card comes from the draft/sources that passed the facts checks):
  poster  - a promo poster inside our frame (the poster is only scaled, never cropped, tinted or written over)
  number  - BIG NUMBER ("13 crore")
  quote   - a verbatim quote with attribution
  score   - SCORELINE / VERSUS (teams + result; flags only when passed in from Wikimedia PD/CC files)
  photo   - licensed photo background + dark gradient + headline ("Representative image" label for generic scenes)
  default - headline card with a subtle pattern/gradient (never a plain colour)
"""
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
FONT_DIR = ROOT / "assets" / "fonts"
LOGO_PATH = ROOT / "assets" / "brand" / "logo.png"     # optional: dropped in by the owner; the wordmark is drawn when absent
WIDE, SQUARE = (1200, 630), (1080, 1080)

BG_TOP, BG_BOTTOM = (255, 255, 255), (229, 231, 235)          # #ffffff -> #e5e7eb
TEXT, MUTED = (74, 74, 106), (107, 114, 128)                  # #4a4a6a, #6b7280
BORDER, BORDER_DARK = (229, 231, 235), (209, 213, 219)        # #e5e7eb, #d1d5db
BRAND, BRAND_HOVER = (254, 82, 82), (255, 107, 107)           # #fe5252, #ff6b6b
WHITE = (255, 255, 255)
OVERLAY = (45, 45, 64)                                        # the text colour darkened for photo overlays
WEIGHTS = {"regular": "Mukta-Regular.ttf", "medium": "Mukta-Medium.ttf", "bold": "Mukta-Bold.ttf", "extrabold": "Mukta-ExtraBold.ttf"}
BADGES = {"entertainment": "ENTERTAINMENT", "sports": "SPORTS", "nepal-news": "NEWS", "housing-rental": "COMMUNITY"}


@lru_cache(maxsize=64)
def font(weight: str, size: int):
    try:
        return ImageFont.truetype(str(FONT_DIR / WEIGHTS.get(weight, WEIGHTS["regular"])), max(8, int(size)))
    except OSError:
        return ImageFont.load_default()


def text_w(f, s: str) -> float:
    return f.getlength(s) if hasattr(f, "getlength") else len(s) * 8


def line_h(f) -> int:
    a, d = f.getmetrics() if hasattr(f, "getmetrics") else (12, 4)
    return a + d


def wrap(s: str, f, max_w: float) -> List[str]:
    lines, cur = [], ""
    for word in str(s).split():
        t = f"{cur} {word}".strip()
        if text_w(f, t) <= max_w or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def fit(s: str, weight: str, box_w: float, box_h: float, max_size: int, min_size: int = 18, max_lines: int = 6, spacing: float = 0.98):
    """Largest font size at which `s` wraps into the box; the last line gets an ellipsis if it still does not fit."""
    for size in range(int(max_size), int(min_size) - 1, -2):
        f = font(weight, size)
        lines = wrap(s, f, box_w)
        if len(lines) <= max_lines and len(lines) * line_h(f) * spacing <= box_h and all(text_w(f, l) <= box_w for l in lines):
            return f, lines
    f = font(weight, min_size)
    lines = wrap(s, f, box_w)[:max_lines]
    if lines and text_w(f, lines[-1] + "…") > box_w:
        lines[-1] = lines[-1][: max(1, len(lines[-1]) - 3)]
    if lines:
        lines[-1] = lines[-1].rstrip(" .,;:") + "…"
    return f, lines


def draw_lines(d: ImageDraw.ImageDraw, xy: Tuple[float, float], lines: List[str], f, fill, spacing: float = 0.98) -> float:
    x, y = xy
    for l in lines:
        d.text((x, y), l, font=f, fill=fill)
        y += line_h(f) * spacing
    return y


# ---- background + chrome ---------------------------------------------------------------------------------------------------------------------

def canvas(size: Tuple[int, int]) -> Image.Image:
    """Soft vertical gradient + faint dot grid + a pale brand circle: a designed background, never a flat colour."""
    w, h = size
    img = Image.new("RGB", size, BG_TOP)
    px = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(h - 1, 1)
        px.line([(0, y), (w, y)], fill=tuple(int(BG_TOP[i] + (BG_BOTTOM[i] - BG_TOP[i]) * t) for i in range(3)))
    ov = Image.new("RGBA", size, (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)
    step = max(28, w // 34)
    for gx in range(int(w * 0.52), w, step):
        for gy in range(step // 2, h, step):
            od.ellipse([gx - 2, gy - 2, gx + 2, gy + 2], fill=BORDER_DARK + (150,))
    r = int(h * 0.62)
    od.ellipse([w - int(r * 0.55), h - int(r * 0.55), w + int(r * 0.45), h + int(r * 0.45)], fill=BRAND + (22,))
    return Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")


def chrome(img: Image.Image, category: str, dark: bool = False) -> Tuple[int, int, int, int]:
    """Category badge (top-left), PMST wordmark/logo (top-right), accent bar + site name (bottom). -> content box (x0, y0, x1, y1)."""
    w, h = img.size
    m = int(w * 0.055)
    d = ImageDraw.Draw(img)
    label = BADGES.get(category, "NEWS")
    bf = font("bold", max(16, int(h * 0.035)))
    bw, bh = int(text_w(bf, label) + h * 0.05), int(line_h(bf) + h * 0.022)
    d.rounded_rectangle([m, m, m + bw, m + bh], radius=bh // 2, fill=BRAND)
    d.text((m + (bw - text_w(bf, label)) / 2, m + (bh - line_h(bf)) / 2 - 1), label, font=bf, fill=WHITE)
    ink = WHITE if dark else TEXT
    if LOGO_PATH.exists():
        try:
            logo = Image.open(LOGO_PATH).convert("RGBA")
            lh = int(h * 0.08)
            logo = logo.resize((int(logo.width * lh / logo.height), lh))
            img.paste(logo, (w - m - logo.width, m), logo)
        except Exception:
            pass
    else:
        wf = font("extrabold", max(18, int(h * 0.04)))
        tag = "PMST US-Nepal"
        tw = text_w(wf, tag)
        d.rectangle([w - m - tw - 16, m + 6, w - m - tw - 10, m + 6 + line_h(wf) - 12], fill=BRAND)      # small accent mark
        d.text((w - m - tw, m), tag, font=wf, fill=ink)
    d.rectangle([0, h - 8, w, h], fill=BRAND)                                                                 # thin brand bar
    sf = font("medium", max(14, int(h * 0.028)))
    d.text((m, h - 8 - line_h(sf) - int(h * 0.02)), "pmstusnepal.com", font=sf, fill=(WHITE if dark else MUTED))
    return m, m + bh + int(h * 0.04), w - m, h - 8 - line_h(sf) - int(h * 0.05)


# ---- layouts ----------------------------------------------------------------------------------------------------------------------------------------

def default_card(size, data) -> Image.Image:
    img = canvas(size)
    x0, y0, x1, y1 = chrome(img, data.get("category", ""))
    f, lines = fit(data["headline"], "extrabold", x1 - x0, y1 - y0, int(size[1] * 0.15), 26, 6)
    d = ImageDraw.Draw(img)
    h = len(lines) * line_h(f) * 0.98
    draw_lines(d, (x0, y0 + max(0, (y1 - y0 - h) / 2)), lines, f, TEXT)
    d.rectangle([x0, y0 + max(0, (y1 - y0 - h) / 2) - 18, x0 + int(size[0] * 0.09), y0 + max(0, (y1 - y0 - h) / 2) - 12], fill=BRAND)
    return img


def number_card(size, data) -> Image.Image:
    img = canvas(size)
    x0, y0, x1, y1 = chrome(img, data.get("category", ""))
    d = ImageDraw.Draw(img)
    num, unit = data["number"], data.get("unit", "")
    nf = font("extrabold", int(size[1] * 0.30))
    while text_w(nf, num) > (x1 - x0) * (0.62 if unit else 0.95) and nf.size > 40:
        nf = font("extrabold", nf.size - 6)
    top = y0 + int(size[1] * 0.02)
    d.text((x0, top), num, font=nf, fill=TEXT)
    if unit:
        uf = font("bold", int(nf.size * 0.42))
        d.text((x0 + text_w(nf, num) + int(size[0] * 0.02), top + nf.size * 0.52), unit, font=uf, fill=TEXT)
    ybar = top + line_h(nf) * 0.95
    d.rectangle([x0, ybar, x0 + int(size[0] * 0.12), ybar + 8], fill=BRAND)
    f, lines = fit(data["headline"], "bold", x1 - x0, y1 - ybar - 30, int(size[1] * 0.075), 20, 3)
    draw_lines(d, (x0, ybar + 26), lines, f, MUTED if False else TEXT)
    return img


def quote_card(size, data) -> Image.Image:
    img = canvas(size)
    x0, y0, x1, y1 = chrome(img, data.get("category", ""))
    d = ImageDraw.Draw(img)
    mark = font("extrabold", int(size[1] * 0.34))
    d.text((x0 - 4, y0 - int(size[1] * 0.06)), "“", font=mark, fill=BRAND)
    qx, qy = x0 + int(size[0] * 0.02), y0 + int(size[1] * 0.17)
    f, lines = fit(data["quote"], "bold", x1 - qx, (y1 - qy) * 0.62, int(size[1] * 0.085), 22, 7)
    y = draw_lines(d, (qx, qy), lines, f, TEXT)
    af = font("medium", int(size[1] * 0.04))
    d.text((qx, y + 10), "— " + data.get("attribution", "as quoted in reports"), font=af, fill=MUTED)
    hf, hl = fit(data["headline"], "regular", x1 - qx, y1 - y - 60, int(size[1] * 0.04), 16, 2)
    draw_lines(d, (qx, y1 - len(hl) * line_h(hf)), hl, hf, MUTED)
    return img


def score_card(size, data) -> Image.Image:
    img = canvas(size)
    x0, y0, x1, y1 = chrome(img, data.get("category", ""))
    d = ImageDraw.Draw(img)
    mid = (x0 + x1) / 2
    colw = (x1 - x0) * 0.40
    ty = y0 + int(size[1] * 0.08)
    for side, key in ((0, "team_a"), (1, "team_b")):
        flag = data.get("flag_a" if side == 0 else "flag_b")
        cx = x0 + colw / 2 if side == 0 else x1 - colw / 2
        if flag is not None:
            fh = int(size[1] * 0.12)
            fl = flag.convert("RGB").resize((int(flag.width * fh / flag.height), fh))
            img.paste(fl, (int(cx - fl.width / 2), ty))
            d.rectangle([cx - fl.width / 2, ty, cx + fl.width / 2, ty + fh], outline=BORDER_DARK, width=2)
        f, lines = fit(data[key], "extrabold", colw, size[1] * 0.2, int(size[1] * 0.11), 22, 2)
        yy = ty + (int(size[1] * 0.15) if flag is not None else 0)
        for l in lines:
            d.text((cx - text_w(f, l) / 2, yy), l, font=f, fill=TEXT)
            yy += line_h(f)
    vf = font("bold", int(size[1] * 0.06))
    d.text((mid - text_w(vf, "vs") / 2, ty + int(size[1] * 0.07)), "vs", font=vf, fill=BRAND)
    rf, rl = fit(data["result"], "extrabold", x1 - x0, size[1] * 0.2, int(size[1] * 0.10), 22, 2)
    ry = y0 + int(size[1] * 0.48)
    d.rectangle([x0, ry - 14, x1, ry - 8], fill=BORDER_DARK)
    for l in rl:
        d.text((mid - text_w(rf, l) / 2, ry), l, font=rf, fill=TEXT)
        ry += line_h(rf)
    hf, hl = fit(data["headline"], "regular", x1 - x0, y1 - ry - 10, int(size[1] * 0.045), 16, 2)
    draw_lines(d, (x0, y1 - len(hl) * line_h(hf)), hl, hf, MUTED)
    return img


def poster_card(size, data) -> Image.Image:
    """The poster is scaled to fit (never cropped, tinted or written over) and framed; text lives beside it."""
    img = canvas(size)
    x0, y0, x1, y1 = chrome(img, data.get("category", ""))
    d = ImageDraw.Draw(img)
    poster: Image.Image = data["poster"].convert("RGB")
    wide = size[0] >= size[1] * 1.2
    box_w, box_h = (int((x1 - x0) * 0.34), y1 - y0) if wide else (x1 - x0, int((y1 - y0) * 0.55))
    sc = min(box_w / poster.width, box_h / poster.height)
    pw, ph = max(1, int(poster.width * sc)), max(1, int(poster.height * sc))
    pimg = poster.resize((pw, ph), Image.LANCZOS)
    px, py = x0, y0 + (box_h - ph) // 2 if wide else y0
    pad = 10
    d.rectangle([px - pad + 6, py - pad + 8, px + pw + pad + 6, py + ph + pad + 8], fill=BORDER_DARK)       # soft offset shadow
    d.rectangle([px - pad, py - pad, px + pw + pad, py + ph + pad], fill=WHITE, outline=BORDER_DARK, width=2)
    img.paste(pimg, (px, py))
    tx = px + pw + pad + int(size[0] * 0.04) if wide else x0
    ty = y0 + 6 if wide else py + ph + pad + 24
    f, lines = fit(data["headline"], "extrabold", x1 - tx, (y1 - ty) * (0.72 if wide else 0.5), int(size[1] * 0.10), 22, 6)
    y = draw_lines(d, (tx, ty), lines, f, TEXT)
    d.rectangle([tx, y + 6, tx + int(size[0] * 0.09), y + 12], fill=BRAND)
    cf = font("medium", max(14, int(size[1] * 0.032)))
    for l in wrap(data.get("credit", ""), cf, x1 - tx)[:2]:
        d.text((tx, y1 - line_h(cf) * (2 if len(wrap(data.get("credit", ""), cf, x1 - tx)) > 1 else 1)
                + (0 if l == wrap(data.get("credit", ""), cf, x1 - tx)[0] else line_h(cf))), l, font=cf, fill=MUTED)
    return img


def photo_card(size, data) -> Image.Image:
    photo: Image.Image = data["photo"].convert("RGB")
    w, h = size
    sc = max(w / photo.width, h / photo.height)
    bg = photo.resize((int(photo.width * sc) + 1, int(photo.height * sc) + 1), Image.LANCZOS)
    img = bg.crop(((bg.width - w) // 2, (bg.height - h) // 2, (bg.width - w) // 2 + w, (bg.height - h) // 2 + h))
    ov = Image.new("RGBA", size, (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)
    for y in range(h):
        t = y / (h - 1)
        a = int(255 * min(0.86, 0.18 + 0.78 * t ** 1.4))
        od.line([(0, y), (w, y)], fill=OVERLAY + (a,))
    img = Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")
    x0, y0, x1, y1 = chrome(img, data.get("category", ""), dark=True)
    d = ImageDraw.Draw(img)
    f, lines = fit(data["headline"], "extrabold", x1 - x0, (y1 - y0) * 0.55, int(h * 0.10), 22, 4)
    ty = y1 - len(lines) * line_h(f) * 0.98
    draw_lines(d, (x0, ty), lines, f, WHITE)
    d.rectangle([x0, ty - 16, x0 + int(w * 0.09), ty - 10], fill=BRAND)
    if data.get("label"):
        lf = font("medium", max(14, int(h * 0.03)))
        d.text((x1 - text_w(lf, data["label"]), y0 - int(h * 0.01)), data["label"], font=lf, fill=WHITE)
    return img


LAYOUTS = {"default": default_card, "number": number_card, "quote": quote_card, "score": score_card, "poster": poster_card, "photo": photo_card}


def render(layout: str, data: Dict[str, Any], size: Tuple[int, int] = WIDE) -> Image.Image:
    return LAYOUTS.get(layout, default_card)(size, data)


def render_variants(layout: str, data: Dict[str, Any]) -> Dict[str, Image.Image]:
    """1200x630 (the post image) and 1080x1080 (social square)."""
    return {"wide": render(layout, data, WIDE), "square": render(layout, data, SQUARE)}


# ---- choosing a layout from VERIFIED facts ------------------------------------------------------------------------------------------------------------

_UNIT_NUM = re.compile(r"(?P<n>\d[\d,]*(?:\.\d+)?)\s*(?P<u>crore|lakh|million|billion|thousand|%|percent)?", re.I)
_RESULT = re.compile(r"(?P<a>[A-Z][\w.'’ -]{1,28}?)\s+(?:beat|beats|defeat|defeated|defeats|thrash(?:ed)?|edge(?:d)?)\s+(?P<b>[A-Z][\w.'’ -]{1,28}?)\s+"
                     r"by\s+(?P<m>\d+\s+(?:runs?|wickets?|goals?|points?|sets?|games?|kills?))", re.I)
_VS = re.compile(r"(?P<a>[A-Z][\w.'’ -]{1,24}?)\s+(?:vs\.?|v|versus)\s+(?P<b>[A-Z][\w.'’ -]{1,24}?)(?:\s|$)")


def pick_layout(cfg: Dict[str, Any], topic: Dict[str, Any], draft: Dict[str, Any], corpus, hard: bool) -> Tuple[str, Dict[str, Any]]:
    """('number'|'quote'|'score'|'default', data) using only text that passed the facts checks. Hard news -> default headline."""
    from . import core_facts as cf
    title = str(draft.get("title") or topic.get("topic") or "")
    cat = topic.get("category", "")
    base = {"headline": title, "category": cat}
    if hard:
        return "default", base
    text = cf.plain_text(str(draft.get("html") or ""))
    if cat == "sports":
        m = _RESULT.search(title) or _RESULT.search(text[:400])
        if m and cf.normalize(m.group("a")) in corpus.norm and cf.normalize(m.group("b")) in corpus.norm \
                and {n["value"] for n in cf.extract_numbers(m.group("m"))} <= corpus.numbers | {"1", "2", "3", "4", "5", "6", "7", "8", "9"}:
            return "score", dict(base, team_a=m.group("a").strip(), team_b=m.group("b").strip(), result=f"won by {m.group('m')}")
    for m in _UNIT_NUM.finditer(title):    # BIG NUMBER: a number with a unit in the headline that the sources contain
        if m.group("u") or (len(m.group("n").replace(",", "")) >= 4):
            vals = {n["value"] for n in cf.extract_numbers(m.group(0))}
            if vals and vals <= corpus.numbers:
                return "number", dict(base, number=m.group("n"), unit=(m.group("u") or "").lower())
    for q in cf.extract_quotes(str(draft.get("html") or "")):    # QUOTE: verbatim in a source, short enough to read
        if 20 <= len(q) <= 200 and cf._quote_ok(q, corpus):
            speaker = None
            after = text[text.find(q) + len(q): text.find(q) + len(q) + 80] if q in text else ""
            m = re.search(r"([A-Z][\w'’-]+(?:\s+[A-Z][\w'’-]+)+)\s+(?:said|says|told)", after) or re.search(r"(?:said|says|told)\s+([A-Z][\w'’-]+(?:\s+[A-Z][\w'’-]+)+)", after)
            if m and cf.match_name(m.group(1), corpus)[0] == "exact":
                speaker = m.group(1)
            return "quote", dict(base, quote=q, attribution=speaker or "as quoted in reports")
    return "default", base
