"""Date double-checks for EVERY source (owner rule 2026-12-07: "make it for all sources to double check the date, always").

On top of nepali_dates (BS<->AD pairs, unsourced dates) and the weekday<->date check in core_facts this module adds:
  * relative dates ("yesterday", "on Monday", "two days ago", "last week", Nepali हिजो / आज / गत हप्ता ...) resolved against the
    SOURCE's publication date; the article may keep a relative phrase only when it is still true on the article date;
  * plausibility: no event date after the source date unless the sentence is clearly future/scheduled, none absurdly old;
  * cross-source agreement: two sources giving different dates for the same event -> the article must say reports differ.
Everything is deterministic; nothing here guesses which of two sources is right.
"""
import re
from datetime import date, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from . import nepali_dates

WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_WD_EN = {"monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1, "wednesday": 2, "wed": 2, "thursday": 3, "thu": 3, "thur": 3,
          "thurs": 3, "friday": 4, "fri": 4, "saturday": 5, "sat": 5, "sunday": 6, "sun": 6}
_WD_NE = {"सोमबार": 0, "मङ्गलबार": 1, "मंगलबार": 1, "बुधबार": 2, "बिहीबार": 3, "बिहिबार": 3, "शुक्रबार": 4, "शनिबार": 5, "आइतबार": 6, "आइतवार": 6}
MONTHS = {"january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6,
          "july": 7, "jul": 7, "august": 8, "aug": 8, "september": 9, "sept": 9, "sep": 9, "october": 10, "oct": 10, "november": 11,
          "nov": 11, "december": 12, "dec": 12}
_NUMW = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
MON_RX = "(?:" + "|".join(sorted(MONTHS, key=len, reverse=True)) + ")"
WD_RX = "(?:" + "|".join(sorted(list(_WD_EN) + list(_WD_NE), key=len, reverse=True)) + ")"
FUTURE_CUES = re.compile(r"\b(?:will|scheduled|upcoming|set to|to be held|to be|begins?|starts?|opens?|due|deadline|until|through|by|next|"
                         r"from|expected|plans?|planned|announced|ahead of|before|on track)\b|हुने|हुनेछ", re.I)
HISTORIC_CUES = re.compile(r"\b(?:since|anniversary|history|founded|back in|first|last (?:year|decade)|in \d{4}|ago)\b", re.I)
HEDGE = re.compile(r"differ|disagree|conflict|vari(?:es|ed)|while (?:another|other)|another (?:report|source)|other reports?|unclear|"
                   r"not clear", re.I)
SAME_DAY_FUTURE_DAYS = 14
OLD_DAYS = 400


def wd_index(word: str) -> Optional[int]:
    w = word.lower().strip(".")
    return _WD_EN.get(w, _WD_NE.get(word))


def parse_date(v: Any) -> Optional[date]:
    """Source date field (ISO, with or without time/zone) -> date."""
    m = re.match(r"\s*(\d{4})-(\d{2})-(\d{2})", str(v or ""))
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def fmt_abs(d: date, with_weekday: bool = True) -> str:
    base = f"{d.strftime('%B')} {d.day}"
    return f"{WEEKDAY_NAMES[d.weekday()]}, {base}" if with_weekday else base


# ---- weekday + date, all forms ---------------------------------------------------------------------------------------------------------

_P_WD_D_MON = re.compile(r"(?<![A-Za-z])(?P<wd>" + WD_RX + r")\.?,?\s+(?:the\s+)?(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<mon>" + MON_RX +
                         r")\b\.?(?:,?\s+(?P<y>\d{4}))?", re.I)
_P_WD_MON_D = re.compile(r"(?<![A-Za-z])(?P<wd>" + WD_RX + r")\.?,?\s+(?P<mon>" + MON_RX + r")\b\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(?P<y>\d{4}))?", re.I)
_P_D_MON_WD = re.compile(r"(?<![A-Za-z\d])(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<mon>" + MON_RX + r")\b\.?(?:,?\s+(?P<y>\d{4}))?\s*[,(]\s*"
                         r"(?:on\s+)?(?P<wd>" + WD_RX + r")\b\.?\)?", re.I)
_P_MON_D_WD = re.compile(r"(?<![A-Za-z])(?P<mon>" + MON_RX + r")\b\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(?P<y>\d{4}))?\s*[,(]\s*"
                         r"(?:on\s+)?(?P<wd>" + WD_RX + r")\b\.?\)?", re.I)


