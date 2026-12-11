"""Core facts check (owner rule 2026-12-07): verify names, locations, numbers, quotes, dates and times of an article
against its sources (or, in brief/original mode, the owner's notes + brief links). ONE implementation used by the
writer (facts table), the verifier, the publish gate and the reviewer. Deterministic: the model never converts dates or
times and never decides whether a name/place/number matches.

Findings: {kind: name|place|number|quote|time|date, severity: refuse|variant, where, found, expected, message}.
  variant = same entity spelled differently from the source (names/places): fixable to the source spelling.
  refuse  = not in the sources / wrong value (numbers, quotes, unsourced place or name, wrong time conversion).
Ignored as noise: lone digits 0-9, spelled numbers <= 10, years 1900-2100 (dates are nepali_dates' job), single capitalised
words (only multi-token name spans are checked), acronym-only spans.
"""
import re
import unicodedata
from datetime import date, datetime, time, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import yaml

from . import money, nepali_dates

PLACES_PATH = Path(__file__).resolve().parent.parent / "config" / "places.yaml"
KEYWORD_MAP_PATH = Path(__file__).resolve().parent.parent / "config" / "keyword_map.yaml"
BRAND = ("PMST US-Nepal", "PMST", "US-Nepal")
JW_VARIANT = 0.92
HEADLINE_FIELDS = ("title", "seoTitle")

# ---- normalisation ---------------------------------------------------------------------------------------------

_DEV_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_QUOTE_MAP = str.maketrans({"“": '"', "”": '"', "„": '"', "«": '"', "»": '"', "‘": "'", "’": "'", "‚": "'", "`": "'"})


def _is_dev(ch: str) -> bool:
    return "ऀ" <= ch <= "ॿ"


def normalize(s: Any) -> str:
    """NFC, case-fold, Latin diacritics stripped (Devanagari marks kept), punctuation -> space, whitespace collapsed."""
    t = unicodedata.normalize("NFC", str(s if s is not None else "")).translate(_QUOTE_MAP).translate(_DEV_DIGITS)
    out = []
    for ch in t.casefold():
        if _is_dev(ch):
            out.append(ch)
        elif ch.isalnum():
            out.append("".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c)))
        else:
            out.append(" ")
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _has(hay: str, needle: str) -> bool:
    return bool(needle) and re.search(r"(?<!\w)" + re.escape(needle) + r"(?!\w)", hay) is not None


