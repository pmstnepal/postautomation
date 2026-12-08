"""CODE-DRAWN THEME GRAPHICS (owner decision 2026-12-08): when no poster / handout / suitable photo exists the post image is composed in code from
open-licence vector icons (Lucide, ISC - pre-rasterised to assets/icons/*.png by tools/build_icons.py, licence in assets/icons/LICENSE-lucide.txt)
plus a few shapes drawn here (cricket bat + ball, football, US-Nepal flags), a category-coloured gradient, a subtle dhaka-style geometric
pattern, the key subject name (from VERIFIED facts only) and the headline band. No AI, no logo or site text, no credit needed (own design)."""
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageChops, ImageDraw

from . import cards, core_facts, relevance

ICON_DIR = cards.ROOT / "assets" / "icons"
GRADIENTS = {"entertainment": ((92, 52, 128), (38, 26, 72)), "sports": ((18, 112, 96), (10, 48, 64)),
             "nepal-news": ((52, 62, 104), (26, 30, 56)), "housing-rental": ((34, 96, 148), (20, 40, 84))}
DEFAULT_GRADIENT = ((52, 62, 104), (26, 30, 56))

# theme -> (keyword regex over the topic text, icon names in priority order). "cricket", "football", "flags" are drawn in code.
THEMES: Dict[str, Tuple[re.Pattern, List[str]]] = {
    "film": (re.compile(r"\bfilms?\b|movies?|cinema|box[- ]office|trailer|actor|actress|director|screening|film festival|ticket|कलाकार|चलचित्र|फिल्म", re.I),
             ["clapperboard", "film", "ticket", "popcorn"]),
    "music": (re.compile(r"\bsongs?\b|music|album|singer|concert|\bband\b|lyrics|rapper|\bdj\b|melody|गीत|संगीत", re.I),
              ["mic-vocal", "disc-3", "guitar", "headphones"]),
    "cricket": (re.compile(r"cricket|\bt20\b|\bodi\b|wicket|innings|batter|bowler|\bipl\b", re.I), ["cricket", "trophy", "medal", "timer"]),
    "football": (re.compile(r"football|soccer|\bgoal\b|striker|\banfa\b|\bfifa\b|futsal", re.I), ["football", "trophy", "medal", "goal"]),
    "sports": (re.compile(r"volleyball|tournament|league|champion|\bcup\b|match|medal|athlet|marathon|kabaddi|badminton|tennis|wrestl|taekwondo|games", re.I),
               ["trophy", "medal", "timer", "flag"]),
    "festival": (re.compile(r"festival|culture|cultural|tihar|dashain|holi\b|jatra|\bmela\b|ritual|tradition|heritage|puja|teej|lhosar|तिहार|दशैं", re.I),
                 ["lamp", "drum", "flower-2", "party-popper"]),
    "community": (re.compile(r"diaspora|community|nepali[- ]american|\bnrn\b|association|\bus[- ]nepal\b|immigra|students? (?:in|from)|\bvisa\b|embassy|consulate", re.I),
                  ["users", "flags", "handshake", "globe"]),
    "business": (re.compile(r"econom|business|market|\bbank|invest|trade|tourism|revenue|\bgdp\b|price|inflation|budget|stock|export|import|remittance", re.I),
                 ["chart-line", "coins", "banknote", "trending-up"]),
    "places": (re.compile(r"summit|conference|kathmandu|pokhara|valley|travel|tourist|trek|himalaya|mountain|road|bridge|airport|infrastructure|city|metropolitan|municipal", re.I),
               ["mountain-snow", "landmark", "map-pin", "house"]),
}
NEUTRAL = ["mountain-snow", "landmark", "map-pin", "house"]           # hard news: neutral place icons only (no weapons, blood, disaster imagery)
BY_CATEGORY = {"entertainment": "film", "sports": "sports", "housing-rental": "community", "nepal-news": "places"}


def _topic_text(topic: Dict[str, Any]) -> str:
    return f"{topic.get('topic', '')} {topic.get('search_query', '')} {topic.get('focus_keyword', '')}"


def pick(topic: Dict[str, Any], hard: bool = False) -> Tuple[str, List[str]]:
    """-> (theme key, 2-4 icon names) from the story terms + category. Hard news -> neutral place icons only."""
    if hard:
        return "places", NEUTRAL[:3]
    text = _topic_text(topic)
    hits = [k for k, (rx, _i) in THEMES.items() if rx.search(text)]
    cat = BY_CATEGORY.get(topic.get("category") or "", "places")
    if topic.get("category") == "entertainment" and "music" in hits:
        hits.remove("music")
        hits.insert(0, "music")
    primary = hits[0] if hits else cat
    icons = list(THEMES[primary][1][:3])
    allowed2 = {"film", "music", "festival", "community"} if topic.get("category") == "entertainment" else set(THEMES)
    for k in [h for h in hits[1:] if h in allowed2][:1] + ([cat] if cat != primary and not hits[1:] else []):
        icons.append(THEMES[k][1][0])
    return primary, list(dict.fromkeys(icons))[:4]