def infer_date(m: int, d: int, ref: date, y: Optional[int] = None) -> Optional[date]:
    if y:
        try:
            return date(int(y), m, d)
        except ValueError:
            return None
    best = None
    for yy in (ref.year - 1, ref.year, ref.year + 1):
        try:
            cand = date(yy, m, d)
        except ValueError:
            continue
        if best is None or abs((cand - ref).days) < abs((best - ref).days):
            best = cand
    return best


def _latest_not_after(m: int, d: int, ref: date, slack: int = SAME_DAY_FUTURE_DAYS) -> Optional[date]:
    """A year-less date in news is the most recent such day (<= ref + slack); only an explicit year can be far in the future."""
    best = None
    for yy in (ref.year - 1, ref.year, ref.year + 1):
        try:
            cand = date(yy, m, d)
        except ValueError:
            continue
        if cand <= ref + timedelta(days=slack) and (best is None or cand > best):
            best = cand
    return best


def weekday_date_phrases(text: str, ref: date) -> List[Dict[str, Any]]:
    """Every date written WITH a weekday in any of the forms: 'Sunday, December 5', 'Sunday 5 December', 'Sun, Dec 5',
    'December 5 (Sunday)', '5th December (Sunday)'. -> [{phrase, span, wd, date, key}]"""
    out, spans = [], []
    for rx in (_P_WD_D_MON, _P_WD_MON_D, _P_D_MON_WD, _P_MON_D_WD):
        for m in rx.finditer(text or ""):
            if any(a < m.end() and m.start() < b for a, b in spans):
                continue
            wd = wd_index(m.group("wd"))
            mon = MONTHS.get(m.group("mon").lower().strip("."))
            if wd is None or mon is None:
                continue
            d = infer_date(mon, int(m.group("d")), ref, int(m.group("y")) if m.group("y") else None)
            if d is None:
                continue
            spans.append(m.span())
            out.append({"phrase": m.group(0).strip(), "span": m.span(), "wd": wd, "date": d,
                        "key": (wd, "AD", mon, int(m.group("d")), int(m.group("y")) if m.group("y") else None)})
    return out


# ---- relative dates ---------------------------------------------------------------------------------------------------------------------------

def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


_REL = [
    (re.compile(r"\byesterday\b|हिजो", re.I), "day", -1),
    (re.compile(r"\btomorrow\b|भोलि", re.I), "day", 1),
    (re.compile(r"\btoday\b|\btonight\b|\bthis (?:morning|afternoon|evening)\b|(?<![\w])आज(?![\w])", re.I), "day", 0),
    (re.compile(r"\b(?P<n>\d{1,2}|" + "|".join(_NUMW) + r") days? ago\b|(?P<nn>[०-९\d]+)\s*दिन अघि", re.I), "days_ago", None),
    (re.compile(r"\blast (?P<wd>" + "|".join(sorted(_WD_EN, key=len, reverse=True)) + r")\b", re.I), "wd_last", None),
    (re.compile(r"\bthis (?P<wd>" + "|".join(sorted(_WD_EN, key=len, reverse=True)) + r")\b", re.I), "wd_this", None),
    (re.compile(r"\bnext (?P<wd>" + "|".join(sorted(_WD_EN, key=len, reverse=True)) + r")\b", re.I), "wd_next", None),
    (re.compile(r"\blast week\b|गत हप्ता", re.I), "week", -1),
    (re.compile(r"\bthis week\b|यो हप्ता", re.I), "week", 0),
    (re.compile(r"\bnext week\b|अर्को हप्ता", re.I), "week", 1),
    (re.compile(r"\b(?:on |this past |past )?(?P<wd>monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b(?!\s*,?\s*(?:the\s+)?\d)(?!\s*,?\s+" + MON_RX + r"\b)", re.I), "wd_bare", None),
]


def relative_phrases(text: str, skip_spans: Iterable[Tuple[int, int]] = ()) -> List[Dict[str, Any]]:
    out, taken = [], list(skip_spans)
    for rx, kind, arg in _REL:
        for m in rx.finditer(text or ""):
            if any(a < m.end() and m.start() < b for a, b in taken):
                continue
            gd = m.groupdict()
            val = arg
            if kind == "days_ago":
                raw = gd.get("n") or gd.get("nn") or "0"
                val = _NUMW.get(raw.lower()) or int(raw.translate(str.maketrans("०१२३४५६७८९", "0123456789")))
            elif kind.startswith("wd_"):
                val = wd_index(gd["wd"])
            taken.append(m.span())
            out.append({"phrase": m.group(0), "span": m.span(), "kind": kind, "val": val})
    return sorted(out, key=lambda r: r["span"])


