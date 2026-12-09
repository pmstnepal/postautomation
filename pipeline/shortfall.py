"""Plain-English explanation of why a run produced fewer posts than requested (summary.json `shortfall`,
`why_nothing_posted`, and the lines printed at the end of the log). Read-only over the stage files; changes no behaviour."""
from typing import Any, Dict, List, Optional


def explain_gather(entry: Dict[str, Any], gnews: Optional[Dict[str, Any]] = None) -> str:
    d = entry.get("detail") or {}
    parts: List[str] = []
    reason = str(entry.get("reason", ""))
    if "429" in reason or "Too Many" in reason or "request budget" in reason:
        return "rate-limited by Google News" + (" (request budget used up)" if "budget" in reason else " (HTTP 429)") + \
            ": the source search could not run for this topic"
    usable = d.get("usable") or []
    if usable:
        parts.append(f"only {len(usable)} trusted source{'s' if len(usable) != 1 else ''} ({', '.join(usable)})")
    else:
        parts.append("no trusted source could be read")
    for n in d.get("non_article") or []:
        parts.append(f"{n.get('domain')} link was a {n.get('page') or 'non-article'} page, not an article")
    for f in d.get("fetch_failures") or []:
        err, tries, dom = f.get("error", "failed"), int(f.get("tries") or 1), f.get("domain")
        if err.startswith("HTTP 4"):
            parts.append(f"{dom} refused access ({err})")
        elif tries > 1:
            parts.append(f"{dom} {err} after {tries} tries")
        else:
            parts.append(f"{dom}: {err}")
    for ir in d.get("irrelevant") or []:
        parts.append(f"{ir.get('domain')} source ({ir.get('title', '')[:50]!r}) did not cover the topic")
    if not usable and d.get("not_allowlisted"):
        parts.append(f"{d['not_allowlisted']} other link(s) came from sites that are not on the trusted list")
    if gnews and gnews.get("rate_limited"):
        parts.append(f"Google News rate-limited the search ({gnews['rate_limited']} refusal(s)) so fewer sources were found")
    tu = d.get("topup") or {}
    if tu.get("attempted"):
        parts.append("an extra search of trusted sites added " + (f"{tu.get('added')} source(s)" if tu.get("added") else "nothing"))
    return "; ".join(parts)


BLOCKING_MARK = ("facts:", "unclaimed", "date:", "claim ", "single-source", "follow-up", "contested", "citation", "removed")


def split_flags(flags: List[Any]) -> Dict[str, List[str]]:
    """Blocking reasons first (facts, dates, unsupported/contested claims), advisory notes (audience fit etc.) after."""
    block, notes = [], []
    for f in map(str, flags or []):
        (block if f.lower().startswith(BLOCKING_MARK) else notes).append(f)
    return {"blocking": block, "notes": notes}


