"""Source relevance gate (deterministic): a fetched source counts toward the source policy only when it actually covers the topic.

Found 2026-12-07: "Ka Kaa Ki Kii director apologises" was gathered with ONE source, a politics 'Evening Briefing' that never mentions
the film; the single-source policy accepted it and the writer produced a meta article about missing coverage. Rules:
  * ENTITIES = capitalised names/titles of the topic ("Ka Kaa Ki Kii", "Kabaddi 5", "Uganda"); generic words (nepal, film, cricket ...)
    never identify a story. The entity (the whole phrase, or >= 70% of its distinctive words) must appear in the source title/text.
  * At least `source_relevance_min_ratio` of the topic's distinctive words must appear (or the entity must appear twice).
  * Digest pages (briefing, roundup, live updates, top stories) count only if the full entity phrase appears in them.
  * Topics without any entity (fully generic headlines) need the ratio only.
"""
import re
from typing import Any, Dict, List, Optional, Tuple

from .core_facts import normalize

GENERIC = {"nepal", "nepali", "nepalese", "news", "film", "films", "movie", "movies", "cricket", "match", "matches", "football", "team",
           "teams", "game", "games", "after", "over", "amid", "amidst", "with", "from", "that", "this", "their", "into", "about", "box",
           "office", "director", "apologises", "apologizes", "apology", "failure", "tops", "top", "earnings", "earns", "report", "reports",
           "update", "updates", "latest", "highlights", "play", "player", "players", "world", "cup", "qualifier", "qualifiers", "series",
           "show", "shows", "pulled", "release", "released", "week", "weekly", "season", "crore", "million", "billion", "over", "than",
           "vs", "versus", "his", "her", "its", "are", "was", "were", "has", "have", "for", "the", "and", "who", "how", "why", "what"}
DIGEST_RE = re.compile(r"evening briefing|morning briefing|daily briefing|\bbriefing\b|news (?:round[- ]?up|digest|bulletin)|round[- ]?up|"
                       r"live (?:updates?|blog)|top stories|headlines? (?:of|for)|what we know|today'?s (?:news|headlines)|newsletter|"
                       r"news in brief|morning edition|evening edition", re.I)
_CAP = re.compile(r"\b[A-Z][\w'’-]*(?:\s+[A-Z0-9][\w'’-]*)*")


def _norm_words(text: str) -> List[str]:
    return [w for w in normalize(text).split() if w]


def entities(topic: Dict[str, Any]) -> List[str]:
    """Capitalised spans of the topic title / search query / focus keyword that are not just generic words."""
    out: List[str] = []
    for field in ("topic", "search_query", "focus_keyword"):
        text = str(topic.get(field) or "")
        for m in _CAP.finditer(text):
            words = [w for w in _norm_words(m.group(0)) if w not in GENERIC]
            if not words or (len(words) == 1 and len(words[0]) < 3 and not words[0].isdigit()):
                continue
            if m.start() == 0 and len(words) == 1 and words[0] in GENERIC:
                continue
            phrase = " ".join(words)
            if phrase and phrase not in out:
                out.append(phrase)
    # drop a span that is only a sub-span of a longer one
    return [e for e in out if not any(e != o and f" {e} " in f" {o} " for o in out)]


def distinctive_terms(topic: Dict[str, Any]) -> List[str]:
    seen: List[str] = []
    for field in ("topic", "search_query", "focus_keyword"):
        for w in _norm_words(str(topic.get(field) or "")):
            if (len(w) >= 4 or w.isdigit()) and w not in GENERIC and w not in seen:
                seen.append(w)
    return seen


def _present(entity: str, hay_words: set, hay: str) -> Tuple[bool, int]:
    if f" {entity} " in hay:
        return True, hay.count(f" {entity} ")
    parts = entity.split()
    got = sum(1 for p in parts if p in hay_words)
    return (got / len(parts) >= 0.7 and len(parts) > 1), 1 if got else 0


def source_covers_topic(topic: Dict[str, Any], source: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    """-> (covers, why). Deterministic; brief topics (the owner's own links) are never filtered here."""
    cfg = cfg or {}
    if not cfg.get("source_relevance_enabled", True) or topic.get("brief"):
        return True, ""
    title = str(source.get("title") or "")
    text = str(source.get("text") or "")
    hay = f" {normalize(title)} {normalize(text)} "
    hay_words = set(hay.split())
    ents = entities(topic)
    terms = distinctive_terms(topic)
    digest = bool(DIGEST_RE.search(title))
    ent_hits = [(e, *_present(e, hay_words, hay)) for e in ents]
    found = [e for e, ok, _n in ent_hits if ok]
    if ents and not found:
        return False, f"none of {ents[:3]} appears in the source"
    if digest and ents and not any(f" {e} " in hay for e in ents):
        return False, f"digest page ({title[:50]!r}) does not name {ents[:2]}"
    ratio_min = float(cfg.get("source_relevance_min_ratio", 0.5))
    if terms:
        have = [t for t in terms if t in hay_words]
        ratio = len(have) / len(terms)
        repeated = any(n >= 2 for _e, ok, n in ent_hits if ok)
        if ratio < ratio_min and not repeated:
            return False, f"only {len(have)}/{len(terms)} of the topic's terms appear in the source"
    return True, ""