def resolve(kind: str, val: Any, ref: date) -> date:
    """The calendar day (or the Monday of the week for 'week' kinds) a relative phrase means when written on `ref`."""
    if kind == "day":
        return ref + timedelta(days=val)
    if kind == "days_ago":
        return ref - timedelta(days=val)
    if kind == "wd_last":
        d = ref - timedelta(days=1)
        while d.weekday() != val:
            d -= timedelta(days=1)
        return d if d != ref else ref - timedelta(days=7)
    if kind == "wd_this":
        return _monday(ref) + timedelta(days=val)
    if kind == "wd_next":
        return _monday(ref) + timedelta(days=7 + val)
    if kind == "wd_bare":   # news default: the most recent such weekday on/before the reference day
        d = ref
        while d.weekday() != val:
            d -= timedelta(days=1)
        return d
    if kind == "week":
        return _monday(ref) + timedelta(days=7 * val)
    return ref


def check_relative(text: str, where: str, pub: Optional[date], article: date, skip_spans=()) -> List[Dict[str, Any]]:
    """Relative phrases in the article: the day the SOURCE meant (resolved against its publication date) must still be the day the
    phrase means on the article date. No publication date -> not decidable here (recorded by the caller, not blocking)."""
    if pub is None:
        return []
    out = []
    for r in relative_phrases(text, skip_spans):
        src_day, art_day = resolve(r["kind"], r["val"], pub), resolve(r["kind"], r["val"], article)
        if src_day == art_day:
            continue
        repair = r["kind"] != "week"
        out.append({"kind": "relative_date", "severity": "refuse", "where": where, "found": r["phrase"],
                    "expected": fmt_abs(src_day) if repair else f"the week of {fmt_abs(src_day, False)}",
                    "resolved": src_day.isoformat(), "repairable": repair,
                    "message": f"relative date {r['phrase']!r} in {where} meant {fmt_abs(src_day)} when the source was published "
                               f"({pub.isoformat()}), but on the article date ({article.isoformat()}) it would mean {fmt_abs(art_day)}"})
    return out


# ---- plausibility -------------------------------------------------------------------------------------------------------------------------------

def _sentence_around(text: str, start: int, end: int) -> str:
    a = max(text.rfind(c, 0, start) for c in ".!?\n") + 1
    nxt = [i for i in (text.find(c, end) for c in ".!?\n") if i >= 0]
    end = min(nxt) if nxt else len(text)
    if end < len(text) and text[end] in ".!?":
        end += 1   # keep the sentence's own terminator (whole-sentence removal needs it)
    return text[a:end].strip()


_WEEKDAY_FUTURE = re.compile(
    r"\b(?:next|upcoming|will|shall|resumes?|scheduled|to play|going to|set to|begins?|starts?|opens?|"
    r"have (?:their|a) (?:\w+ )?fixture)\b", re.I)
_WEEKDAY_PAST = re.compile(
    r"\b(?:last|past|was|were|had|did|held|met|won|lost|beat|took|made|came|went|saw|said|"
    r"[a-z]{3,}ed)\b", re.I)


def _weekday_candidates(text: str, phrase: Dict[str, Any], pub: date) -> Tuple[date, ...]:
    kind, weekday = phrase["kind"], phrase["val"]
    if kind == "wd_this":
        return (resolve(kind, weekday, pub),)
    ahead = (weekday - pub.weekday()) % 7
    if ahead == 0:
        return (resolve(kind, weekday, pub),)
    future = pub + timedelta(days=ahead)
    past = future - timedelta(days=7)
    if kind == "wd_next":
        return (future,)
    if kind == "wd_last":
        return (past,)

    start, end = phrase["span"]
    before = re.split(r"[.!?;:\n,]", text[:start])[-1]
    after = re.split(r"[.!?;:\n,]", text[end:], maxsplit=1)[0]
    # A future cue governs the clause even when its verb is a past participle.
    context = before + phrase["phrase"]
    if _WEEKDAY_FUTURE.search(context):
        return (future,)
    if _WEEKDAY_PAST.search(context):
        return (past,)
    future_cue, past_cue = _WEEKDAY_FUTURE.search(after), _WEEKDAY_PAST.search(after)
    if future_cue or past_cue:
        return (future if future_cue and (not past_cue or future_cue.start() <= past_cue.start()) else past,)
    return (past, future)


