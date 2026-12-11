"""Per-category source policy (owner decision 2026-12-07; replaces the single global min_sources=2).

  entertainment  min 1; any trusted source (tier <= 2) OR an entertainment-only tier-3 source (never counts elsewhere).
  sports         min 1; a trusted source (tier <= 2) OR an official body/scorecard domain (sports only).
  nepal-news SOFT (community, culture, diaspora, events, official): min 1 when that source is tier 1 or an official/primary
                 domain, else 2.
  nepal-news HARD (politics, crime, disasters/accidents, health, deaths, or a never-auto term): min 1 since Flow v3 (owner
                 2026-12-11), BUT a hard post is never auto-published: the reviewer always routes it to awaiting_owner.
Flow v3: EVERY category needs at least ONE allowlisted source; a second source (Google News corroboration) is optional.
Wire copies still count once (syndication groups). Evidence tier for news/sports stays <= max_trust_tier (2). One
implementation used by gather, the publish gate, the verifier and the reviewer; every other category keeps min_sources.
"""
import posixpath
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse

from .common import allow_key, allow_lookup, has_never_term, host_of

HARD_CLASSES_DEFAULT = ("politics", "crime", "disaster", "accident", "health", "deaths")
SOFT_CLASSES_DEFAULT = ("community", "culture", "diaspora", "events", "official")


def enabled(cfg: Dict[str, Any]) -> bool:
    return bool(cfg.get("source_policy"))


def _sp(cfg: Dict[str, Any]) -> Dict[str, Any]:
    return cfg.get("source_policy") or {}


def _host_match(host: str, domain: str) -> bool:
    """EXACT host (www. ignored): the category-only lists never trust other subdomains (news.ratopati.com)."""
    return host == host_of(domain)


def norm_path(path: str) -> str:
    """URL-decode (twice, against %252e tricks), lowercase, collapse slashes, resolve ./.. -> '/a/b'."""
    p = unquote(unquote(path or "/")).lower().replace("\\", "/")
    p = posixpath.normpath("/" + p.lstrip("/")) if p else "/"
    return "/" + p.strip("/") if p.strip("/") else "/"


def path_prefix_ok(path: str, prefixes: List[str]) -> bool:
    """Whole-segment prefix on the normalised path: /kala matches /kala and /kala/x, never /kalakar-politics/x or
    /entertainment/../politics."""
    p = norm_path(path)
    return any(p == q or p.startswith(q + "/") for q in (norm_path(x) for x in prefixes))


def _extras(cfg: Dict[str, Any], category: Optional[str]) -> Tuple[List[Dict[str, Any]], int]:
    """(entries, tier) of the category-only source lists (entertainment tier 3, sports official bodies)."""
    sp = _sp(cfg)
    if category == "entertainment":
        return [e if isinstance(e, dict) else {"domain": e} for e in (sp.get("entertainment_sources") or [])], \
            int(sp.get("entertainment_tier", 3))
    if category == "sports":
        return [{"domain": d} for d in (sp.get("sports_official_sources") or [])], int(cfg.get("max_trust_tier", 2))
    return [], 0


def evidence_tier(url: str, cfg: Dict[str, Any], category: Optional[str], allow: Dict[str, int]) -> Optional[int]:
    """Tier of `url` as evidence for a topic of `category`, or None. Base allowlist (<= max_trust_tier) first; then the
    category-only lists (entertainment tier 3 by host + optional path prefix; sports official bodies)."""
    m = allow_lookup(url, allow)
    if m is not None and m[1] <= int(cfg["max_trust_tier"]):
        return m[1]
    if not enabled(cfg):
        return None
    host, path = host_of(url), (urlparse(url).path if "//" in url else "") or "/"
    entries, tier = _extras(cfg, category)
    for e in entries:
        if not _host_match(host, str(e.get("domain", ""))):
            continue
        paths = e.get("paths") or []
        if not paths or path_prefix_ok(path, [str(p) for p in paths]):
            return tier
    return None


