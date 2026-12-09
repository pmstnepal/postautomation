"""Bikram Sambat (BS) <-> AD dates: ONE implementation for every post agent (owner rule 2026-12-06: no wrong date is
ever published; LLMs must never convert BS to AD themselves).

Conversion is deterministic via the `nepali-datetime` library (BS 1975-2100; verified anchors in tests: 1 Baisakh 2081 =
2024-04-13, 1 Baisakh 2082 = 2025-04-14, 1 Baisakh 2080 = 2023-04-14).

Used by: writer (date table passed as data), verifier + publisher gate (check_draft refuses), reviewer (bot: fix the
wrong AD value only; human: hold).
"""
import re
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

import nepali_datetime as _nd

BS_MIN_YEAR, BS_MAX_YEAR = 2000, 2100
BS_NEWS_MIN_YEAR = 2070          # a 4-digit year >= 2070 in current news is BS unless explicitly AD
BS_NAMES = ["", "Baisakh", "Jestha", "Asar", "Shrawan", "Bhadra", "Asoj", "Kartik", "Mangsir", "Poush", "Magh",
            "Falgun", "Chaitra"]
AD_NAMES = ["", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
            "November", "December"]

_BS_ALIASES = {
    1: ["baisakh", "baishakh", "vaisakh", "vaishakh", "baisak", "बैशाख", "वैशाख", "बैसाख"],
    2: ["jestha", "jeth", "jyestha", "jyeshtha", "ज्येष्ठ", "जेठ", "जेष्ठ"],
    3: ["asar", "ashadh", "asadh", "ashad", "asaar", "आषाढ", "असार", "अषाढ"],
    4: ["shrawan", "shravan", "srawan", "saun", "sawan", "श्रावण", "साउन", "सावन"],
    5: ["bhadra", "bhadau", "bhadra", "भाद्र", "भदौ", "भाद्रपद"],
    6: ["asoj", "ashoj", "ashwin", "aswin", "asvin", "आश्विन", "असोज", "अश्विन"],
    7: ["kartik", "kartick", "kattik", "कार्तिक", "कात्तिक", "कार्तिक"],
    8: ["mangsir", "mangshir", "margashirsha", "marga", "मंसिर", "मङ्सिर", "मंसीर", "मार्ग", "मङ्सीर"],
    9: ["poush", "paush", "पौष", "पुष", "पुस"],
    10: ["magh", "माघ", "मघ"],
    11: ["falgun", "phalgun", "phagun", "fagun", "फाल्गुन", "फागुन", "फाल्गुण"],
    12: ["chaitra", "chait", "chaitr", "चैत्र", "चैत", "चैत्"],
}
_AD_SHORT = {"Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "Jun": 6, "Jul": 7, "Aug": 8, "Sep": 9, "Sept": 9, "Oct": 10,
             "Nov": 11, "Dec": 12}
_AD_ALIASES = {i: [AD_NAMES[i]] for i in range(1, 13)}
for _k, _v in _AD_SHORT.items():
    _AD_ALIASES[_v].append(_k)

_DEV = str.maketrans("०१२३४५६७८९", "0123456789")
BS_MONTH_LOOKUP = {a.lower(): m for m, names in _BS_ALIASES.items() for a in names}
AD_MONTH_LOOKUP = {a: m for m, names in _AD_ALIASES.items() for a in names}


def _alt(words) -> str:
    return "|".join(re.escape(w) for w in sorted(set(words), key=len, reverse=True))


_NONWORD = r"A-Za-zऀ-ॿ"   # Latin letters and the whole Devanagari block (letters, matras, virama)
_SUFFIX = r"(?=(?:मा|को|का|की|देखि|सम्म|बाट)(?![%s]))" % _NONWORD   # Nepali postpositions glued to a month name
_BSM = r"(?<![%s])(?P<bsm>%s)(?:(?![%s])|%s)" % (_NONWORD, _alt(BS_MONTH_LOOKUP), _NONWORD, _SUFFIX)
_ADM = r"(?<![A-Za-z])(?P<adm>%s)\.?(?![A-Za-z])" % _alt(AD_MONTH_LOOKUP)
_BS_MARK = r"(?<![A-Za-z])(?:B\.?\s?S\.?|V\.?\s?S\.?|Bikram\s+Sambat|वि\.?\s?सं\.?|विक्रम\s+संवत)(?![A-Za-z])"
_AD_MARK = r"(?<![A-Za-z])(?:A\.?\s?D\.?|C\.?E\.?)(?![A-Za-z])"
_DAY = r"(?P<d>\d{1,2})(?:st|nd|rd|th)?"
_YR = r"(?P<y>\d{4})"
_Y2 = r"(?P<y2>\d{4})"