def source_weekdays(text: str, pub: date) -> Iterable[Tuple[str, Tuple[date, ...]]]:
    explicit = [r["span"] for r in nepali_dates.detect_dates(text)]
    explicit += [r["span"] for r in weekday_date_phrases(text, pub)]
    # Also exclude weekdays attached to explicit BS dates.
    for start, end in list(explicit):
        before = re.search(r"\b" + WD_RX + r"\.?,?\s*(?:the\s+)?$", text[:start], re.I)
        after = re.match(r"\s*[,(]\s*(?:on\s+)?" + WD_RX + r"\b", text[end:], re.I)
        if before:
            explicit.append(before.span())
        if after:
            explicit.append((end, end + after.end()))
    for phrase in relative_phrases(text, explicit):
        if phrase["kind"].startswith("wd_"):
            yield phrase["phrase"], _weekday_candidates(text, phrase, pub)


def sourced_weekdays(sources: Iterable[Dict[str, Any]]) -> frozenset[date]:
    return frozenset(
        day
        for source in sources
        if (pub := parse_date(source.get("date")))
        for field in ("title", "text")
        for _, days in source_weekdays(str(source.get(field) or ""), pub)
        for day in days
    )


def check_plausibility(text: str, where: str, pub: Optional[date]) -> List[Dict[str, Any]]:
    if pub is None:
        return []
    out = []
    for r in nepali_dates.detect_dates(str(text or "")):
        if r.get("invalid") or not r.get("m") or not r.get("d"):
            continue
        try:
            if r["calendar"] == "BS":
                if not r.get("y"):
                    continue
                e = nepali_dates.bs_to_ad(int(r["y"]), int(r["m"]), int(r["d"]))
            else:
                e = infer_date(int(r["m"]), int(r["d"]), pub, int(r["y"])) if r.get("y") else _latest_not_after(int(r["m"]), int(r["d"]), pub)
        except (ValueError, TypeError):
            continue
        if e is None:
            continue
        sent = _sentence_around(text, *r["span"])
        if (e - pub).days > SAME_DAY_FUTURE_DAYS and not FUTURE_CUES.search(sent):
            out.append({"kind": "date_plausibility", "severity": "refuse", "where": where, "found": r["text"], "expected": None,
                        "message": f"date {r['text']!r} in {where} is {(e - pub).days} days after the source was published ({pub.isoformat()}) "
                                   f"and the sentence does not say it is scheduled/future"})
        elif (pub - e).days > OLD_DAYS and not HISTORIC_CUES.search(sent):
            out.append({"kind": "date_plausibility", "severity": "refuse", "where": where, "found": r["text"], "expected": None,
                        "message": f"date {r['text']!r} in {where} is {(pub - e).days} days before the source was published ({pub.isoformat()}): "
                                   f"too old for a news claim"})
    return out


# ---- cross-source agreement ----------------------------------------------------------------------------------------------------------------------

_STOP = {"that", "this", "with", "from", "have", "been", "were", "will", "their", "which", "after", "also", "said", "about", "into"}


def _content_words(sent: str, drop: Iterable[str]) -> set:
    dropped = {str(x).lower() for x in drop}
    return {w for w in re.findall(r"[a-z]{4,}", sent.lower()) if w not in _STOP and w not in MONTHS and w not in dropped}


def _dated_sentences(text: str, ref: date) -> List[Dict[str, Any]]:
    out = []
    for blk in str(text or "").split("\n"):
        for sent in re.split(r"(?<=[.!?])\s+", blk):
            for r in nepali_dates.detect_dates(sent):
                if r.get("invalid") or not r.get("m") or not r.get("d"):
                    continue
                if r["calendar"] == "AD":
                    d = infer_date(int(r["m"]), int(r["d"]), ref, int(r["y"]) if r.get("y") else None)
                else:
                    try:
                        d = nepali_dates.bs_to_ad(int(r["y"]), int(r["m"]), int(r["d"])) if r.get("y") else None
                    except (ValueError, TypeError):
                        d = None
                if d is not None:
                    out.append({"sentence": sent.strip(), "date": d, "text": r["text"], "words": _content_words(sent, [r["text"]])})
    return out[:60]