def subject_name(topic: Dict[str, Any], corpus: Any = None) -> str:
    """The key subject (film / artist / team / event / place) - ONLY a name the verified sources contain; '' when none can be proven."""
    skip = {"american", "americans", "nepali", "nepalese", "us", "usa", "nepal news", "news"}
    cands = []
    for e in relevance.entities(topic):
        toks = [t for t in e.split() if t not in core_facts.ROLE_WORDS and t not in ("singer", "actor", "actress", "film", "movie", "song")]
        name = " ".join(toks)
        if name and name not in skip and (corpus is None or core_facts.normalize(name) in corpus.norm):
            cands.append(name.title())
    cands.sort(key=lambda n: (-min(len(n.split()), 3), 0))   # multi-word proper names (people, films, events) before single words; stable otherwise
    if cands:
        return cands[0][:34]
    for _c, d in core_facts.find_places(_topic_text(topic)):
        if corpus is None or core_facts.normalize(d) in corpus.norm:
            return d
    return ""


# ---- code-drawn icons (white on transparent, like the Lucide PNGs) ----------------------------------------------------------------------------------

def _blank(n: int = 512) -> Tuple[Image.Image, ImageDraw.ImageDraw]:
    im = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    return im, ImageDraw.Draw(im)


def draw_cricket() -> Image.Image:
    im, d = _blank()
    bat = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    b = ImageDraw.Draw(bat)
    b.rounded_rectangle([226, 30, 286, 150], radius=14, fill=(255, 255, 255, 255))            # handle
    b.rounded_rectangle([196, 150, 316, 440], radius=26, outline=(255, 255, 255, 255), width=18)   # blade
    b.line([256, 190, 256, 400], fill=(255, 255, 255, 255), width=10)
    im.alpha_composite(bat.rotate(38, resample=Image.BICUBIC, center=(256, 256)))
    d.ellipse([318, 318, 458, 458], outline=(255, 255, 255, 255), width=18)                    # ball + seam
    d.arc([300, 340, 420, 480], 200, 330, fill=(255, 255, 255, 255), width=10)
    return im


def draw_football() -> Image.Image:
    import math
    im, d = _blank()
    d.ellipse([40, 40, 472, 472], outline=(255, 255, 255, 255), width=20)
    pts = [(256 + 90 * math.cos(math.radians(a)), 256 + 90 * math.sin(math.radians(a))) for a in range(-90, 270, 72)]
    d.polygon(pts, fill=(255, 255, 255, 255))
    for (x, y) in pts:
        dx, dy = x - 256, y - 256
        d.line([x, y, 256 + dx * 2.2, 256 + dy * 2.2], fill=(255, 255, 255, 255), width=14)
    return im


def draw_flags() -> Image.Image:
    """US and Nepal flags side by side, simplified, in solid white-on-transparent silhouettes with cut-out detail (tintable like the icons)."""
    im, d = _blank()
    W = (255, 255, 255, 255)
    for i in range(7):                                                                          # US: stripes + canton
        d.rectangle([30, 120 + i * 34, 250, 120 + i * 34 + 18], fill=W)
    d.rectangle([30, 120, 120, 120 + 34 * 3 + 18], outline=W, width=8)
    for r in range(3):
        for c in range(4):
            d.ellipse([42 + c * 20, 134 + r * 28, 50 + c * 20, 142 + r * 28], fill=W)
    d.line([262, 120, 262, 400], fill=W, width=14)                                              # Nepal: two stacked pennants on a pole
    d.polygon([(262, 120), (470, 262), (352, 262), (470, 400), (262, 400)], outline=W, width=14)
    d.ellipse([302, 296, 330, 324], fill=W)
    d.ellipse([302, 190, 332, 220], outline=W, width=6)
    return im


DRAWN = {"cricket": draw_cricket, "football": draw_football, "flags": draw_flags}
_CACHE: Dict[str, Optional[Image.Image]] = {}


def icon(name: str) -> Optional[Image.Image]:
    if name in _CACHE:
        return _CACHE[name]
    im: Optional[Image.Image] = None
    if name in DRAWN:
        im = DRAWN[name]()
    else:
        p = ICON_DIR / f"{name}.png"
        if p.exists():
            im = Image.open(p).convert("RGBA")
    _CACHE[name] = im
    return im


def tint(ic: Image.Image, size: int, color: Tuple[int, int, int], opacity: float = 1.0) -> Image.Image:
    ic = ic.resize((size, size), Image.LANCZOS)
    alpha = ic.getchannel("A").point(lambda v: int(v * opacity))
    out = Image.new("RGBA", ic.size, color + (0,))
    out.putalpha(alpha)
    return out


