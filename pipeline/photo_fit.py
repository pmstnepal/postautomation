"""Suitability of a Commons / Openverse photo for a news story (owner 2026-12-08, after a "HASHISH GANJA SHOP" street scene was picked for a
government summit). Model-free: unsafe / off-topic / dated content is rejected from the title, description, categories and tags; the MAIN tile
must match a story-specific term beyond the bare place name, otherwise only a neutral skyline/landscape (or no photo) is used."""
import re
from typing import Any, Dict, List, Optional, Tuple

from . import core_facts, relevance

UNSAFE = {
    "drugs": r"hashish|ganja|cannabis|marijuana|weed\b|opium|narcotic|\bdrugs?\b|heroin|charas|bhang",
    "alcohol": r"\balcohol|\bbars?\b|\bpub\b|liquor|\bwine\b|\bbeer\b|brewery|whisk(?:e)?y|\braksi\b|nightclub|casino|gambl",
    "weapons": r"\bweapons?\b|firearm|\bguns?\b|rifle|pistol|\bsword|\bknife|grenade|\bbomb\b",
    "nudity": r"\bnud(?:e|ity)\b|naked|topless|erotic|\bsex(?:ual)?\b|bikini|lingerie",
    "violence": r"violence|\briot|protest|clash|accident|crash|disaster|earthquake damage|\bflood|funeral|cremation|corpse|\bdead\b|"
                r"wreck|ruins|rubble|injur|victim|massacre|\bwar\b|military|police baton|tear ?gas",
}
VINTAGE_RE = re.compile(r"vintage|historic(?:al)? photo|old photo|\bbefore 20|black[- ]and[- ]white|\bb&w\b|monochrome|sepia|archive photo|"
                        r"\b(?:early|mid|late)[ -]?(?:19\d0s)|\b1[89][0-9]{2}s?\b", re.I)
_COUNTER = re.compile(r"\b(?:img|dsc[nf]?|dcim|pxl|p|photo|image|file)[ _-]?\d{3,}\b", re.I)
SHOP_RE = re.compile(r"\bshops?\b|\bstores?\b|signboard|\bsigns?\b|billboard|storefront|market stall|\bstalls?\b|\bbazaar\b", re.I)
NEUTRAL_RE = re.compile(r"skyline|panorama|panoramic|cityscape|landscape|aerial|\bvalley\b|\bhimalaya|\bmountains?\b|city view|overview", re.I)
BUSINESS_TOPIC = re.compile(r"shop|store|market|business|retail|bazaar|economy|trade|commerce|bank|price|import|export", re.I)
HISTORY_TOPIC = re.compile(r"histor|heritage|vintage|archive|anniversary|century|decade|retrospective|\b19\d\d\b", re.I)
PEOPLE_RE = re.compile(r"portrait|interview|meeting|meets|speaking|speech|talks?|discussion|visits?|handshake|selfie|press conference|"
                       r"minister|president|pm|mp|with.*(?:mr|dr|shri)", re.I)
_RX = {k: re.compile(v, re.I) for k, v in UNSAFE.items()}


WEAK_TERMS = {"opens", "open", "opened", "week", "weeks", "today", "this", "announces", "announced", "held", "begins", "begin", "launch", "launches",
              "year", "annual", "new", "says", "after", "report", "reports", "news", "latest", "update"}


def _topic_text(topic: Dict[str, Any]) -> str:
    return f"{topic.get('topic', '')} {topic.get('search_query', '')} {topic.get('focus_keyword', '')}"


def story_terms(topic: Dict[str, Any]) -> List[str]:
    """Distinctive topic words that are not just the place or the year (summit, conference, infrastructure ...)."""
    places = {w for _c, d in core_facts.find_places(_topic_text(topic)) for w in core_facts.normalize(d).split()}
    places |= {"nepal", "nepali", "kathmandu", "news"}
    return [w for w in relevance.distinctive_terms(topic) if w not in places and not w.isdigit() and w not in WEAK_TERMS]


def _year(meta_date: str) -> Optional[int]:
    m = re.match(r"\s*(\d{4})", str(meta_date or ""))
    return int(m.group(1)) if m else None


def assess(topic: Dict[str, Any], text: str, taken: str = "", cats: str = "") -> Dict[str, Any]:
    """-> {'ok': bool, 'why': str, 'story': n story-term hits, 'neutral': bool}. `text` = title + description + categories + tags + file name;
    `taken` = EXIF/metadata date ('2012:03:01'). A rejection class is waived when the story itself is about it."""
    tt = _topic_text(topic)
    own = _COUNTER.sub(" ", text.replace("_", " ")).lower()   # title / description / file name: the only text that can prove the subject
    low = f"{own} {cats.lower()}"
    for cls, rx in _RX.items():
        if rx.search(low) and not rx.search(tt):
            return {"ok": False, "why": f"{cls} content ({rx.search(low).group(0)!r})", "story": 0, "neutral": False}
    if not HISTORY_TOPIC.search(tt):
        y = _year(taken)
        if (y and y < 2000) or VINTAGE_RE.search(low):
            return {"ok": False, "why": "historical / vintage / black-and-white photo for a current story", "story": 0, "neutral": False}
    if PEOPLE_RE.search(low) and not PEOPLE_RE.search(tt):
        return {"ok": False, "why": "photo of identifiable people unrelated to the story", "story": 0, "neutral": False}
    if SHOP_RE.search(low) and not BUSINESS_TOPIC.search(tt) and not SHOP_RE.search(tt):
        return {"ok": False, "why": "shop / signage close-up for a non-business story", "story": 0, "neutral": False}
    norm = core_facts.normalize(own)
    words = set(norm.split())
    story = sum(1 for w in story_terms(topic) if w in words or any(x.startswith(w) for x in words))
    return {"ok": True, "why": "", "need": min(2, len(story_terms(topic))), "story": story, "neutral": bool(NEUTRAL_RE.search(low))}