def build(requested: Optional[Dict[str, Any]], scout: Dict[str, Any], gather: Dict[str, Any], fresh: Dict[str, Any],
          write: Dict[str, Any], publish: Dict[str, Any]) -> Dict[str, Any]:
    cat_of = {t.get("topic"): t.get("category") for t in scout.get("topics", [])}
    cat_of.update({t.get("topic"): t.get("category") for t in gather.get("topics", [])})
    cat_of.update({d.get("topic"): d.get("category") for d in gather.get("dropped", []) if d.get("category")})
    cats = list((requested or {}).get("counts") or {}) or sorted({c for c in cat_of.values() if c})
    posted_topics = {r.get("topic") for r in publish.get("results", []) if r.get("result") == "posted"}
    out: Dict[str, Any] = {}
    for c in cats:
        want = ((requested or {}).get("counts") or {}).get(c)
        reasons: List[Dict[str, Any]] = []

        def add(topic, stage, reason, detail=""):
            if topic not in posted_topics:
                reasons.append({"topic": topic, "stage": stage, "reason": reason, "detail": detail})

        scouted = [t for t in scout.get("topics", []) if t.get("category") == c]
        if want and len(scouted) < want:
            add(None, "scout", f"the scout found only {len(scouted)} usable topic(s) for {c} (wanted {want})")
        gn = scout.get("google_news") or {}
        if want and len(scouted) < want and (gn.get("rate_limited") or gn.get("over_cap_skipped")):
            add(None, "scout", f"Google News rate-limited the scouting search ({gn.get('rate_limited', 0)} refusal(s), "
                f"{gn.get('over_cap_skipped', 0)} request(s) skipped for the budget); discovery feeds carried the rest")
        for x in scout.get("excluded_low_fit", []):
            if x.get("category") == c:
                add(x["topic"], "scout", x["reason"] if x.get("reason") else
                    f"category fit {x['category_fit']:.2f} is below {x['min_fit']}: not forced into {c}")
        for d in gather.get("dropped", []):
            if cat_of.get(d.get("topic")) == c:
                add(d["topic"], "gather", explain_gather(d, gather.get("google_news")), d.get("reason", ""))
        for s in fresh.get("skipped", []):
            if cat_of.get(s.get("topic")) == c:
                add(s["topic"], "freshness", f"already covered ({s.get('prior_slug') or 'earlier article'}): {s.get('reason', '')}")
        for r in write.get("replacements", []):
            if r.get("category") == c:
                add(None, "write", f"replacement draft after a failed verification ({', '.join(r.get('replaced') or [])[:80]}): "
                    f"{r.get('topic') or 'no candidate'} -> {r.get('result', '')}; extra cost ${r.get('cost_usd', 0):.4f}")
        for r in write.get("refused", []):
            if cat_of.get(r.get("topic")) == c:
                add(r["topic"], "write", r.get("reason", "refused"))
        for f in write.get("failures", []):
            if cat_of.get(f.get("topic")) == c:
                add(f["topic"], "verify" if str(f.get("error", "")).startswith("verify") else "write", str(f.get("error"))[:200])
        for a in write.get("articles", []):
            tp = (a.get("topic") or {}).get("topic")
            v = a.get("verification") or {}
            if cat_of.get(tp) == c and v and not v.get("claims_verified"):
                sf_ = split_flags(v.get("flags", []))
                why = "; ".join(sf_["blocking"][:2]) or "; ".join(sf_["notes"][:1]) or "claims not all supported"
                add(tp, "verify", "the fact check did not pass: " + why,
                    ("advisory notes: " + "; ".join(sf_["notes"][:2])) if sf_["notes"] and sf_["blocking"] else "")
        for r in publish.get("results", []):
            if cat_of.get(r.get("topic")) == c and r.get("result") in ("refused", "skipped"):
                add(r["topic"], "publish", str(r.get("reason"))[:200])
        out[c] = {"requested": want, "posted": sum(1 for t in posted_topics if cat_of.get(t) == c), "reasons": reasons}
    return out


def why_nothing_posted(shortfall: Dict[str, Any], scout: Dict[str, Any], gather: Dict[str, Any]) -> str:
    firsts = []
    for c, v in shortfall.items():
        if v["reasons"]:
            r = v["reasons"][0]
            firsts.append(f"{c}: {r['reason']}" + (f" ({r['topic']})" if r.get("topic") else ""))
    funnel = (f"{len(scout.get('topics', []))} topic(s) scouted, {len(gather.get('topics', []))} had enough trusted sources")
    return "Nothing was posted: " + funnel + ("; " + " | ".join(firsts) if firsts else ".")


def outcome_line(n_posted: int, review: Optional[Dict[str, Any]]) -> str:
    """'posted 2: 1 published, 1 waiting for your approval - deaths topic' (plain English, from the chained review)."""
    r = review or {}
    if not r.get("chained"):
        return f"posted {n_posted}: waiting for review ({r.get('reason', 'not reviewed yet')})"
    if r.get("deferred"):
        return f"posted {n_posted}: review deferred ({r.get('note', 'will run later')}); the posts stay pending"
    parts = []
    if r.get("published"):
        parts.append(f"{len(r['published'])} published")
    for key, label in (("awaiting_owner", "waiting for your approval"), ("not_recommended", "not recommended")):
        items = r.get(key) or []
        if items:
            first = (items[0].get("reason") or "").split(". Check")[0].split(". Next")[0]
            parts.append(f"{len(items)} {label}" + (f" - {first[:110]}" if first else ""))
    tail = f" (review error: {r['error']})" if r.get("error") else ""
    return f"posted {n_posted}: " + (", ".join(parts) if parts else "no review outcome recorded") + tail


def log_lines(shortfall: Dict[str, Any]) -> List[str]:
    lines = []
    for c, v in shortfall.items():
        if v.get("requested") is not None and v["posted"] >= v["requested"]:
            continue
        lines.append(f"SHORTFALL {c}: requested {v['requested']}, posted {v['posted']}")
        for r in v["reasons"][:6]:
            lines.append(f"  - [{r['stage']}] {r.get('topic') or '(category)'}: {r['reason']}")
    return lines