def extra_allow(cfg: Dict[str, Any], category: Optional[str]) -> Dict[str, int]:
    """Host-level extras to merge into the allowlist for a topic's category (path rules are checked by evidence_tier)."""
    if not enabled(cfg):
        return {}
    entries, tier = _extras(cfg, category)
    return {allow_key(str(e.get("domain", ""))): tier for e in entries if e.get("domain")}


def max_tier_for(cfg: Dict[str, Any], category: Optional[str]) -> int:
    base = int(cfg["max_trust_tier"])
    return max(base, int(_sp(cfg).get("entertainment_tier", 3))) if (enabled(cfg) and category == "entertainment") else base


def is_official(url: str, cfg: Dict[str, Any]) -> bool:
    off = {allow_key(d): 1 for d in (_sp(cfg).get("official_primary_sources") or [])}
    return allow_lookup(url, off) is not None


def is_hard(cfg: Dict[str, Any], topic: Dict[str, Any]) -> bool:
    """HARD news for EVERY category: a hard topic_class (politics, crime, disaster, accident, health, deaths), or any
    never-auto term in the topic text (same matcher as the reviewer), or - for nepal-news - an unknown/non-soft class.
    Hard = 2 independent trusted sources and the owner approves (the reviewer never auto-publishes it)."""
    sp = _sp(cfg)
    cls = str(topic.get("topic_class") or "").strip().lower()
    if cls in {c.lower() for c in (sp.get("hard_classes") or HARD_CLASSES_DEFAULT)}:
        return True
    text = " ".join(str(topic.get(k, "")) for k in ("topic", "search_query", "focus_keyword"))
    if any(has_never_term(text, str(t)) for t in ((cfg.get("review") or {}).get("never_auto_terms") or [])):
        return True
    if topic.get("category") == "nepal-news":
        return cls not in {c.lower() for c in (sp.get("soft_classes") or SOFT_CLASSES_DEFAULT)}
    return False


def classify_news(cfg: Dict[str, Any], topic: Dict[str, Any]) -> str:
    return "hard" if is_hard(cfg, topic) else "soft"


def required(cfg: Dict[str, Any], topic: Dict[str, Any], sources: List[Dict[str, Any]],
             hard: Optional[bool] = None) -> Tuple[int, str]:
    """-> (independent sources needed, label). `sources` carry `tier`/`url`. `hard` overrides the nepal-news class
    (the reviewer passes the never-auto verdict it already has)."""
    if not enabled(cfg):
        return int(cfg["min_sources"]), "global min_sources"
    sp = _sp(cfg)
    cat = topic.get("category")
    is_h = hard if hard is not None else is_hard(cfg, topic)
    if is_h:   # hard news in ANY category (a sports avalanche, an entertainment death) needs two independent sources
        return int((sp.get("nepal_news_hard") or {}).get("min_sources", 1)), f"{cat or 'news'} HARD: 1 trusted source, owner approval always"
    if cat == "entertainment":
        return int((sp.get("entertainment") or {}).get("min_sources", 1)), "entertainment: 1 trusted or entertainment-tier source"
    if cat == "sports":
        return int((sp.get("sports") or {}).get("min_sources", 1)), "sports: 1 trusted or official source"
    if cat == "nepal-news":
        soft_min = int((sp.get("nepal_news_soft") or {}).get("min_sources", 1))
        if any(s.get("tier") == 1 or is_official(str(s.get("url") or ""), cfg) for s in sources):
            return soft_min, "nepal-news soft: 1 tier-1 or official source"
        return soft_min, "nepal-news soft: 1 allowlisted source"
    return int(cfg["min_sources"]), "global min_sources"


def applied(cfg: Dict[str, Any], topic: Dict[str, Any], sources: List[Dict[str, Any]], hard: Optional[bool] = None) -> Dict[str, Any]:
    need, label = required(cfg, topic, sources, hard)
    return {"category": topic.get("category"), "rule": label, "required": need, "independent": len(sources),
            "single_source": len(sources) == 1, "hard": is_hard(cfg, topic) if hard is None else bool(hard), "domains": [str(s.get("domain") or s.get("url")) for s in sources],
            "tiers": [s.get("tier") for s in sources]}
