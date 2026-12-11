"""Flow v3 (2026-12-11) source-first discovery helpers.

The topic is an ACTUAL source article already in hand (a trusted feed / portal item), not a Google News search result:
items are ordered newest first inside the recency window and ranked against the high-rank keywords of config/keyword_map.yaml
(earlier term in a category's `terms` list = higher rank; `common` terms rank lower). The closest keyword match wins; ties go to the
newer item. Google News is optional corroboration only (see source_gatherer.gather_topic): its 429/cooldown never drops a topic that
already has its required sources. Pure functions, no network.
"""
import calendar
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

KEYWORD_MAP_PATH = Path(__file__).resolve().parent.parent / "config" / "keyword_map.yaml"


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9ऀ-ॿ]+", " ", str(s).lower()).strip()


def load_keyword_ranks(path: Path = KEYWORD_MAP_PATH) -> Dict[str, List[str]]:
    """{category: [terms, highest rank first]} with the `common` terms appended after the category's own."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    common = [str(t) for t in ((data.get("common") or {}).get("terms") or [])]
    out: Dict[str, List[str]] = {}
    for cat, v in data.items():
        if cat == "common" or not isinstance(v, dict):
            continue
        out[cat] = [str(t) for t in (v.get("terms") or [])] + common
    out["*"] = common
    return out


def keyword_score(text: str, category: Optional[str], ranks: Dict[str, List[str]]) -> float:
    """Closest high-rank match: the best (highest-rank) matching term decides; more matches add a small bonus. 0 = no match.
    Rank r (0 = highest) of n terms scores (n - r) / n; whole-word match on the normalised text."""
    t = " " + _norm(text) + " "
    cats = [category] if category in ranks else []
    cats.append("*")
    best, extra = 0.0, 0
    for cat in cats:
        terms = ranks.get(cat) or []
        n = len(terms)
        for r, term in enumerate(terms):
            if f" {_norm(term)} " in t:
                s = (n - r) / n
                if s > best:
                    best = s
                extra += 1
    return round(best + min(extra, 5) * 0.02, 4) if best else 0.0


def item_time(it: Dict[str, Any]) -> float:
    v = it.get("published_ts")
    return float(v) if isinstance(v, (int, float)) else 0.0


def entry_ts(entry: Any) -> Optional[float]:
    pp = entry.get("published_parsed") or entry.get("updated_parsed")
    return float(calendar.timegm(pp)) if pp else None


def rank_items(items: List[Dict[str, Any]], ranks: Dict[str, List[str]], now: Optional[datetime] = None,
               recency_hours: int = 48) -> List[Dict[str, Any]]:
    """Order feed items: trusted link first, then the closest keyword match, then newest first. Adds `keyword_rank`; items older than
    the recency window (when dated) are dropped."""
    now = now or datetime.now(timezone.utc)
    cutoff = now.timestamp() - recency_hours * 3600
    keep = []
    for it in items:
        ts = item_time(it)
        if ts and ts < cutoff:
            continue
        hint = it.get("category_hint")
        cat = hint if hint in ranks else None
        it["keyword_rank"] = keyword_score(str(it.get("text") or ""), cat, ranks)
        keep.append(it)
    keep.sort(key=lambda i: (not i.get("trusted_link"), -i["keyword_rank"], -item_time(i)))
    return keep
