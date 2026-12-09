"""Money (amount + currency) detection, normalisation and checks (owner rule 2026-12-09).

The model never converts, rounds or sums money. Every amount in a draft must equal a source amount (same currency, exact Decimal
value after normalisation), or be an explicitly qualified rounding of one ("over 13 crore" for 13,02,84,227), or a conversion
the source itself states, or one computed by code from a configured dated rate (`fx_rates` in campaign.yaml; empty = refused).
"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Iterable, List, Optional, Tuple

_DEV = str.maketrans("०१२३४५६७८९", "0123456789")

# marker -> currency code ("RUPEE" = generic rupee: NPR unless the source context is Indian). Small, configurable table.
CURRENCY_MARKERS: Dict[str, str] = {
    "Nepali rupees": "NPR", "Nepali rupee": "NPR", "Nepalese rupees": "NPR", "NPR": "NPR", "NRs.": "NPR", "NRs": "NPR", "ने.रु.": "NPR",
    "Indian rupees": "INR", "Indian rupee": "INR", "INR": "INR", "₹": "INR", "IRs.": "INR", "IRs": "INR",
    "Rs.": "RUPEE", "Rs": "RUPEE", "रु.": "RUPEE", "रु": "RUPEE", "रू": "RUPEE", "rupees": "RUPEE", "rupee": "RUPEE",
    "रुपैयाँ": "RUPEE", "रुपियाँ": "RUPEE", "रुपैया": "RUPEE",
    "US dollars": "USD", "US$": "USD", "USD": "USD", "$": "USD", "dollars": "USD", "dollar": "USD",
    "EUR": "EUR", "€": "EUR", "euros": "EUR", "euro": "EUR", "GBP": "GBP", "£": "GBP", "pounds sterling": "GBP",
    "AUD": "AUD", "CAD": "CAD", "JPY": "JPY", "yen": "JPY", "CNY": "CNY", "yuan": "CNY",
}
SCALES: Dict[str, Decimal] = {
    "thousand": Decimal(10) ** 3, "hajar": Decimal(10) ** 3, "हजार": Decimal(10) ** 3,
    "lakhs": Decimal(10) ** 5, "lakh": Decimal(10) ** 5, "lacs": Decimal(10) ** 5, "lac": Decimal(10) ** 5, "लाख": Decimal(10) ** 5,
    "crores": Decimal(10) ** 7, "crore": Decimal(10) ** 7, "करोड": Decimal(10) ** 7,
    "kharab": Decimal(10) ** 11, "kharba": Decimal(10) ** 11, "खर्ब": Decimal(10) ** 11,
    "arba": Decimal(10) ** 9, "arab": Decimal(10) ** 9, "अर्ब": Decimal(10) ** 9,
    "million": Decimal(10) ** 6, "mn": Decimal(10) ** 6, "billion": Decimal(10) ** 9, "bn": Decimal(10) ** 9,
    "trillion": Decimal(10) ** 12,
}
QUALIFIERS: Dict[str, str] = {   # word -> direction: floor (value is above the draft figure), ceil (below), near (either way)
    "more than": "floor", "at least": "floor", "exceeding": "floor", "over": "floor", "above": "floor",
    "nearly": "ceil", "almost": "ceil", "less than": "ceil", "under": "ceil", "just under": "ceil",
    "approximately": "near", "approx.": "near", "approx": "near", "roughly": "near", "around": "near", "about": "near",
    "close to": "near", "लगभग": "near", "करिब": "near",
}
NEAR_TOLERANCE = Decimal("0.05")      # "about Rs 1 million" for 1,025,230 only within +-5%
INDIAN_DOMAINS = ("timesofindia.indiatimes.com", "ndtv.com", "thehindu.com", "hindustantimes.com", "indianexpress.com",
                  "indiatoday.in", "news18.com", "livemint.com", "economictimes.indiatimes.com", "business-standard.com")

_NUM = r"\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_SC = "|".join(sorted(map(re.escape, SCALES), key=len, reverse=True))
_SC_RE = re.compile(r"\s*(" + _SC + r")(?![A-Za-z])", re.I)
_NUM_RE = re.compile(r"(?<![\w.,])(" + _NUM + r")")
_PIECE = re.compile(r"\s*(?:and\s+)?(" + _NUM + r")")
_MK = sorted(CURRENCY_MARKERS, key=len, reverse=True)
_PRE_RE = re.compile(r"(?<![A-Za-zऀ-ॿ])(" + "|".join(map(re.escape, _MK)) + r")\s*$", re.I)
_SUF_RE = re.compile(r"^\s*(" + "|".join(map(re.escape, _MK)) + r")(?![A-Za-zऀ-ॿ])", re.I)
_QUAL_RE = re.compile(r"(" + "|".join(sorted(map(re.escape, QUALIFIERS), key=len, reverse=True)) + r")\s*(?:a total of\s+)?$", re.I)
_MK_LOWER = {k.lower(): v for k, v in CURRENCY_MARKERS.items()}


def _dec(s: str) -> Optional[Decimal]:
    try:
        return Decimal(s.replace(",", ""))
    except InvalidOperation:
        return None


def is_indian_source(source: Dict[str, Any]) -> bool:
    dom = str(source.get("domain") or "").lower()
    if not dom:
        m = re.match(r"https?://([^/]+)", str(source.get("url") or ""))
        dom = (m.group(1) if m else "").lower()
    dom = dom[4:] if dom.startswith("www.") else dom
    return dom.endswith(".in") or any(dom == d or dom.endswith("." + d) for d in INDIAN_DOMAINS)


def _fmt_value(v: Decimal) -> str:
    return format(v.quantize(Decimal(1)) if v == v.to_integral() else v.normalize(), ",f")


def describe(currency: str, value: Decimal) -> str:
    return f"{currency} {_fmt_value(value)}"


def _unit(v: Decimal) -> Decimal:
    n = v.normalize()
    return Decimal(10) ** n.as_tuple().exponent if v else Decimal(1)


def extract(text: str, indian: bool = False) -> List[Dict[str, Any]]:
    """[{raw, start, end, currency, value (Decimal), generic, qualifier, direction, form}]. A number counts as money only when a
    currency marker sits right before or after it. 'Rs' = NPR, or INR when `indian` (source context)."""
    src = str(text or "")
    t = src.translate(_DEV)
    out: List[Dict[str, Any]] = []
    pos = 0
    for m in _NUM_RE.finditer(t):
        if m.start() < pos:
            continue
        total, end, last_scale = Decimal(0), m.end(), None
        first = _dec(m.group(1))
        if first is None:
            continue
        sm = _SC_RE.match(t, end)
        if sm:
            last_scale = SCALES[sm.group(1).lower()]
            total, end = first * last_scale, sm.end()
            while True:   # compound: "13 crore 2 lakh 84 thousand 227"
                pm = _PIECE.match(t, end)
                if not pm:
                    break
                pv = _dec(pm.group(1))
                s2 = _SC_RE.match(t, pm.end())
                if pv is None:
                    break
                if s2:
                    sc = SCALES[s2.group(1).lower()]
                    if sc >= last_scale:
                        break
                    total, end, last_scale = total + pv * sc, s2.end(), sc
                else:
                    nxt = t[pm.end():pm.end() + 1]
                    if (nxt.isalpha() and not _SUF_RE.match(t[pm.end():])) or pv >= last_scale:
                        break
                    total, end, last_scale = total + pv, pm.end(), Decimal(1)
                    break
        else:
            total = first
        pre, suf = _PRE_RE.search(t[:m.start()]), _SUF_RE.match(t[end:])
        marker = pre or suf
        if not marker:
            continue
        code = _MK_LOWER[marker.group(1).lower()]
        generic = code == "RUPEE"
        if generic:
            code = "INR" if indian else "NPR"
        start, stop = (pre.start(1) if pre else m.start()), (end if pre else end + suf.end())
        qm = _QUAL_RE.search(t[max(0, start - 30):start])
        qual = qm.group(1).lower() if qm else None
        out.append({"raw": src[start:stop].strip(), "start": start, "end": stop, "currency": code, "value": total, "generic": generic,
                    "qualifier": qual, "direction": QUALIFIERS.get(qual) if qual else None, "form": _form(src[m.start():end])})
        pos = stop
    return out


def _form(amount_part: str) -> str:
    return re.sub(r"[\s]+", " ", amount_part.translate(_DEV).strip().lower())


def blank_spans(text: str, mentions: Iterable[Dict[str, Any]]) -> str:
    """text with every money mention replaced by spaces (so its digits are not re-checked as plain numbers)."""
    t = str(text or "")
    for m in sorted(mentions, key=lambda x: x["start"], reverse=True):
        t = t[:m["start"]] + " " + t[m["end"]:]
    return t


def extract_sources(sources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for s in sources:
        for m in extract(f"{s.get('text', '')} {s.get('title', '')}", is_indian_source(s)):
            out.append(dict(m, source=str(s.get("domain") or s.get("url") or s.get("publisher") or "")))
    return out


def _approx_ok(d: Decimal, direction: str, src: Decimal) -> bool:
    u = _unit(d)
    if direction == "floor":
        return d <= src < d + u
    if direction == "ceil":
        return d - u < src <= d
    return abs(d - src) <= u / 2 and (src == 0 or abs(d - src) / src <= NEAR_TOLERANCE)


def fx_find(fx_rates: Iterable[Dict[str, Any]], frm: str, to: str) -> Optional[Dict[str, Any]]:
    for r in fx_rates or []:
        a, b, rate = str(r.get("from", "")).upper(), str(r.get("to", "")).upper(), _dec(str(r.get("rate", "")))
        if not rate or not r.get("date") or not r.get("source"):
            continue   # a rate without date and source is unusable
        if (a, b) == (frm, to):
            return {"rate": rate, "date": str(r["date"]), "source": str(r["source"])}
        if (a, b) == (to, frm):
            return {"rate": Decimal(1) / rate, "date": str(r["date"]), "source": str(r["source"])}
    return None


def convert(value: Decimal, frm: str, to: str, fx_rates: Iterable[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Code-computed conversion from a configured dated rate -> {value, rate, date, label} (None = no rate configured)."""
    fx = fx_find(fx_rates, frm, to)
    if not fx:
        return None
    v = (value * fx["rate"]).quantize(Decimal(1))
    return {"value": v, "rate": fx["rate"], "date": fx["date"],
            "label": f"converted at the {fx['source']} rate of {fx['date']}"}