def date_conflicts(source_texts: List[str], ref: date) -> List[Dict[str, Any]]:
    """Pairs of sentences from DIFFERENT sources about the same event (content-word overlap) that carry different dates."""
    per = [_dated_sentences(t, ref) for t in source_texts]
    out = []
    for i in range(len(per)):
        for j in range(i + 1, len(per)):
            for a in per[i]:
                for b in per[j]:
                    if a["date"] == b["date"] or not a["words"] or not b["words"]:
                        continue
                    jac = len(a["words"] & b["words"]) / len(a["words"] | b["words"])
                    if jac >= 0.35 and len(a["words"] & b["words"]) >= 3:
                        out.append({"dates": sorted({a["date"].isoformat(), b["date"].isoformat()}), "sources": (i, j),
                                    "a": a["sentence"][:140], "b": b["sentence"][:140]})
    return out[:10]


def check_conflicts(text: str, where: str, conflicts: List[Dict[str, Any]], ref: date) -> List[Dict[str, Any]]:
    if not conflicts:
        return []
    bad = {d for c in conflicts for d in c["dates"]}
    out = []
    for r in nepali_dates.detect_dates(str(text or "")):
        if r.get("invalid") or not r.get("m") or not r.get("d") or r["calendar"] != "AD":
            continue
        d = infer_date(int(r["m"]), int(r["d"]), ref, int(r["y"]) if r.get("y") else None)
        if d is None or d.isoformat() not in bad:
            continue
        sent = _sentence_around(text, *r["span"])
        if HEDGE.search(sent):
            continue
        c = next(c for c in conflicts if d.isoformat() in c["dates"])
        out.append({"kind": "date_conflict", "severity": "refuse", "where": where, "found": r["text"], "expected": None, "sentence": sent.strip(),
                    "message": f"sources disagree on this date ({' vs '.join(c['dates'])}) and the article states {r['text']!r} without "
                               f"saying reports differ"})
    return out


# ---- repairs (never guess) --------------------------------------------------------------------------------------------------------------------------

def repair_relative(draft: Dict[str, Any], finding: Dict[str, Any]) -> bool:
    """Replace the relative phrase by the absolute day the source meant ('yesterday' -> 'on Sunday, December 6'); never for weeks."""
    if not finding.get("repairable"):
        return False
    html, found = draft.get("html") or "", finding["found"]
    if html.count(found) != 1:
        return False
    rx = re.compile(r"(?:\bon\s+)?" + re.escape(found), re.I)
    draft["html"] = rx.sub("on " + fmt_abs(date.fromisoformat(finding["resolved"])), html, count=1)
    return True


def repair_conflict(draft: Dict[str, Any], finding: Dict[str, Any]) -> bool:
    """Drop the whole sentence that states one of two disagreeing dates (whole sentence only)."""
    from .review import find_remove
    html = draft.get("html") or ""
    sent = finding.get("sentence") or ""
    if not sent:
        return False
    new = find_remove(html, sent)
    if new is None:
        return False
    draft["html"] = new
    return True


def source_date_notes(source_texts: List[str], pub_dates: List[date], ref: date,
                      dated_texts: Optional[List[Tuple[str, date]]] = None) -> Dict[str, Any]:
    """What the writer is told: source publication dates (with weekday), the relative phrases of the sources resolved to absolute
    days, and date conflicts."""
    pub = max(pub_dates) if pub_dates else None
    rel = []
    if dated_texts is None:
        dated_texts = [(t, pub) for t in source_texts] if pub else []
    for text, published in dated_texts:
        for phrase, days in source_weekdays(text, published):
            if len(days) == 1:
                rel.append(f'"{phrase}" in a source = {fmt_abs(days[0])}')
        for r in relative_phrases(text):
            if r["kind"].startswith("wd_"):
                continue
            day = resolve(r["kind"], r["val"], published)
            meaning = f"the week of {fmt_abs(day, False)}" if r["kind"] == "week" else fmt_abs(day)
            rel.append(f'"{r["phrase"]}" in a source = {meaning}')
    return {"pub": [f"{d.isoformat()} ({WEEKDAY_NAMES[d.weekday()]})" for d in sorted(set(pub_dates))],
            "relative": list(dict.fromkeys(rel))[:8],
            "conflicts": [f"{c['dates'][0]} vs {c['dates'][1]}: {c['a'][:70]!r} / {c['b'][:70]!r}" for c in date_conflicts(source_texts, ref)]}