# Each pattern: (name, regex, calendar-of-month, group order is read by names)
_FLAGS = re.I
PATTERNS: List[Tuple[str, "re.Pattern", str]] = [
    ("y_bsm_d", re.compile(rf"(?<!\d){_YR}\s*,?\s*{_BSM}\s*,?\s*{_DAY}(?!\d)", _FLAGS), "BS"),
    ("bsm_d_y", re.compile(rf"{_BSM}\s*,?\s*{_DAY}\s*,?\s*{_YR}(?!\d)", _FLAGS), "BS"),
    ("d_bsm_y", re.compile(rf"(?<!\d){_DAY}\s*,?\s*{_BSM}\s*,?\s*{_YR}(?!\d)", _FLAGS), "BS"),
    ("bsm_y", re.compile(rf"{_BSM}\s*,?\s*{_YR}(?!\d)", _FLAGS), "BS"),
    ("y_bsm", re.compile(rf"(?<!\d){_YR}\s*,?\s*{_BSM}(?!\s*\d)", _FLAGS), "BS"),
    ("bsm_d", re.compile(rf"{_BSM}\s+{_DAY}(?!\d)", _FLAGS), "BS"),
    ("adm_d_y", re.compile(rf"{_ADM}\s*{_DAY}\s*,?\s*{_YR}(?!\d)"), "AD"),
    ("d_adm_y", re.compile(rf"(?<!\d){_DAY}\s*,?\s*{_ADM}\s*,?\s*{_YR}(?!\d)"), "AD"),
    ("adm_y", re.compile(rf"{_ADM}\s*,?\s*{_YR}(?!\d)"), "AD"),
    ("adm_d", re.compile(rf"{_ADM}\s*{_DAY}(?![\d,]*\d)(?!\s*(?:st|nd|rd|th)?\s*,?\s*\d{{4}})"), "AD"),
    ("num_ymd", re.compile(r"(?<![\d/.\-])(?P<y>\d{4})\s*[/\-.]\s*(?P<m>\d{1,2})\s*[/\-.]\s*(?P<d>\d{1,2})(?![\d/.\-]*\d)"), "?"),
]
_BARE_YEAR = re.compile(r"(?<![\d/.\-,])(?P<y>20[7-9]\d|2100)(?![\d/.\-]?\d)")
_BS_AFTER = re.compile(r"^\s*[,(]?\s*" + _BS_MARK, re.I)
_AD_AFTER = re.compile(r"^\s*[,(]?\s*" + _AD_MARK + r"(?![A-Za-z])")
_BS_BEFORE = re.compile(_BS_MARK + r"[\s,:]*$", re.I)
_BS_CONTEXT = re.compile(r"(?:\b(?:in|since|year|of|by|until|till|from|during|fiscal|fy)\s+|\b(?:BS|B\.S\.|VS)\s*)$", re.I)


def normalize(text: str) -> str:
    """Devanagari digits -> Latin (same length, so spans stay valid)."""
    return str(text or "").translate(_DEV)


# ---- conversion --------------------------------------------------------------------------------------------

def bs_to_ad(y: int, m: int, d: int) -> Optional[date]:
    try:
        return _nd.date(int(y), int(m), int(d)).to_datetime_date()
    except (ValueError, TypeError, OverflowError):
        return None


def ad_to_bs(d: date) -> Optional[Tuple[int, int, int]]:
    try:
        b = _nd.date.from_datetime_date(d)
        return b.year, b.month, b.day
    except (ValueError, TypeError, OverflowError):
        return None


def fmt_ad(d: date) -> str:
    return f"{AD_NAMES[d.month]} {d.day}, {d.year}"


def fmt_bs(y: int, m: int, d: int) -> str:
    return f"{BS_NAMES[m]} {d}, {y} BS"


def fmt_pair(y: int, m: int, d: int) -> Optional[str]:
    ad = bs_to_ad(y, m, d)
    return f"{fmt_bs(y, m, d)} ({fmt_ad(ad)})" if ad else None


def bs_year_ad_range(y: int) -> Optional[Tuple[date, date]]:
    a, b = bs_to_ad(y, 1, 1), bs_to_ad(y, 12, 30) or bs_to_ad(y, 12, 29)
    if not a:
        return None
    last = None
    for dd in (32, 31, 30, 29):
        last = bs_to_ad(y, 12, dd)
        if last:
            break
    return a, last or b