def _date_forms(iso: str) -> List[str]:
    out = [iso]
    try:
        d = date.fromisoformat(iso)
        out += [f"{d.strftime('%B')} {d.day}, {d.year}", f"{d.day} {d.strftime('%B')} {d.year}", f"{d.strftime('%B')} {d.day} {d.year}"]
    except ValueError:
        pass
    return out


def _sentence_of(text: str, mention: Dict[str, Any]) -> str:
    a = max(text.rfind(c, 0, mention["start"]) for c in ".!?\n") + 1
    ends = [i for i in (text.find(c, mention["end"]) for c in ".!?\n") if i >= 0]
    return text[a:min(ends) + 1 if ends else len(text)]


def _subset_sum(target: Decimal, values: List[Decimal]) -> bool:
    vals = sorted(set(values))[:8]
    for mask in range(1, 1 << len(vals)):
        pick = [vals[i] for i in range(len(vals)) if mask >> i & 1]
        if len(pick) >= 2 and sum(pick) == target:
            return True
    return False


def check_text(text: str, where: str, sources_money: List[Dict[str, Any]], fx_rates: Iterable[Dict[str, Any]] = ()) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """-> (findings, mentions). Finding kinds: money (wrong value / pure format difference), money_currency, money_conversion,
    money_sum. severity 'variant' (+expected) = same value and currency in another notation: safe to rewrite to the source form."""
    mentions = extract(text)
    findings: List[Dict[str, Any]] = []

    def add(kind, sev, m, expected, msg, extra=None):
        findings.append(dict({"kind": kind, "severity": sev, "where": where, "found": m["raw"], "expected": expected, "message": msg,
                              "amount": describe(m["currency"], m["value"])}, **(extra or {})))

    def matches(m, pool):
        out = [s for s in pool if s["value"] == m["value"]]
        if not out and m["direction"]:
            out = [s for s in pool if _approx_ok(m["value"], m["direction"], s["value"])]
        return out

    resolved = [m for m in mentions if matches(m, [s for s in sources_money if s["currency"] == m["currency"]])]
    for m in mentions:
        same = [s for s in sources_money if s["currency"] == m["currency"]]
        hit = matches(m, same)
        if hit:
            exact = [s for s in hit if s["value"] == m["value"]]
            if exact and not m["direction"] and m["form"] not in {s["form"] for s in exact}:
                ex = exact[0]
                add("money", "variant", m, ex["raw"], f"amount {m['raw']!r} in {where} is written {ex['raw']!r} in the source "
                    f"(same value, {m['currency']})")
            continue
        other = [s for s in sources_money if s["currency"] != m["currency"] and matches(m, [s])]
        if other:
            o = other[0]
            add("money_currency", "refuse", m, describe(o["currency"], m["value"]),
                f"amount {m['raw']!r} in {where} is {m['currency']} but the source gives {describe(o['currency'], o['value'])}"
                + (" (Rs in an Indian source = INR)" if o.get("generic") and o["currency"] == "INR" else ""),
                {"source_currency": o["currency"], "currency_basis": "indian source" if o.get("generic") and o["currency"] == "INR" else "source marker"})
            continue
        sent = _sentence_of(text, m)
        anchors = [a for a in resolved if a is not m and a["currency"] != m["currency"] and a["start"] >= 0 and _sentence_of(text, a) == sent]
        if anchors:   # a conversion of a sourced amount
            a = anchors[0]
            conv = convert(a["value"], a["currency"], m["currency"], fx_rates)
            if not conv:
                add("money_conversion", "refuse", m, None, f"{m['raw']!r} in {where} looks like a conversion of {a['raw']!r}; the source "
                    f"does not state it and no dated exchange rate is configured (fx_rates)")
                continue
            tol = max(conv["value"] * Decimal("0.005"), _unit(m["value"]) / 2)
            if abs(conv["value"] - m["value"]) > tol:
                add("money_conversion", "refuse", m, describe(m["currency"], conv["value"]),
                    f"{m['raw']!r} in {where} is not {a['raw']!r} at the configured rate ({conv['label']}: {describe(m['currency'], conv['value'])})")
                continue
            if not any(f in sent for f in _date_forms(conv["date"])):
                add("money_conversion", "refuse", m, f"{m['raw']} ({conv['label']})",
                    f"conversion {m['raw']!r} in {where} must be labelled with the rate date ({conv['label']})")
            continue
        if _subset_sum(m["value"], [s["value"] for s in same]):
            add("money_sum", "refuse", m, None, f"total {m['raw']!r} in {where} is a sum of source amounts, not a source figure "
                f"(no model arithmetic)")
        else:
            add("money", "refuse", m, None, f"amount {m['raw']!r} in {where} is not in the sources"
                + (f" (a qualified rounding of a source amount is allowed: over/about/nearly)" if m["direction"] is None and same else ""))
    return findings, mentions


def facts_lines(sources_money: List[Dict[str, Any]], limit: int = 20) -> List[str]:
    seen, out = set(), []
    for s in sources_money:
        key = (s["currency"], s["value"])
        if key in seen:
            continue
        seen.add(key)
        out.append(f"{s['raw']} = {describe(s['currency'], s['value'])}" + (" [Rs in an Indian source = INR]" if s.get("generic") and s["currency"] == "INR" else ""))
    return out[:limit]


def summary(findings: List[Dict[str, Any]], sources_money: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Recorded in verify.json / summary.json / review.json as `money_checks`."""
    return {"source_amounts": [{"raw": s["raw"], "currency": s["currency"], "value": str(s["value"]), "source": s.get("source", "")}
                               for s in sources_money][:30],
            "findings": [{k: f.get(k) for k in ("kind", "severity", "where", "found", "expected", "amount", "status", "message")}
                         for f in findings if str(f.get("kind", "")).startswith("money")]}


def is_money(f: Dict[str, Any]) -> bool:
    return str(f.get("kind", "")).startswith("money")