def jaro_winkler(a: str, b: str) -> float:
    if a == b:
        return 1.0
    la, lb = len(a), len(b)
    if not la or not lb:
        return 0.0
    rng = max(max(la, lb) // 2 - 1, 0)
    ma, mb = [False] * la, [False] * lb
    m = 0
    for i, ca in enumerate(a):
        for j in range(max(0, i - rng), min(lb, i + rng + 1)):
            if not mb[j] and b[j] == ca:
                ma[i] = mb[j] = True
                m += 1
                break
    if not m:
        return 0.0
    t, k = 0, 0
    for i in range(la):
        if ma[i]:
            while not mb[k]:
                k += 1
            if a[i] != b[k]:
                t += 1
            k += 1
    jaro = (m / la + m / lb + (m - t / 2) / m) / 3
    p = 0
    for x, y in zip(a[:4], b[:4]):
        if x != y:
            break
        p += 1
    return jaro + p * 0.1 * (1 - jaro)


# ---- gazetteer + spelling equivalences ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def gazetteer() -> Tuple[Tuple[str, str, str], ...]:
    """((normalized alias, canonical, display alias), ...) longest alias first."""
    try:
        data = (yaml.safe_load(PLACES_PATH.read_text(encoding="utf-8")) or {}).get("places") or {}
    except (OSError, yaml.YAMLError):
        data = {}
    rows = []
    for canon, aliases in data.items():
        for al in [canon] + list(aliases or []):
            n = normalize(al)
            if n:
                rows.append((n, canon, str(al)))
    rows.sort(key=lambda r: -len(r[0]))
    return tuple(rows)


@lru_cache(maxsize=1)
def spelling_equivalences() -> Dict[str, str]:
    """normalized variant -> canonical spelling, from config/keyword_map.yaml 'spellings' (all categories)."""
    out: Dict[str, str] = {}
    try:
        data = yaml.safe_load(KEYWORD_MAP_PATH.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return out
    for sec in data.values():
        for k, v in ((sec or {}).get("spellings") or {}).items():
            if normalize(k) != normalize(v):
                out[normalize(k)] = str(v)
    return out


def find_places(text: str) -> List[Tuple[str, str]]:
    """[(canonical, alias as written)] for gazetteer places in text (longest match first, no overlaps)."""
    taken = normalize(text)
    found = []
    for alias_n, canon, disp in gazetteer():
        if any(_is_dev(ch) for ch in alias_n):   # Devanagari: allow a glued postposition (काठमाडौंमा = in Kathmandu)
            rx = re.compile(r"(?<![ऀ-ॿ\w])" + re.escape(alias_n) + r"(?:मा|ले|को|का|की|बाट|लाई|देखि|सम्म|हरू|हरु|मै|नै)?(?![ऀ-ॿ\w])")
        else:
            rx = re.compile(r"(?<!\w)" + re.escape(alias_n) + r"(?!\w)")
        if rx.search(taken):
            found.append((canon, disp))
            taken = rx.sub(" # ", taken)
    return found


# ---- numbers ---------------------------------------------------------------------------------------------------

_UNITS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
          "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
          "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
          "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_MULT = {"hundred": 100, "thousand": 1000, "lakh": 100000, "lakhs": 100000, "million": 10**6, "crore": 10**7,
         "crores": 10**7, "billion": 10**9, "k": 1000, "हजार": 1000, "लाख": 10**5, "करोड": 10**7, "अर्ब": 10**9}
_WORD_NUM = re.compile(r"\b(?:(?:%s)(?:[\s-]+(?:and\s+)?)?)+\b" % "|".join(sorted([*_UNITS, *[m for m in _MULT if m != "k"]],
                                                                                 key=len, reverse=True)), re.I)
_DIGIT_NUM = re.compile(
    r"(?<![\w.,])(?:[$₹€£]|Rs\.?\s?|NPR\s?|USD\s?)?(?P<n>\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:\s?(?P<m>million|billion|thousand|lakhs?|crores?|k|हजार|लाख|करोड|अर्ब)(?![A-Za-z]))?(?P<pct>\s?%)?", re.I)
_YEAR = range(1900, 2101)
_ORDINALS = dict(zip(
    ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth"),
    ("1st", "2nd", "3rd", "4th", "5th", "6th", "7th", "8th", "9th", "10th"),
))
_ORDINAL_NUM = re.compile(r"\b(?:" + "|".join(_ORDINALS.values()) + r")\b", re.I)
_ORDINAL_WORD = re.compile(r"\b(?:" + "|".join(_ORDINALS) + r")\b", re.I)


def _num_token(v: Decimal) -> str:
    return format(v.normalize(), "f")


def _words_to_value(words: str) -> Optional[Decimal]:
    total, cur, seen = 0, 0, False
    for w in re.split(r"[\s-]+", words.lower().strip()):
        if w in _UNITS:
            cur += _UNITS[w]
            seen = True
        elif w in _MULT:
            if w == "hundred":
                cur = max(cur, 1) * 100
            else:
                total += max(cur, 1) * _MULT[w]
                cur = 0
            seen = True
    return Decimal(total + cur) if seen else None


def extract_numbers(text: str) -> List[Dict[str, str]]:
    """Return raw numbers and canonical values for deterministic fact checks."""
    t = str(text or "").translate(_DEV_DIGITS)
    out, used = [], []
    for m in _ORDINAL_NUM.finditer(t):
        raw = m.group(0)
        out.append({"raw": raw, "value": raw.lower()})
        used.append(m.span())
    for m in _DIGIT_NUM.finditer(t):
        if any(a <= m.start() < b for a, b in used):
            continue
        try:
            v = Decimal(m.group("n").replace(",", ""))
        except InvalidOperation:
            continue
        raw = m.group(0).strip()
        if m.group("m"):
            v *= _MULT[m.group("m").lower()]
        if v == v.to_integral() and int(v) in _YEAR and not m.group("m") and "," not in raw and not m.group("pct"):
            continue
        if v < 10 and not m.group("pct") and raw[0].isdigit():
            near = t[max(0, m.start() - 3):m.end() + 3]
            if not re.search(r"\d\s?[-–]\s?\d", near):
                continue  # lone digits are noise; scores like 3-1 are kept
        out.append({"raw": raw, "value": _num_token(v)})
        used.append((m.start(), m.end()))
    for m in _WORD_NUM.finditer(t):
        if any(a <= m.start() < b for a, b in used):
            continue
        v = _words_to_value(m.group(0))
        if v is not None and v > 10:
            out.append({"raw": m.group(0).strip(), "value": _num_token(v)})
    return out


def number_word_values(text: str) -> set[str]:
    """Return word equivalents for matching a number already found in another text."""
    values = {_ORDINALS[m.group(0).lower()] for m in _ORDINAL_WORD.finditer(text)}
    for m in _WORD_NUM.finditer(text):
        if (value := _words_to_value(m.group(0))) is not None:
            values.add(_num_token(value))
    return values


# ---- times -----------------------------------------------------------------------------------------------------

ZONES = {"NPT": "Asia/Kathmandu", "NST": "Asia/Kathmandu", "ET": "America/New_York", "EST": "America/New_York",
         "EDT": "America/New_York", "CT": "America/Chicago", "CST": "America/Chicago", "CDT": "America/Chicago",
         "PT": "America/Los_Angeles", "PST": "America/Los_Angeles", "PDT": "America/Los_Angeles", "UTC": "UTC",
         "GMT": "UTC"}
ZONE_GROUP = {"NPT": "NPT", "NST": "NPT", "ET": "ET", "EST": "ET", "EDT": "ET", "CT": "CT", "CST": "CT", "CDT": "CT",
              "PT": "PT", "PST": "PT", "PDT": "PT", "UTC": "UTC", "GMT": "UTC"}
_ZONE_RE = r"(?:\s*(?P<z>NPT|NST|EST|EDT|ET|CST|CDT|CT|PST|PDT|PT|UTC|GMT)\b)?"
_TIME_RES = [
    re.compile(r"(?<![\d:.-])(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s?(?P<ap>[ap])\.?m\.?" + _ZONE_RE, re.I),
    re.compile(r"(?<![\d:.TZ-])(?P<h>[01]?\d|2[0-3]):(?P<m>[0-5]\d)(?!\s?[ap]\.?m)(?![\d:])" + _ZONE_RE),
    re.compile(r"(?<![\d:])(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s?बजे" + _ZONE_RE),
]


def extract_times(text: str) -> List[Dict[str, Any]]:
    """[{raw, h (0-23), m, zone, ambig}] - ambig = Nepali 'बजे' time without am/pm (compared modulo 12)."""
    t = str(text or "").translate(_DEV_DIGITS)
    out, spans = [], []
    for rx in _TIME_RES:
        for m in rx.finditer(t):
            if any(a <= m.start() < b for a, b in spans):
                continue
            h, mi = int(m.group("h")), int(m.group("m") or 0)
            ap = (m.groupdict().get("ap") or "").lower()
            if ap:
                if not 1 <= h <= 12:
                    continue
                h = h % 12 + (12 if ap == "p" else 0)
            elif h > 23:
                continue
            out.append({"raw": m.group(0).strip(), "h": h, "m": mi, "zone": (m.group("z") or "").upper() or None,
                        "ambig": "बजे" in m.group(0), "start": m.start(), "end": m.end()})
            spans.append((m.start(), m.end()))
    out.sort(key=lambda x: x["start"])
    return out


def _tz(label: str):
    from zoneinfo import ZoneInfo
    return ZoneInfo(ZONES[label.upper()])


def convert_time(h: int, m: int, from_zone: str, to_zone: str, on: date) -> Tuple[int, int, int]:
    """(hour, minute, day_offset) of h:m on date `on` in from_zone, expressed in to_zone (DST-aware via zoneinfo)."""
    src = datetime.combine(on, time(h, m), tzinfo=_tz(from_zone))
    dst = src.astimezone(_tz(to_zone))
    return dst.hour, dst.minute, (dst.date() - on).days


def fmt_clock(h: int, m: int) -> str:
    return f"{(h % 12) or 12}:{m:02d} {'pm' if h >= 12 else 'am'}"


def format_pair(h: int, m: int, from_zone: str, on: date, to_zone: str = "ET") -> str:
    """'7:00 pm NPT (8:15 am ET)' - the only wording the writer may use for a converted time."""
    th, tm, off = convert_time(h, m, from_zone, to_zone, on)
    tail = {0: "", 1: ", next day", -1: ", previous day"}.get(off, "")
    return f"{fmt_clock(h, m)} {ZONE_GROUP[from_zone.upper()]} ({fmt_clock(th, tm)} {ZONE_GROUP[to_zone.upper()]}{tail})"


def _same_clock(a_h: int, a_m: int, a_ambig: bool, b_h: int, b_m: int, b_ambig: bool) -> bool:
    if a_m != b_m:
        return False
    return (a_h % 12 == b_h % 12) if (a_ambig or b_ambig) else a_h == b_h


# ---- facts of one text -----------------------------------------------------------------------------------------

_LEAD_TOKENS = {"the", "a", "an", "in", "on", "at", "by", "for", "from", "with", "after", "before", "during", "according",
                "meanwhile", "however", "but", "and", "this", "that", "these", "those", "while", "when", "as", "if",
                "his", "her", "their", "its", "our", "we", "he", "she", "they", "it", "also", "later", "earlier",
                "prime", "minister", "president", "chief", "dr", "mr", "mrs", "ms", "police", "officials", "official",
                "sir", "former", "senior", "mayor", "coach", "captain", "monday", "tuesday", "wednesday", "thursday",
                "friday", "saturday", "sunday", "january", "february", "march", "april", "may", "june", "july",
                "august", "september", "october", "november", "december", "update", "nepal", "nepali", "us", "american",
                "nepalese", "why", "what", "how", "who", "here", "photo", "source", "sources", "to", "of", "not"}
# capitalised generic words (headings / sentence starts) that are never part of a person's name ("Theme" + "Reports differ ...")
_GENERIC_CAPS = {"theme", "themes", "report", "reports", "reported", "programme", "program", "award", "awards", "schedule", "overview", "background",
                 "highlights", "summary", "details", "venue", "lineup", "line-up", "context", "tickets", "ticket", "timing", "timings", "festival",
                 "update", "updates", "analysis", "reaction", "reactions", "history", "location", "dates", "date", "about", "key", "facts"}
_GENERIC_ORG = {"valley", "metropolitan", "city", "district", "university", "airport", "council", "committee", "ministry",
                "government", "municipality", "association", "board", "bank", "court", "police", "hospital", "school",
                "college", "stadium", "ground", "cricket", "football", "team", "national", "club", "league", "cup",
                "festival", "temple", "center", "centre", "department", "office", "commission", "party", "community"}
_TOK = r"(?:[A-Z][A-Za-z'’-]*|[A-Z]\.)"
_NAME_RE = re.compile(r"\b" + _TOK + r"(?:[ \t]+(?:(?:bin|de|van|von|al|ul|el|ibn)[ \t]+)?" + _TOK + r")+")
_DEV_TITLES = ("श्री", "डा.", "प्रधानमन्त्री", "मन्त्री", "राष्ट्रपति", "अध्यक्ष", "सभापति", "महासचिव", "कप्तान",
               "प्रशिक्षक", "गायक", "गायिका", "अभिनेता", "अभिनेत्री", "निर्देशक", "सांसद", "मेयर")
_DEV_NAME = re.compile(r"(?:%s)\s+((?:[ऀ-ॿ]+\s?){1,3})" % "|".join(re.escape(x) for x in _DEV_TITLES))
_QUOTE_RES = [re.compile(r"“([^”]{3,}?)”"), re.compile(r'"([^"]{3,}?)"'), re.compile(r"«([^»]{3,}?)»")]
_POSTPOS = ("लाई", "ले", "को", "का", "की", "मा", "बाट", "सँग", "देखि", "हरू", "हरु")


ROLE_WORDS = {"general", "manager", "director", "chairman", "chairperson", "chair", "minister", "ceo", "president", "captain",
              "coach", "actor", "actress", "singer", "producer", "spokesperson", "spokesman", "secretary", "executive", "officer",
              "owner", "founder", "presenter", "mayor", "chief", "head", "deputy", "vice", "lawyer", "spokeswoman", "editor",
              "manager's", "star", "filmmaker", "musician", "player", "bowler", "batter", "striker", "midfielder", "goalkeeper"}
_QUOTE_CHARS = "'‘’`\"“”«»"
_QUOTE_EDGE = re.compile(r"(?<!\w)[" + _QUOTE_CHARS + r"]|[" + _QUOTE_CHARS + r"](?!\w)")


def clean_quotes(text: str) -> str:
    """Quote marks around a title/name ('Shree Bukuro', ‘Shree Bukuro’, "x") become a separator so a name span never crosses
    them; apostrophes inside words stay."""
    return _QUOTE_EDGE.sub(" , ", str(text or ""))


def _tok_clean(tok: str) -> str:
    tok = re.sub(r"['’]s$", "", tok)
    return tok.strip(".,;:'’‘-\"“”")


def extract_names(text: str) -> List[str]:
    """Capitalised multi-token Latin spans (job titles / organisation prefixes / quote marks trimmed, pure places excluded)
    plus Devanagari spans that follow a title word."""
    names, t = [], clean_quotes(text)
    for m in _NAME_RE.finditer(t):
        toks = [x for x in (_tok_clean(x) for x in m.group(0).split()) if x]
        while toks and (toks[0].lower().strip(".") in _LEAD_TOKENS or toks[0].lower() in _GENERIC_CAPS):
            toks.pop(0)
        while toks and (toks[-1].lower().strip(".") in _LEAD_TOKENS or (toks[-1].lower() in _GENERIC_CAPS and toks[-1].lower() != "festival")):
            toks.pop()
        roles = [i for i, x in enumerate(toks) if x.lower() in ROLE_WORDS]
        if roles and len(toks) - roles[-1] - 1 >= 2:   # "QFX General Manager Tripti Giri" -> "Tripti Giri"
            toks = toks[roles[-1] + 1:]
        elif roles and roles[-1] == len(toks) - 1:
            toks = toks[:roles[-1]]
        if len(toks) < 2:
            continue
        span = " ".join(toks)
        pl = find_places(span)
        if pl and len(normalize(span).split()) <= len(normalize(pl[0][1]).split()):
            continue   # the span is just a place
        if re.fullmatch(r"[A-Z]{2,}(?:\s+[A-Z]{2,})*", span):
            continue   # acronym-only spans (ANFA, ICC)
        if span not in names:
            names.append(span)
    for m in _DEV_NAME.finditer(t):
        words = m.group(1).split()
        if words and words[-1] in _POSTPOS:
            words.pop()
        elif words:
            for suf in _POSTPOS:
                if words[-1].endswith(suf) and len(words[-1]) > len(suf) + 1:
                    words[-1] = words[-1][: -len(suf)]
                    break
        if words and " ".join(words) not in names:
            names.append(" ".join(words))
    return names


def extract_quotes(text: str) -> List[str]:
    out = []
    for rx in _QUOTE_RES:
        for m in rx.finditer(str(text or "")):
            q = m.group(1).strip()
            if len(q.split()) >= 2 and q not in out:
                out.append(q)
    return out


def extract_facts(text: str, lang: str = "en") -> Dict[str, Any]:
    """names, locations (canonical), numbers, quotes, dates, times of one text."""
    places = find_places(text)
    dates, times = nepali_dates.detect_dates(str(text or "")), extract_times(text)
    numtext = str(text or "")
    for frag in sorted({d["text"] for d in dates} | {t["raw"] for t in times}, key=len, reverse=True):
        numtext = numtext.replace(frag, " ")   # digits of dates and clock times are not 'numbers'
    return {"names": extract_names(text), "locations": list(dict.fromkeys(c for c, _ in places)),
            "location_spellings": [d for _, d in places], "numbers": extract_numbers(numtext), "quotes": extract_quotes(text),
            "dates": dates, "times": times}


# ---- corpus (the sources) ------------------------------------------------------------------------------------------

def event_dates(texts: Iterable[str]) -> List[date]:
    out: List[date] = []
    for t in texts:
        for r in nepali_dates.detect_dates(str(t)):
            try:
                if r.get("calendar") == "AD" and r.get("y") and r.get("m") and r.get("d"):
                    out.append(date(int(r["y"]), int(r["m"]), int(r["d"])))
            except (ValueError, TypeError):
                pass
        for m in re.finditer(r"(20\d\d)-(\d\d)-(\d\d)", str(t)):
            try:
                out.append(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
            except ValueError:
                pass
    out = list(dict.fromkeys(out))
    return out or [datetime.now(timezone.utc).date()]


def default_article_date(pub_dates: List[date]) -> date:
    """The date the article is published (today). Tests replace this with the source date so fixtures are clock-independent."""
    return datetime.now(timezone.utc).date()


class Corpus:
    def __init__(self, texts: Iterable[str], exempt: str = "", pub_dates: Optional[List[date]] = None,
                 article_date: Optional[date] = None):
        self.texts = [str(t or "") for t in texts]
        self.pub_dates = sorted(set(pub_dates or []))                 # SOURCE publication dates (relative dates resolve against these)
        self.article_date = article_date or default_article_date(self.pub_dates)
        self.sourced_weekdays = frozenset()
        self._conflicts = None
        self.norm = normalize(" ".join(self.texts + [exempt]))
        facts = [extract_facts(t) for t in self.texts]
        self.names = [n for f in facts for n in f["names"]]
        self.name_norms = [normalize(n) for n in self.names]
        self.place_spellings: Dict[str, List[str]] = {}
        for c, d in find_places(" ".join(self.texts)):
            self.place_spellings.setdefault(c, []).append(d)
        for t in self.texts:
            for c, d in find_places(t):
                if d not in self.place_spellings.setdefault(c, []):
                    self.place_spellings[c].append(d)
        self.places = set(self.place_spellings)
        self.numbers = {n["value"] for f in facts for n in f["numbers"]}
        self.number_word_values = set().union(*(number_word_values(t) for t in self.texts))
        self.number_raws = [n["raw"] for f in facts for n in f["numbers"]]
        self.quotes = [q for f in facts for q in f["quotes"]]
        self.times = [t for f in facts for t in f["times"]]
        self.dates = event_dates(self.texts)
        self.money = [m for t in self.texts for m in money.extract(t, bool(re.search(r"₹|INR|Indian rupee", t)))]
        self.fx_rates: List[Dict[str, Any]] = []
        letters = [ch for ch in " ".join(self.texts) if ch.isalpha()]
        self.nepali = bool(letters) and sum(1 for ch in letters if _is_dev(ch)) / len(letters) >= 0.3   # Nepali-language sources


def corpus_for_sources(sources: List[Dict[str, Any]], extra: Iterable[str] = (), exempt: str = "",
                       article_date: Optional[date] = None) -> Corpus:
    from . import date_checks
    texts = [f"{s.get('text', '')} {s.get('title', '')} {s.get('date') or ''} {s.get('publisher') or ''}" for s in sources]
    pubs = [d for d in (date_checks.parse_date(s.get("date")) for s in sources) if d]
    c = Corpus(texts + list(extra), exempt, pubs, article_date)
    c.source_texts = [str(s.get("text", "")) for s in sources]
    if sources:
        c.money = money.extract_sources(sources)   # 'Rs' = NPR, or INR for an Indian source
    c.dated_source_texts = [(text, pub) for text, source in zip(c.source_texts, sources)
                            if (pub := date_checks.parse_date(source.get("date")))]
    c.sourced_weekdays = date_checks.sourced_weekdays(sources)
    return c


def exempt_text(topic: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> str:
    """Names the article may use without a source: our brand, configured publisher names, the title of the earlier article
    a follow-up links to. NOT the topic/focus keyword (model- or owner-chosen text must not whitelist names)."""
    fu = topic.get("follow_up") or {}
    pubs = [str(v) for v in ((cfg or {}).get("publisher_names") or {}).values()]
    return " ".join(list(BRAND) + pubs + [str(fu.get("prior_title", ""))])


def corpus_for_topic(topic: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None, article_date: Optional[date] = None) -> Corpus:
    c = corpus_for_sources(topic.get("sources") or [], exempt=exempt_text(topic, cfg), article_date=article_date)
    c.fx_rates = list((cfg or {}).get("fx_rates") or [])
    return c


# ---- matching -------------------------------------------------------------------------------------------------

def match_name(name: str, c: Corpus) -> Tuple[str, Optional[str]]:
    """('exact', None) | ('variant', source spelling: safe to repair) | ('similar', source name: looks alike but may be
    another person, never repaired) | ('missing', None)."""
    n = normalize(name)
    if not n or _has(c.norm, n):
        return "exact", None
    toks = n.split()
    if any(set(toks) <= set(s.split()) for s in c.name_norms if s):
        return "exact", None
    if any(w in _GENERIC_ORG for w in toks) and all(_has(c.norm, w) for w in toks):
        return "exact", None
    eq = spelling_equivalences().get(n)
    if eq and _has(c.norm, normalize(eq)):
        return "variant", eq
    cands = {}   # source names within <= 2 surname edits (surname >= 5 letters, other tokens identical)
    for raw, sn in zip(c.names, c.name_norms):
        st = sn.split()
        if len(st) == len(toks) and st[:-1] == toks[:-1] and len(st[-1]) >= 5 and len(toks[-1]) >= 5 \
                and _edit_distance(toks[-1], st[-1]) <= 2:
            cands.setdefault(sn, raw)
    if len(cands) == 1:   # SAFE variant only when unambiguous AND the consonant skeletons agree (vowel/doubling spelling)
        sn, raw = next(iter(cands.items()))
        if _skeleton(sn.split()[-1]) == _skeleton(toks[-1]):
            return "variant", raw
    if cands:   # ambiguous or consonants differ: possibly another person, never auto-repaired
        return "similar", " / ".join(cands.values())
    best, best_s = None, 0.0   # anything else that merely looks alike may be a DIFFERENT person: never auto-repaired
    for raw, sn in zip(c.names, c.name_norms):
        if sn and sn[0] == n[0]:
            sc = jaro_winkler(n, sn)
            if sc > best_s:
                best, best_s = raw, sc
    if best and best_s >= JW_VARIANT:
        return "similar", best
    return "missing", None


def _skeleton(w: str) -> str:
    """Consonant skeleton: vowels a/e/i/o/u dropped (y kept), doubled letters collapsed."""
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[aeiou]", "", w.lower()))


def _edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _quote_ok(q: str, c: Corpus) -> bool:
    parts = [p for p in re.split(r"\s*(?:\.\.\.|…|\[\.\.\.\])\s*", q) if normalize(p)]
    return bool(parts) and all(_has(c.norm, normalize(p)) for p in parts)


def _time_ok(t: Dict[str, Any], c: Corpus) -> Tuple[bool, Optional[str]]:
    """(ok, expected converted value when a zone label was given but the value is wrong)."""
    tz = ZONE_GROUP.get(t["zone"] or "")
    for s in c.times:
        sz = ZONE_GROUP.get(s["zone"] or "")
        if _same_clock(t["h"], t["m"], t["ambig"], s["h"], s["m"], s["ambig"]) and (tz is None or sz is None or tz == sz):
            return True, None
    expected = None
    if tz:
        for s in c.times:
            sz = ZONE_GROUP.get(s["zone"] or "")
            if not sz or sz == tz:
                continue
            for on in c.dates:
                h, m, _off = convert_time(s["h"], s["m"], sz, tz, on)
                if _same_clock(t["h"], t["m"], t["ambig"], h, m, s["ambig"]):
                    return True, None
                expected = expected or f"{fmt_clock(h, m)} {tz}"
    return False, expected


def plain_text(html: str) -> str:
    """Article text for checking: sources footer and figures (captions are checked separately) removed."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html or "", "lxml")
    for el in soup.select("section.pmst-sources, figure"):
        el.decompose()
    for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "div", "td", "th", "tr", "br", "blockquote", "figcaption"]):
        el.append(chr(10))   # a heading/paragraph boundary is never part of a name span ("Theme" + "Reports differ ...")
    return soup.get_text(" ")


def check_fields(fields: Dict[str, Any], c: Corpus, include_dates: bool = True) -> List[Dict[str, Any]]:
    """Findings for every checked field {where: text-or-html-or-list}. Empty list = every fact verified."""
    findings: List[Dict[str, Any]] = []
    seen = set()

    def add(kind, sev, where, found, expected, msg, **extra):
        if (kind, found) in seen:
            return
        seen.add((kind, found))
        findings.append({"kind": kind, "severity": sev, "where": where, "found": found, "expected": expected,
                         "message": msg, **extra})

    texts = {}
    for where, val in fields.items():
        txt = " ".join(map(str, val)) if isinstance(val, (list, tuple)) else str(val or "")
        texts[where] = plain_text(txt) if "<" in txt else txt
    for where, txt in texts.items():
        if not txt.strip():
            continue
        f = extract_facts(txt)
        for q in f["quotes"]:
            if not _quote_ok(q, c):
                if c.nepali:   # a translated quote cannot be matched word for word: recorded, owner checks it
                    add("quote", "translated", where, q, None, f"quote in {where} is translated from a Nepali source: {q[:80]!r}")
                else:
                    add("quote", "refuse", where, q, None, f"quote in {where} is not verbatim in the sources: {q[:80]!r}")
        for n in ([] if where in HEADLINE_FIELDS else f["names"]):
            # headlines/SEO titles are Title Case ("Films Pulled From Theaters Amid Show Disputes" parses as a name): their
            # numbers, dates, places and quotes are checked, but names only where they appear in the body
            verdict, exp = match_name(n, c)
            if verdict != "exact" and where in HEADLINE_FIELDS and all(_has(c.norm, w) for w in normalize(n).split()):
                verdict, exp = "exact", None   # Title Case headlines: capitalised words that all occur in the sources
            if verdict == "variant":
                add("name", "variant", where, n, exp, f"name {n!r} in {where} is spelled differently in the sources ({exp!r})")
            elif c.nepali and verdict in ("similar", "missing"):   # transliterated from Devanagari: cannot be matched
                add("name", "translated", where, n, None, f"name {n!r} in {where} is transliterated from a Nepali source: check the spelling",
                    match=verdict)
            elif verdict == "similar":
                add("name", "refuse", where, n, exp, f"name {n!r} in {where} is not in the sources (the sources have {exp!r}: "
                    f"possibly a different person, not auto-corrected)")
            elif verdict == "missing":
                add("name", "refuse", where, n, None, f"name {n!r} in {where} is not in the sources")
        for canon, alias in dict.fromkeys(find_places(txt)):
            if canon not in c.places:
                add("place", "refuse", where, alias, None, f"place {alias!r} in {where} is not in the sources")
            elif not c.nepali and normalize(alias) not in {normalize(x) for x in c.place_spellings.get(canon, [])}:
                exp = c.place_spellings[canon][0]
                add("place", "variant", where, alias, exp, f"place {alias!r} in {where} is spelled {exp!r} in the sources")
        mfs, mentions = money.check_text(txt, where, c.money, c.fx_rates)
        for mf in mfs:
            add(mf["kind"], mf["severity"], where, mf["found"], mf["expected"], mf["message"])
            findings[-1].update({k: mf[k] for k in ("amount", "source_currency", "currency_basis") if k in mf})
        if mentions:   # an amount's digits are checked as money, not again as plain numbers
            numtext = money.blank_spans(txt, mentions)
            for frag in sorted({d["text"] for d in f["dates"]} | {t["raw"] for t in f["times"]}, key=len, reverse=True):
                numtext = numtext.replace(frag, " ")
            f["numbers"] = extract_numbers(numtext)
        for n in f["numbers"]:
            if n["value"] not in c.numbers and n["value"] not in c.number_word_values:
                add("number", "refuse", where, n["raw"], None, f"number {n['raw']!r} in {where} is not in the sources")
        for t in f["times"]:
            ok, exp = _time_ok(t, c)
            if not ok:
                add("time", "refuse", where, t["raw"], exp, f"time {t['raw']!r} in {where} matches no source time"
                    + (f" (conversion gives {exp})" if exp else ""))
    from . import date_checks
    ref = max(c.pub_dates) if c.pub_dates else (max(c.dates) if c.dates else c.article_date)
    if c._conflicts is None:
        c._conflicts = date_checks.date_conflicts(getattr(c, "source_texts", c.texts), ref) if len(c.texts) > 1 else []
    for where, txt in texts.items():   # EVERY date, from any source: weekday, relative, plausibility, cross-source agreement
        for f in weekday_findings(txt, c.dates, c.texts, where):
            add(f["kind"], f["severity"], where, f["found"], f["expected"], f["message"])
        skip = [(txt.find(p["phrase"]), txt.find(p["phrase"]) + len(p["phrase"])) for p in weekday_pairs(txt, ref) if p["phrase"] in txt]
        found_rel = date_checks.check_relative(txt, where, max(c.pub_dates) if c.pub_dates else None, c.article_date, skip)
        for f in found_rel + date_checks.check_plausibility(txt, where, max(c.pub_dates) if c.pub_dates else None) + \
                date_checks.check_conflicts(txt, where, c._conflicts, ref):
            if (f["kind"], f["found"]) not in seen:
                add(f["kind"], f["severity"], where, f["found"], f.get("expected"), f["message"])
                findings[-1].update({k: v for k, v in f.items() if k in ("resolved", "repairable", "sentence")})
    if include_dates:
        res = nepali_dates.check_draft(texts, c.texts, c.sourced_weekdays)
        for p in res["problems"]:
            add("date", "refuse", p.get("where", "text"), str(p.get("found")), p.get("expected"),
                nepali_dates.describe_problem(p))
    return findings


WEEKDAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6,
            "सोमबार": 0, "मङ्गलबार": 1, "मंगलबार": 1, "बुधबार": 2, "बिहीबार": 3, "बिहिबार": 3, "शुक्रबार": 4, "शनिबार": 5,
            "आइतबार": 6, "आइतवार": 6}
WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_WD = "(?:" + "|".join(sorted(WEEKDAYS, key=len, reverse=True)) + ")"
_WD_BEFORE = re.compile(r"(?P<wd>" + _WD + r")\.?,?\s*(?:the\s+)?$", re.I)
_WD_AFTER = re.compile(r"^(?P<sep>\s*[,(]\s*(?:on\s+)?)(?P<wd>" + _WD + r")\b\)?", re.I)


def _infer_year(m: int, d: int, ref: date) -> Optional[date]:
    best = None
    for y in (ref.year - 1, ref.year, ref.year + 1):
        try:
            cand = date(y, m, d)
        except ValueError:
            continue
        if best is None or abs((cand - ref).days) < abs((best - ref).days):
            best = cand
    return best


def weekday_pairs(text: str, ref: date) -> List[Dict[str, Any]]:
    """Every date written WITH a weekday ("Sunday, December 5", "December 5 (Sunday)", BS with a Nepali weekday):
    [{phrase, weekday, actual, ok, key}]. A year-less AD date takes the year nearest to `ref` (the article/source date)."""
    out = []
    for r in nepali_dates.detect_dates(str(text or "")):
        if r.get("invalid") or not r.get("m") or not r.get("d"):
            continue
        s0, e0 = r["span"]
        mb = _WD_BEFORE.search(text[max(0, s0 - 25):s0])
        ma = None if mb else _WD_AFTER.match(text[e0:e0 + 24])
        if not (mb or ma):
            continue
        wd = WEEKDAYS.get((mb or ma).group("wd").lower()) if (mb or ma).group("wd").lower() in WEEKDAYS else WEEKDAYS.get((mb or ma).group("wd"))
        if wd is None:
            continue
        try:
            if r["calendar"] == "BS":
                if not r.get("y"):
                    continue
                ad = nepali_dates.bs_to_ad(int(r["y"]), int(r["m"]), int(r["d"]))
            elif r.get("y"):
                ad = date(int(r["y"]), int(r["m"]), int(r["d"]))
            else:
                ad = _infer_year(int(r["m"]), int(r["d"]), ref)
        except (ValueError, TypeError):
            continue
        if ad is None:
            continue
        phrase = text[s0 - len(mb.group(0)) if False else (s0 - (len(text[max(0, s0 - 25):s0]) - mb.start())) if mb else s0: e0 + (ma.end() if ma else 0)]
        out.append({"phrase": phrase.strip(), "weekday": WEEKDAY_NAMES[wd], "actual": WEEKDAY_NAMES[ad.weekday()], "ok": ad.weekday() == wd,
                    "key": (wd, r["calendar"], r["m"], r["d"], r.get("y")), "date": ad})
    from . import date_checks   # 'Sunday 5 December', 'Sun, Dec 5', '5th December (Sunday)' ...
    for p in date_checks.weekday_date_phrases(str(text or ""), ref):
        if any(p["phrase"] in q["phrase"] or q["phrase"] in p["phrase"] for q in out):
            continue
        out.append({"phrase": p["phrase"], "weekday": WEEKDAY_NAMES[p["wd"]], "actual": WEEKDAY_NAMES[p["date"].weekday()],
                    "ok": p["date"].weekday() == p["wd"], "key": p["key"], "date": p["date"]})
    return out


def weekday_findings(text: str, ref_dates: List[date], source_texts: Iterable[str] = (), where: str = "content") -> List[Dict[str, Any]]:
    """weekday/date mismatches in `text` (kind 'weekday', refuse). A pair that two different sources both state is accepted."""
    ref = max(ref_dates) if ref_dates else datetime.now(timezone.utc).date()
    confirmed: Dict[Any, int] = {}
    for st in source_texts:
        for k in {p["key"] for p in weekday_pairs(str(st), ref)}:
            confirmed[k] = confirmed.get(k, 0) + 1
    out = []
    for p in weekday_pairs(text, ref):
        if p["ok"] or confirmed.get(p["key"], 0) >= 2:
            continue
        out.append({"kind": "weekday", "severity": "refuse", "where": where, "found": p["phrase"], "expected": p["actual"],
                    "message": f"weekday/date mismatch in {where}: {p['phrase']!r} ({p['date'].strftime('%B')} {p['date'].day}, "
                               f"{p['date'].year} is a {p['actual']}, not {p['weekday']})"})
    return out


def repair_weekday(draft: Dict[str, Any], finding: Dict[str, Any]) -> bool:
    """Never 'correct' by guessing which half is wrong: drop the weekday-date phrase. 'until [time] on <phrase>' becomes
    'in the latest weekly report'; any other use removes the whole sentence. html only."""
    from .review import find_remove
    html, found = draft.get("html") or "", finding["found"]
    if html.count(found) != 1:
        return False
    rx = re.compile(r"(?:(?:until|through)\s+(?:\d{1,2}:\d{2}\s*[APap]\.?[Mm]\.?\s+)?(?:on\s+)?)" + re.escape(found))
    if rx.search(html):
        draft["html"] = rx.sub("in the latest weekly report", html, count=1)
        return True
    from bs4 import BeautifulSoup
    plain = BeautifulSoup(html, "lxml").get_text(" ")
    for sent in re.split(r"(?<=[.!?])\s+", plain):
        if found in sent:
            new = find_remove(html, sent.strip())
            if new is not None:
                draft["html"] = new
                return True
    return False


def draft_fields(draft: Dict[str, Any], captions: Iterable[str] = ()) -> Dict[str, Any]:
    seo = draft.get("seo") or {}
    f = {"title": draft.get("title"), "excerpt": draft.get("excerpt"), "content": draft.get("html"),
         "seoTitle": seo.get("title"), "seoDescription": seo.get("description")}
    for i, cap in enumerate(captions):
        f[f"caption{i + 1}"] = cap
    return f


def payload_fields(payload: Dict[str, Any], captions: Iterable[str] = ()) -> Dict[str, Any]:
    f = {"title": payload.get("title"), "excerpt": payload.get("excerpt"), "content": payload.get("content"),
         "seoTitle": payload.get("seoTitle"), "seoDescription": payload.get("seoDescription")}
    for i, cap in enumerate(captions):
        f[f"caption{i + 1}"] = cap
    return f


def refusal_reason(findings: List[Dict[str, Any]], limit: int = 3) -> Optional[str]:
    bad = [f for f in findings if f["kind"] != "date" and f["severity"] != "translated"]
    return ("facts: " + "; ".join(f["message"] for f in bad[:limit])) if bad else None


def _replace_span(text: str, found: str, expected: str) -> str:
    """Replace `found` only where it is a whole matched span: not part of a longer capitalised name (before/after)."""
    out, last = [], 0
    for m in re.finditer(r"(?<!\w)" + re.escape(found) + r"(?!\w)", text):
        before, after = text[:m.start()], text[m.end():]
        if re.search(r"[A-Z][\w'’.-]*[ \t]+$", before) or re.match(r"[ \t]+[A-Z]", after):
            continue
        out.append(text[last:m.start()] + expected)
        last = m.end()
    return "".join(out) + text[last:]


def autofix_variants(draft: Dict[str, Any], findings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Pipeline-side repair of name/place spelling variants in a draft (title, excerpt, html, seo). Marks each finding
    status fixed/unfixed and returns the applied fixes (recorded in the verification result)."""
    fixes = []
    for f in findings:
        if f["severity"] != "variant" or not f.get("expected") or f["kind"] not in ("name", "place", "money"):
            continue
        changed = False
        for key in ("title", "excerpt", "html"):
            v = draft.get(key)
            if isinstance(v, str):
                new = _replace_span(v, f["found"], f["expected"])
                if new != v:
                    draft[key], changed = new, True
        seo = draft.get("seo") or {}
        for key in ("title", "description"):
            if isinstance(seo.get(key), str):
                new = _replace_span(seo[key], f["found"], f["expected"])
                if new != seo[key]:
                    seo[key], changed = new, True
        f["status"] = "fixed" if changed else "unfixed"
        if changed:
            fixes.append({"kind": f["kind"], "from": f["found"], "to": f["expected"]})
    return fixes


MONEY_REMOVAL_CAP = 2   # sentences removed per post for a wrong amount; more -> hold


def drop_money_sentence(html: str, found: str) -> Optional[str]:
    """Remove the ONE whole body sentence containing the wrong amount `found` (a non-core sentence: never the lead = first sentence of
    the first paragraph). None = cannot do it safely (lead, several paragraphs, not found) -> hold."""
    paras = list(re.finditer(r"<p[^>]*>(.*?)</p>", html or "", re.S))
    hits = [(i, p) for i, p in enumerate(paras) if found in p.group(1)]
    if len(hits) != 1:
        return None
    i, p = hits[0]
    inner = p.group(1)
    sents = re.split(r"(?<=[.!?])\s+", inner)
    idx = [k for k, x in enumerate(sents) if found in x]
    if len(idx) != 1 or (i == 0 and idx[0] == 0):
        return None
    kept = " ".join(x for k, x in enumerate(sents) if k != idx[0]).strip()
    new = (p.group(0).replace(inner, kept, 1)) if kept else ""
    return html[:p.start()] + new + html[p.end():]


def money_removable(f: Dict[str, Any]) -> bool:
    """A wrong amount (value, currency, conversion, sum) in a body sentence is removable; title/excerpt/SEO/captions are critical."""
    return money.is_money(f) and f["severity"] == "refuse" and f.get("where") == "content"


def unresolved(findings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [f for f in findings if f["kind"] != "date" and f.get("status") != "fixed" and f["severity"] != "translated"]


# ---- writer facts table ----------------------------------------------------------------------------------------------

DATE_KINDS = ("weekday", "relative_date", "date_plausibility", "date_conflict", "date")


def date_checks_notes(c: "Corpus") -> Dict[str, Any]:
    from . import date_checks
    ref = max(c.pub_dates) if c.pub_dates else c.article_date
    notes = date_checks.source_date_notes(getattr(c, "source_texts", c.texts), c.pub_dates, ref,
                                         getattr(c, "dated_source_texts", None))
    issues = []   # a source's own weekday/date disagreements (e.g. "Sunday, December 5" when Dec 5 is a Saturday)
    for t in getattr(c, "source_texts", c.texts):
        for p in weekday_pairs(str(t), ref):
            if not p["ok"]:
                issues.append(f'"{p["phrase"]}" (that date is a {p["actual"]})')
    notes["issues"] = list(dict.fromkeys(issues))[:5]
    return notes


def date_context_lines(c: "Corpus", record: Optional[Dict[str, Any]] = None) -> List[str]:
    """What the reviewer model is told (computed by code, treat as correct): source publication dates, relative phrases resolved
    to absolute days, the sources' own date problems and conflicts."""
    n = date_checks_notes(c)
    rc = (record or {}).get("date_checks") or {}
    pubs = n["pub"] or list(rc.get("source_pub_dates") or [])
    lines = []
    if pubs:
        lines.append("source publication dates: " + "; ".join(pubs))
    for r in (n["relative"] or list(rc.get("relative_in_sources") or [])):
        lines.append(f"relative phrase resolved by code: {r}")
    for i in n.get("issues", []):
        lines.append(f"source date problem (the source itself is inconsistent): {i}")
    for x in (n["conflicts"] or list(rc.get("conflicts") or [])):
        lines.append(f"sources disagree on a date: {x}")
    if lines:
        lines.append("A date the article derives from these lines (e.g. 'released on Monday' + publication date) is SUPPORTED.")
    return lines


def sentence_date_status(sentence: str, c: "Corpus") -> Tuple[bool, bool, List[Dict[str, Any]]]:
    """-> (non_date_ok, date_ok, findings) for ONE sentence: numbers, names, places, quotes, times must match the sources exactly
    (non_date_ok); every date/weekday in it must pass the date checks (date_ok)."""
    fs = check_fields({"content": sentence}, c, include_dates=True)
    non_date = [f for f in fs if f["kind"] not in DATE_KINDS and f["severity"] != "translated"]
    date_f = [f for f in fs if f["kind"] in DATE_KINDS]
    return not non_date, not date_f, fs


def date_check_summary(c: "Corpus", findings: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Recorded in verify results and summary.json (`date_checks`)."""
    notes = date_checks_notes(c)
    kinds = ("weekday", "relative_date", "date_plausibility", "date_conflict", "date")
    return {"source_pub_dates": notes["pub"], "article_date": c.article_date.isoformat(), "relative_in_sources": notes["relative"],
            "conflicts": notes["conflicts"], "findings": [{k: f.get(k) for k in ("kind", "where", "found", "expected", "status", "message")}
                                                           for f in findings if f["kind"] in kinds]}


def facts_table(sources: List[Dict[str, Any]], max_items: int = 40) -> str:
    """Deterministic table the writer must copy from (names/places/numbers/quotes exactly; converted times)."""
    c = corpus_for_sources(sources)
    names = list(dict.fromkeys(c.names))[:max_items]
    places = [sp[0] for sp in c.place_spellings.values()][:max_items]
    nums = list(dict.fromkeys(c.number_raws))[:max_items]
    quotes = list(dict.fromkeys(c.quotes))[:10]
    times = []
    for t in c.times:
        z = ZONE_GROUP.get(t["zone"] or "")
        if z:
            to = "ET" if z != "ET" else "NPT"
            times.append(f'{format_pair(t["h"], t["m"], z, c.dates[0], to)} [source: "{t["raw"]}"]')
        else:
            times.append(f'{t["raw"]} (no zone in the source; write it exactly so)')
    notes = date_checks_notes(c)
    rows = [("SOURCE DATE PROBLEMS (the source contradicts itself: do NOT write that weekday/date; say 'in its latest weekly report' "
             "or leave the date out; never write filler like 'on the cutoff day')", notes.get("issues", [])),
            ("SOURCE PUBLICATION DATES", notes["pub"]),
            ("RELATIVE DATES IN THE SOURCES, resolved by code (write the absolute date, never 'yesterday'/'today'/'on Monday')", notes["relative"]),
            ("DATE CONFLICTS between sources (say 'Reports differ on the date' or leave the date out)", notes["conflicts"]),
            ("NAMES (source spelling)", names), ("PLACES (source spelling)", places), ("NUMBERS", nums),
            ("MONEY (amount = currency + exact value; copy the source form and currency, never convert, round or add up amounts; 'over/about/nearly' only with a consistent qualifier)", money.facts_lines(c.money)),
            ("QUOTES (verbatim only)", [f'"{q}"' for q in quotes]), ("TIMES (converter output)", times)]
    return "\n".join(f"{k}: " + ("; ".join(v) if v else "none") for k, v in rows)


# ---- plain-English templates (reviewer flags for users' posts) --------------------------------------------------------

def plain_english(f: Dict[str, Any]) -> str:
    k, found, exp = f["kind"], f["found"], f.get("expected")
    if k == "name" and exp:
        return f'the name "{found}" looks different from the sources, which write "{exp}"; please check the spelling'
    if k == "place" and exp:
        return f'the place "{found}" is written "{exp}" in the sources; please check the spelling'
    if k == "relative_date":
        return f'"{found}" is a relative date; the source meant {exp}. Please write the date out'
    if k == "date_plausibility":
        return f'the date "{found}" does not fit the source date (too far in the future or too old)'
    if k == "date_conflict":
        return f'the sources disagree on the date "{found}"; please say that reports differ or leave the date out'
    if k == "weekday":
        return f'the weekday in "{found}" does not match the date (that date is a {exp}); please fix the weekday or the date'
    if k == "time" and exp:
        return f'the time "{found}" does not match the sources; the converted time should be {exp}'
    if k == "time":
        return f'the time "{found}" does not match any time in the sources'
    if k == "date":
        return f'the date "{found}" is wrong' + (f" (expected {exp})" if exp else "")
    if k == "money" and exp:
        return f'the amount "{found}" is written "{exp}" in the sources; please use the source form (found {f.get("amount")})'
    if k == "money_currency":
        return f'the amount "{found}" has the wrong currency: the source says {exp}'
    if k == "money_conversion":
        return f'the converted amount "{found}" is not in the sources' + (f" (expected {exp})" if exp else "; please remove the conversion or say where it comes from")
    if k == "money_sum":
        return f'the total "{found}" is not in the sources; please use a source figure'
    if k == "money":
        return f'the amount "{found}" is not in the sources (found {f.get("amount")})'
    if k == "number":
        return f'the number "{found}" is not in the sources'
    if k == "quote":
        return f'the quotation "{found[:60]}" does not match the sources word for word'
    return f.get("message", "a fact could not be verified")