# ---- detection ----------------------------------------------------------------------------------------------

def _mk(cal, y, m, d, span, text, **kw) -> Dict[str, Any]:
    r = {"calendar": cal, "y": y, "m": m, "d": d, "span": span, "text": text, "explicit": False, "ambiguous": False,
         "bs_year_as_ad": False, "invalid": False}
    r.update(kw)
    return r


def detect_dates(text: str) -> List[Dict[str, Any]]:
    """All BS and AD dates in `text` (Devanagari/Latin digits, BS month names in both scripts), sorted by position.
    Each: {calendar: 'BS'|'AD', y, m, d (None when partial), span, text, explicit (marker BS/AD seen), ambiguous
    (bare year with no marker), bs_year_as_ad (AD-format/explicit-AD date whose year is in the BS news range),
    invalid (impossible date)}."""
    s = normalize(text)
    taken: List[Tuple[int, int]] = []
    out: List[Dict[str, Any]] = []

    def free(a, b):
        return all(b <= x or a >= y for x, y in taken)

    for name, rx, cal in PATTERNS:
        for mt in rx.finditer(s):
            a, b = mt.span()
            if not free(a, b):
                continue
            g = mt.groupdict()
            y = int(g["y"]) if g.get("y") else None
            d = int(g["d"]) if g.get("d") else None
            if cal == "BS":
                m = BS_MONTH_LOOKUP[g["bsm"].lower()]
                c = "BS"
            elif cal == "AD":
                m = AD_MONTH_LOOKUP[g["adm"]]
                c = "AD"
            else:
                m = int(g["m"])
                c = "BS" if y >= BS_NEWS_MIN_YEAR else "AD"
                if not 1 <= m <= 12 or not 1 <= d <= 32 or not 1900 <= y <= BS_MAX_YEAR:
                    continue
            tail, head = s[b:b + 24], s[max(0, a - 24):a]
            rec = _mk(c, y, m, d, (a, b), text[a:b] if len(text) == len(s) else s[a:b])
            if c == "BS":
                if _BS_AFTER.match(tail) or _BS_BEFORE.search(head):
                    rec["explicit"] = True
                if _AD_AFTER.match(tail):
                    rec["bs_year_as_ad"] = True
                    rec["explicit"] = True
                rec["invalid"] = (y is not None and not (BS_MIN_YEAR <= y <= BS_MAX_YEAR)) or \
                                 (d is not None and y is not None and bs_to_ad(y, m, d) is None)
            else:
                if _AD_AFTER.match(tail):
                    rec["explicit"] = True
                if y is not None and y >= BS_NEWS_MIN_YEAR:
                    rec["bs_year_as_ad"] = True
                if y is not None and d is not None:
                    try:
                        date(y, m, d)
                    except ValueError:
                        rec["invalid"] = True
                elif d is not None and y is None:
                    rec["invalid"] = d > 31 or d < 1
            out.append(rec)
            taken.append((a, b))
    for mt in _BARE_YEAR.finditer(s):
        a, b = mt.span()
        if not free(a, b):
            continue
        y = int(mt.group("y"))
        tail, head = s[b:b + 24], s[max(0, a - 24):a]
        if _AD_AFTER.match(tail):
            out.append(_mk("AD", y, None, None, (a, b), s[a:b], explicit=True, bs_year_as_ad=True))
        else:
            marked = bool(_BS_AFTER.match(tail) or _BS_BEFORE.search(head))
            out.append(_mk("BS", y, None, None, (a, b), s[a:b], explicit=marked,
                           ambiguous=not marked and not _BS_CONTEXT.search(head)))
        taken.append((a, b))
    out.sort(key=lambda r: r["span"])
    return out


# ---- writer date table ----------------------------------------------------------------------------------------------

