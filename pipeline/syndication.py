"""Wire/syndication grouping: several gathered sources that are the same story count as ONE source.
Offline and conservative. Two sources are merged only when
  (a) near-duplicate text: word 5-gram shingle Jaccard >= TEXT_JACCARD over the first SHINGLE_WORDS words, or
  (b) both carry the SAME explicit wire marker (AP / Reuters / AFP byline, credit or dateline) AND their
      titles are similar (SequenceMatcher ratio >= TITLE_SIM).
Within a group the cited member is the wire's own domain when present, else the best (lowest) trust tier,
else gather order."""
import re
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Set

TEXT_JACCARD = 0.6
TITLE_SIM = 0.8
SHINGLE_WORDS = 400
SHINGLE_N = 5

WIRE_DOMAINS = {"AP": "apnews.com", "Reuters": "reuters.com", "AFP": "afp.com"}
_WIRE_PATTERNS = {
    "AP": re.compile(r"\bAssociated Press\b|\(AP\)|\bBy\s+[A-Z][\w.' -]{2,40},?\s+(?:The\s+)?AP\b|\bAP\s+(?:photo|writer|reporter)\b"),
    "Reuters": re.compile(r"\(Reuters\)|\bReuters\b"),
    "AFP": re.compile(r"\(AFP\)|\bAgence France-Presse\b|\bAFP\b"),
}
_TOKEN = re.compile(r"\w+", re.UNICODE)
_TITLE_SUFFIX = re.compile(r"\s+[-|–—]\s+[^-|–—]{2,60}$")


def shingles(text: str) -> Set[str]:
    words = _TOKEN.findall((text or "").lower())[:SHINGLE_WORDS]
    if len(words) < SHINGLE_N:
        return {" ".join(words)} if words else set()
    return {" ".join(words[i:i + SHINGLE_N]) for i in range(len(words) - SHINGLE_N + 1)}


def jaccard(a: Set[str], b: Set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def wire_of(source: Dict[str, Any]) -> Optional[str]:
    """Explicit wire marker in the byline/credit area (head and tail of the text, author, publisher)."""
    text = source.get("text") or ""
    zones = [text[:600], text[-300:], str(source.get("author") or "")]
    for name, pat in _WIRE_PATTERNS.items():
        if any(pat.search(z) for z in zones):
            return name
    return None


def norm_title_for_sim(title: str) -> str:
    t = _TITLE_SUFFIX.sub("", (title or "").strip())
    return " ".join(_TOKEN.findall(t.lower()))


def title_similarity(a: str, b: str) -> float:
    x, y = norm_title_for_sim(a), norm_title_for_sim(b)
    return SequenceMatcher(None, x, y).ratio() if x and y else 0.0


def same_story(a: Dict[str, Any], b: Dict[str, Any]) -> Optional[str]:
    """Reason string if a and b are the same syndicated story, else None."""
    if jaccard(a["_sh"], b["_sh"]) >= TEXT_JACCARD:
        return "text_near_duplicate"
    if a["_wire"] and a["_wire"] == b["_wire"] and title_similarity(a.get("title", ""), b.get("title", "")) >= TITLE_SIM:
        return "wire_marker_and_title"
    return None


def _rank(s: Dict[str, Any], idx: int):
    own = WIRE_DOMAINS.get(s.get("_wire") or "")
    wire_own = 0 if (s.get("domain") in WIRE_DOMAINS.values()) else 1
    del own
    return (wire_own, s.get("tier", 99), idx)


def group_sources(sources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """-> list of groups {kept: source, members: [sources], wire, reasons}. Order follows first member."""
    items = []
    for s in sources:
        d = dict(s)
        d["_sh"], d["_wire"] = shingles(s.get("text", "")), wire_of(s)
        items.append(d)
    parent = list(range(len(items)))
    reasons: Dict[int, Set[str]] = {}

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            why = same_story(items[i], items[j])
            if why:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[rj] = ri
                reasons.setdefault(i, set()).add(why)
                reasons.setdefault(j, set()).add(why)
    buckets: Dict[int, List[int]] = {}
    for i in range(len(items)):
        buckets.setdefault(find(i), []).append(i)
    groups = []
    for idxs in buckets.values():
        best = min(idxs, key=lambda i: _rank(items[i], i))
        wires = {items[i]["_wire"] for i in idxs if items[i]["_wire"]}
        why = sorted(set().union(*(reasons.get(i, set()) for i in idxs))) if len(idxs) > 1 else []
        groups.append({"kept": sources[best], "members": [sources[i] for i in idxs],
                       "wire": sorted(wires)[0] if wires else None, "reasons": why})
    groups.sort(key=lambda g: sources.index(g["members"][0]))
    return groups


def describe(groups: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """JSON-safe record of the multi-member groups (gather.json `syndication_groups`)."""
    return [{"kept": g["kept"]["url"], "kept_domain": g["kept"]["domain"], "wire": g["wire"],
             "reasons": g["reasons"],
             "members": [{"url": m["url"], "domain": m["domain"], "tier": m.get("tier")} for m in g["members"]]}
            for g in groups if len(g["members"]) > 1]