# ---- the layout --------------------------------------------------------------------------------------------------------------------------------

def _gradient(size: Tuple[int, int], cat: str) -> Image.Image:
    c1, c2 = GRADIENTS.get(cat, DEFAULT_GRADIENT)
    w, h = size
    img = Image.new("RGB", size, c1)
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(h - 1, 1)
        d.line([(0, y), (w, y)], fill=tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3)))
    return img


def dhaka(img: Image.Image) -> None:
    """Subtle geometric pattern in the spirit of dhaka cloth: a diamond lattice plus zigzag stripes (drawn lines, low alpha)."""
    w, h = img.size
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    s = max(46, w // 20)
    for x in range(-h, w + h, s):
        d.line([(x, 0), (x + h, h)], fill=(255, 255, 255, 14), width=2)
        d.line([(x, h), (x + h, 0)], fill=(255, 255, 255, 14), width=2)
    for k, y0 in enumerate((int(h * 0.05), int(h * 0.62))):                                    # zigzag stripes
        pts = [(x, y0 + (s // 3 if (x // (s // 2)) % 2 else 0)) for x in range(0, w + s, s // 2)]
        d.line(pts, fill=(255, 255, 255, 26), width=3)
        pts2 = [(x, y0 + s // 2 + (s // 3 if (x // (s // 2)) % 2 else 0)) for x in range(0, w + s, s // 2)]
        d.line(pts2, fill=(255, 255, 255, 18), width=2)
    img.paste(Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB"))


def _cluster(img: Image.Image, names: List[str], cx: int, cy: int, R: int) -> None:
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    d.ellipse([cx - R, cy - R, cx + R, cy + R], fill=(255, 255, 255, 26))
    d.ellipse([cx - int(R * 0.78), cy - int(R * 0.78), cx + int(R * 0.78), cy + int(R * 0.78)], outline=(255, 255, 255, 40), width=3)
    img.paste(Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB"))
    imgs = [icon(n) for n in names]
    imgs = [i for i in imgs if i is not None]
    if not imgs:
        return
    big = int(R * 1.15)
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    layer.alpha_composite(tint(imgs[0], big, (255, 255, 255), 0.96), (cx - big // 2, cy - big // 2))
    import math
    angles = {1: [], 2: [-40], 3: [-45, 150], 4: [-50, 25, 155]}[min(len(imgs), 4)]
    for ic, a in zip(imgs[1:], angles):
        sm = int(R * 0.5)
        px, py = cx + int(R * 0.86 * math.cos(math.radians(a))), cy + int(R * 0.86 * math.sin(math.radians(a)))
        disc = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(disc).ellipse([px - sm // 2 - 14, py - sm // 2 - 14, px + sm // 2 + 14, py + sm // 2 + 14], fill=cards.BRAND + (235,))
        layer = Image.alpha_composite(layer, disc)
        layer.alpha_composite(tint(ic, sm, (255, 255, 255), 1.0), (px - sm // 2, py - sm // 2))
    img.paste(Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB"))


def theme_card(size: Tuple[int, int], data: Dict[str, Any]) -> Image.Image:
    """Gradient + dhaka motif + composed icons + the subject name + headline band (no logo, no site text)."""
    w, h = size
    img = _gradient(size, data.get("category", ""))
    dhaka(img)
    wide = w >= h * 1.2
    top_h = int(h * (0.70 if wide else 0.74))
    m = int(w * 0.055)
    names = [n for n in (data.get("icons") or []) if icon(n) is not None][:4] or ["map-pin"]
    if wide:
        R = int(top_h * 0.40)
        _cluster(img, names, w - m - R - 10, int(top_h * 0.52), R)
        tx0, tx1, ty0, ty1 = m, w - m - 2 * R - 50, int(top_h * 0.30), top_h - m
    else:
        R = int(top_h * 0.27)
        _cluster(img, names, w // 2, int(top_h * 0.34), R)
        tx0, tx1, ty0, ty1 = m, w - m, int(top_h * 0.34) + R + 40, top_h - 20
    d = ImageDraw.Draw(img)
    cards.badge(img, data.get("category", ""), (m, m))
    name = str(data.get("subject") or "").strip()
    if name:
        f, lines = cards.fit(name, "extrabold", tx1 - tx0, ty1 - ty0, int(h * 0.15), 28, 3)
        y = cards.draw_lines(d, (tx0, ty0), lines, f, cards.WHITE)
        d.rectangle([tx0, y + 8, tx0 + int(w * 0.09), y + 15], fill=cards.BRAND)
    cards._headline_band(img, dict(data, caption=""), top_h)
    return img