def date_table(sources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Deterministic rows the writer may copy: BS dates found in the sources with their converter AD value."""
    rows, seen = [], set()
    for i, s in enumerate(sources):
        for r in detect_dates(str(s.get("text", "")) + " " + str(s.get("title", ""))):
            if r["calendar"] != "BS" or r["invalid"] or r["y"] is None:
                continue
            key = (r["y"], r["m"], r["d"])
            if key in seen:
                continue
            seen.add(key)
            if r["m"] and r["d"]:
                rows.append({"source_idx": i, "bs": fmt_bs(*key), "ad": fmt_ad(bs_to_ad(*key)),
                             "pair": fmt_pair(*key)})
            elif r["m"]:
                a, b = bs_to_ad(r["y"], r["m"], 1), None
                rows.append({"source_idx": i, "bs": f"{BS_NAMES[r['m']]} {r['y']} BS",
                             "ad": f"starts {fmt_ad(a)}" if a else "", "pair": None})
            else:
                rng = bs_year_ad_range(r["y"])
                rows.append({"source_idx": i, "bs": f"{r['y']} BS",
                             "ad": f"{fmt_ad(rng[0])} to {fmt_ad(rng[1])}" if rng else "", "pair": None})
    return rows


def format_date_table(rows: List[Dict[str, Any]]) -> str:
    if not rows:
        return "(no Bikram Sambat dates found in the sources)"
    return "\n".join(f"- source {r['source_idx']}: {r['bs']} = {r['ad']}" for r in rows)


# ---- checks (verifier, publish gate, reviewer) -------------------------------------------------------------------------

def _src_keys(texts: List[str]) -> Dict[str, set]:
    """Everything the sources establish: BS and AD full dates (each converted to the other), partials, years."""
    k = {"bs": set(), "ad": set(), "bs_ym": set(), "ad_ym": set(), "ad_md": set(), "years": set()}
    for t in texts:
        for r in detect_dates(t):
            y, m, d = r["y"], r["m"], r["d"]
            if r["calendar"] == "BS":
                if y:
                    k["years"].add(("BS", y))
                if y and m and d and not r["invalid"]:
                    k["bs"].add((y, m, d))
                    ad = bs_to_ad(y, m, d)
                    k["ad"].add(ad)
                    k["ad_ym"].add((ad.year, ad.month))
                    k["ad_md"].add((ad.month, ad.day))
                    k["bs_ym"].add((y, m))
                elif y and m:
                    k["bs_ym"].add((y, m))
            else:
                if y and not r["bs_year_as_ad"]:
                    k["years"].add(("AD", y))
                if y and m and d and not r["invalid"]:
                    ad = date(y, m, d)
                    k["ad"].add(ad)
                    b = ad_to_bs(ad)
                    if b:
                        k["bs"].add(b)
                        k["bs_ym"].add(b[:2])
                    k["ad_ym"].add((y, m))
                    k["ad_md"].add((m, d))
                elif y and m:
                    k["ad_ym"].add((y, m))
                elif m and d:
                    k["ad_md"].add((m, d))
    return k


_PAIR_GAP = re.compile(r"^[\s(\[\],;:–—-]*(?:i\.?e\.?|or|aka|equivalent to|equals|=)?[\s(\[\],;:–—-]*$", re.I)


def _pairs(dates: List[Dict[str, Any]], s: str) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    out = []
    for a, b in zip(dates, dates[1:]):
        if {a["calendar"], b["calendar"]} != {"BS", "AD"}:
            continue
        gap = s[a["span"][1]:b["span"][0]]
        gap = re.sub(_BS_MARK + "|" + _AD_MARK, "", gap, flags=re.I)
        if len(gap) <= 20 and _PAIR_GAP.match(gap):
            out.append((a, b))
    return out


def check_text(text: str, source_texts: List[str], where: str = "text",
               sourced_weekdays: frozenset[date] = frozenset()) -> List[Dict[str, Any]]:
    """Problems for one text field. Each: {kind, found, expected (or None), where, span}.
    kinds: bs_as_ad, invalid, mismatch, unsourced."""
    s = normalize(text)
    dates = detect_dates(text)
    if not dates:
        return []
    keys = _src_keys(source_texts)
    probs: List[Dict[str, Any]] = []

    def add(kind, rec, expected=None, found=None):
        probs.append({"kind": kind, "found": found or rec["text"], "expected": expected, "where": where, "span": rec["span"]})

    in_pair = set()
    for a, b in _pairs(dates, s):
        bs, ad = (a, b) if a["calendar"] == "BS" else (b, a)
        if bs["invalid"] or ad["invalid"] or bs["y"] is None:
            continue
        if bs["m"] and bs["d"]:
            exp = bs_to_ad(bs["y"], bs["m"], bs["d"])
            if exp is None:
                continue
            ok = (ad["y"], ad["m"], ad["d"]) == (exp.year, exp.month, exp.day) if ad["d"] else \
                 (ad["y"], ad["m"]) == (exp.year, exp.month) if ad["m"] else ad["y"] == exp.year
            in_pair.add(id(bs)), in_pair.add(id(ad))
            if not ok and not ad["bs_year_as_ad"]:
                add("mismatch", ad, expected=fmt_ad(exp), found=ad["text"])
    for r in dates:
        y, m, d = r["y"], r["m"], r["d"]
        if id(r) in in_pair and r["calendar"] == "AD" and not r["bs_year_as_ad"]:
            continue   # an AD value paired with a BS date is judged by the pair rule (and the BS date's sourcing)
        if r["bs_year_as_ad"]:
            add("bs_as_ad", r, expected=None)
            continue
        if r["invalid"]:
            add("invalid", r)
            continue
        if r["calendar"] == "BS":
            if y is None:
                continue
            if m and d:
                ok = (y, m, d) in keys["bs"]
            elif m:
                ok = (y, m) in keys["bs_ym"] or any(b[:2] == (y, m) for b in keys["bs"])
            else:
                ok = ("BS", y) in keys["years"] or any(b[0] == y for b in keys["bs"]) \
                    or any(abs(ky[1] - y) == 0 for ky in keys["years"] if ky[0] == "BS")
                if not ok and r["ambiguous"]:
                    add("unsourced", r, expected="a BS year that appears in the cited sources (or write the AD year)")
                    continue
        else:
            if y is None and m and d:
                ok = (m, d) in keys["ad_md"] or any((day.month, day.day) == (m, d) for day in sourced_weekdays)
            elif y and m and d:
                ok = date(y, m, d) in keys["ad"] or date(y, m, d) in sourced_weekdays
            elif y and m:
                ok = (y, m) in keys["ad_ym"]
            else:
                continue
        if not ok:
            add("unsourced", r)
    return probs


def check_draft(fields: Dict[str, str], source_texts: List[str],
                sourced_weekdays: frozenset[date] = frozenset()) -> Dict[str, Any]:
    """fields: {title, excerpt, content (html ok), seoTitle, seoDescription, seoFocusKeyword, tags (joined)}.
    -> {problems: [...], findings: [{where, text, calendar, ...}], ok}. Rule (a) sourced/derivable, (b) pairs exact,
    (c) no BS-range year as AD."""
    from bs4 import BeautifulSoup
    problems, findings = [], []
    for where, val in fields.items():
        txt = " ".join(map(str, val)) if isinstance(val, (list, tuple)) else str(val or "")
        if where == "content" and "<" in txt:
            txt = BeautifulSoup(txt, "lxml").get_text(" ")
        for r in detect_dates(txt):
            findings.append({"where": where, "text": r["text"], "calendar": r["calendar"], "y": r["y"], "m": r["m"],
                             "d": r["d"], "ambiguous": r["ambiguous"]})
        problems += check_text(txt, source_texts, where, sourced_weekdays)
    return {"problems": problems, "findings": findings, "ok": not problems}


def describe_problem(p: Dict[str, Any]) -> str:
    exp = f" (expected {p['expected']})" if p.get("expected") else ""
    return f"{p['kind']} in {p['where']}: {p['found']!r}{exp}"


def fix_ad_value(text: str, problem: Dict[str, Any]) -> Optional[str]:
    """Replace ONLY the wrong AD span of a pair mismatch with the converter value. Works on plain text/HTML strings
    where the span text occurs exactly once; None otherwise."""
    if problem["kind"] != "mismatch" or not problem.get("expected"):
        return None
    found = problem["found"]
    if text.count(found) != 1:
        return None
    return text.replace(found, problem["expected"])


def source_texts(sources: List[Dict[str, Any]]) -> List[str]:
    """One string per source: body, title and publication date (all establish dates the draft may use)."""
    return [f"{s.get('text', '')} {s.get('title', '')} {s.get('date') or ''}" for s in sources]


def payload_fields(payload: Dict[str, Any]) -> Dict[str, Any]:
    """The publishable fields of an article payload (the sources footer is excluded: it quotes source dates)."""
    content = re.sub(r'<section class="pmst-sources".*?</section>', "", str(payload.get("content") or ""), flags=re.S)
    return {"title": payload.get("title"), "excerpt": payload.get("excerpt"), "content": content,
            "seoTitle": payload.get("seoTitle"), "seoDescription": payload.get("seoDescription"),
            "seoFocusKeyword": payload.get("seoFocusKeyword"), "tags": payload.get("tags") or []}


def draft_fields(draft: Dict[str, Any]) -> Dict[str, Any]:
    seo = draft.get("seo") or {}
    return {"title": draft.get("title"), "excerpt": draft.get("excerpt"), "content": draft.get("html"),
            "seoTitle": seo.get("title"), "seoDescription": seo.get("description"),
            "seoFocusKeyword": seo.get("focus_keyword"), "tags": draft.get("tags") or seo.get("keywords") or []}
