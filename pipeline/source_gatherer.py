"""Stage 2: allowlisted, trust-tiered source gathering with SSRF-guarded fetch and trafilatura extraction."""
import base64
import ipaddress
import json
import logging
import re
import socket
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import feedparser
import requests
from bs4 import BeautifulSoup

from . import image_relevance
from .common import (GNEWS, gnews_get, scaled_gnews_cap, strip_disclaimers, allow_key, allow_lookup, fetch_feed, host_of, is_google_news_host, redact_url,
                     registrable_domain)
from . import relevance, source_policy, syndication
from .config import category_limits
from .trend_scout import edition_params, google_news_rss_url, hl_for

log = logging.getLogger(__name__)
UA = "Mozilla/5.0 (compatible; PMSTNewsBot/1.0; +https://pmstusnepal.com)"
MAX_BYTES = 2_000_000
MIN_TEXT_CHARS = 300


class UnsafeURL(ValueError):
    pass


def assert_safe_url(url: str) -> None:
    """http/https only; every resolved address must be public (no private/loopback/link-local/etc)."""
    p = urlparse(url)
    if p.scheme not in ("http", "https"):
        raise UnsafeURL(f"scheme not allowed: {p.scheme!r}")
    host = p.hostname
    if not host:
        raise UnsafeURL("missing host")
    try:
        infos = socket.getaddrinfo(host, p.port or (443 if p.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise UnsafeURL(f"cannot resolve {host}: {e}")
    if not infos:
        raise UnsafeURL(f"no addresses for {host}")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or ip.is_reserved or ip.is_unspecified or not ip.is_global):
            raise UnsafeURL(f"address {ip} for {host} is not public")


FETCH_CFG: Dict[str, Any] = {"retries": 2, "backoff": (1.0, 3.0)}
FETCH_RETRIES: Dict[str, Any] = {"retries": 0, "recovered": 0, "gave_up": []}


def configure_fetch(cfg: Dict[str, Any]) -> None:
    FETCH_CFG["retries"] = min(3, max(0, int(cfg.get("fetch_max_retries", 2))))
    FETCH_CFG["backoff"] = tuple(min(10.0, max(0.0, float(x))) for x in (cfg.get("fetch_retry_backoff_s") or (1, 3))) or (1.0,)
    FETCH_RETRIES.update(retries=0, recovered=0, gave_up=[])


def retryable(e: BaseException) -> bool:
    """Transient: connection reset / TLS / timeout / truncated body / HTTP 429 and 5xx. Never other 4xx, never UnsafeURL."""
    if isinstance(e, UnsafeURL):
        return False
    if isinstance(e, requests.HTTPError):
        code = getattr(e.response, "status_code", 0) or 0
        return code == 429 or 500 <= code < 600
    return isinstance(e, (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError))


def fetch_html(url: str, timeout: int = 15, max_redirects: int = 5) -> Tuple[str, str]:
    """SSRF-guarded GET with up to FETCH_CFG['retries'] retries (backoff 1 s, 3 s) on transient errors. Every attempt goes
    through the full guarded fetch (each redirect hop re-checked). Retries are counted in FETCH_RETRIES."""
    tries = 0
    while True:
        try:
            out = _fetch_html_once(url, timeout, max_redirects)
            if tries:
                FETCH_RETRIES["recovered"] += 1
            return out
        except Exception as e:
            if not retryable(e) or tries >= int(FETCH_CFG["retries"]):
                if tries:
                    FETCH_RETRIES["gave_up"].append({"host": host_of(url), "tries": tries + 1, "error": type(e).__name__})
                raise
            back = FETCH_CFG["backoff"]
            delay = back[min(tries, len(back) - 1)]
            tries += 1
            FETCH_RETRIES["retries"] += 1
            log.info("transient fetch error for %s (%s); retry %d in %.0fs", host_of(url), type(e).__name__, tries, delay)
            time.sleep(delay)


def _fetch_html_once(url: str, timeout: int = 15, max_redirects: int = 5) -> Tuple[str, str]:
    """GET with manual redirect handling so each hop is SSRF-checked. Returns (final_url, text)."""
    cur = url
    for _ in range(max_redirects + 1):
        assert_safe_url(cur)
        r = requests.get(cur, headers={"User-Agent": UA}, timeout=timeout, allow_redirects=False, stream=True)
        try:
            if r.is_redirect or r.status_code in (301, 302, 303, 307, 308):
                cur = urljoin(cur, r.headers.get("Location", ""))
                continue
            r.raise_for_status()
            ctype = r.headers.get("Content-Type", "")
            if ctype and "html" not in ctype and "xml" not in ctype:
                raise ValueError(f"unsupported content-type {ctype}")
            raw = b""
            for chunk in r.iter_content(65536):
                raw += chunk
                if len(raw) > MAX_BYTES:
                    break
            r.encoding = r.encoding or "utf-8"
            return cur, raw.decode(r.encoding, errors="replace")
        finally:
            r.close()
    raise ValueError("too many redirects")


def fetch_bytes(url: str, max_bytes: int, timeout: int = 20, ua: str = UA) -> Tuple[bytes, str]:
    """SSRF-guarded binary fetch (images, JSON APIs). Returns (data, content_type). Always closes the response."""
    cur = url
    for _ in range(6):
        assert_safe_url(cur)
        r = requests.get(cur, headers={"User-Agent": ua}, timeout=timeout, allow_redirects=False, stream=True)
        try:
            if r.status_code in (301, 302, 303, 307, 308):
                cur = urljoin(cur, r.headers.get("Location", ""))
                continue
            r.raise_for_status()
            data = b""
            for chunk in r.iter_content(65536):
                data += chunk
                if len(data) > max_bytes:
                    raise ValueError("image too large")
            return data, r.headers.get("Content-Type", "").split(";")[0].strip().lower()
        finally:
            r.close()
    raise ValueError("too many redirects")


# ---- allowlist ---------------------------------------------------------------

def build_allowlist(cfg: Dict[str, Any]) -> Dict[str, int]:
    """Domain -> trust tier. SINGLE source of trust (owner decision 2026-12-06): campaign.yaml `source_allowlist`
    plus profile overrides, already merged into cfg. config/sources.json is for the legacy scraper only."""
    allow: Dict[str, int] = {}
    for d, tier in (cfg.get("source_allowlist") or {}).items():
        k = allow_key(d)
        if k:
            allow[k] = int(tier)
    return allow


def tier_for(url: str, allow: Dict[str, int], max_tier: int) -> Optional[int]:
    m = allow_lookup(url, allow)
    return m[1] if m is not None and m[1] <= max_tier else None


# ---- extraction ----------------------------------------------------------------

def cap_text(text: str, token_cap: int) -> str:
    limit = int(token_cap) * 4  # approx chars/4
    if len(text) <= limit:
        return text
    cut = text[:limit]
    idx = max(cut.rfind("\n"), cut.rfind(". "))
    return cut[: idx + 1] if idx > limit * 0.5 else cut


# ---- Google News link resolution -------------------------------------------------

def _decode_legacy(link: str) -> Optional[str]:
    """Old-style /articles/<base64 containing the URL> tokens (still seen for some publishers)."""
    m = re.search(r"/articles/([A-Za-z0-9_-]+)", link)
    if not m:
        return None
    try:
        tok = m.group(1)
        raw = base64.urlsafe_b64decode(tok + "=" * (-len(tok) % 4))
        found = re.search(rb"https?://[^\x00-\x20\"'<>]+", raw)
        return found.group(0).decode("utf-8", "ignore") if found else None
    except Exception:
        return None


class DecoderState:
    """Per-run rate limiting + failure bookkeeping for the Google News decoder (reasons only, never bodies)."""
    MIN_INTERVAL_S = 1.0
    MAX_CALLS = 40

    def __init__(self, max_calls: Optional[int] = None, min_interval: Optional[float] = None):
        self.max_calls = self.MAX_CALLS if max_calls is None else max_calls
        self.min_interval = self.MIN_INTERVAL_S if min_interval is None else min_interval
        self.calls = 0
        self.last = 0.0
        self.failures: Counter = Counter()

    def report(self) -> Dict[str, Any]:
        return {"calls": self.calls, "max_calls": self.max_calls, "failures": dict(self.failures)}


DECODER = DecoderState()


def reset_decoder(max_calls: Optional[int] = None, min_interval: Optional[float] = None) -> DecoderState:
    global DECODER
    DECODER = DecoderState(max_calls, min_interval)
    return DECODER


def _failure_reason(res: Any) -> str:
    """Short category for a decoder result/exception. Never includes response text."""
    if isinstance(res, BaseException):
        code = getattr(getattr(res, "response", None), "status_code", None)
        return f"http_{code}" if code else type(res).__name__
    if not isinstance(res, dict):
        return "unexpected_response_type"
    if res.get("success") or res.get("status"):
        return "no_url_in_response"
    m = re.search(r"\b([1-5]\d\d)\b", str(res.get("message", "")))
    return f"http_{m.group(1)}" if m else "decoder_reported_failure"


def _gnews_decode(link: str) -> Optional[str]:
    """The ONE place that calls the third-party decoder (googlenewsdecoder, pinned). It only talks to Google;
    the publisher URL it returns is still fetched through the SSRF-guarded fetch_html.
    googlenewsdecoder 0.2.x returns {"success": bool, "decoded_url"|"message"} (0.1.x used "status")."""
    st = DECODER
    if st.calls >= st.max_calls:
        st.failures["call_budget_exhausted"] += 1
        return None
    try:
        from googlenewsdecoder import gnewsdecoder
    except Exception as e:
        st.failures[_failure_reason(e)] += 1
        return None
    reason = "unknown"
    for attempt in range(2):  # retry once
        wait = st.min_interval - (time.monotonic() - st.last)
        if st.last and wait > 0:
            time.sleep(wait)
        st.calls += 1
        st.last = time.monotonic()
        try:
            res = gnewsdecoder(link, interval=1, timeout=10)
        except Exception as e:
            reason = _failure_reason(e)
            log.debug("googlenewsdecoder failed for %s: %s", redact_url(link), reason)
            continue
        if isinstance(res, dict) and (res.get("success") or res.get("status")) and res.get("decoded_url"):
            return str(res["decoded_url"])
        reason = _failure_reason(res)
    st.failures[reason] += 1
    return None


def decode_google_news_link(link: str) -> Optional[str]:
    """news.google.com wrapper -> publisher URL. Returns the link unchanged if it is not a Google wrapper,
    None if undecodable. Never returns another news.google.com URL."""
    if not is_google_news_host(link):
        return link
    for fn in (_decode_legacy, _gnews_decode):
        url = fn(link)
        if url and not is_google_news_host(url):
            return url
    return None


_NAME_RE = re.compile(r"[^a-z0-9ऀ-ॿ]+")


def norm_title(t: str) -> str:
    return _NAME_RE.sub("", (t or "").lower())


def strip_publisher_suffix(title: str, publisher: Optional[str] = None) -> str:
    """Google News titles look like 'Headline - Publisher'."""
    if publisher and title.endswith(f" - {publisher}"):
        return title[: -len(publisher) - 3]
    return title.rsplit(" - ", 1)[0] if " - " in title else title


def domain_from_source(source: Any, allow: Dict[str, int]) -> Tuple[Optional[str], bool]:
    """(allowlisted domain or None, had_source_info). Uses the RSS <source url=...> first, then the title."""
    if not source or not hasattr(source, "get"):
        return None, False
    href, title = source.get("href") or source.get("url") or "", source.get("title") or ""
    if href:
        return (host_of(href) if allow_lookup(href, allow) else None), True
    if title:
        t = norm_title(title)
        for d in allow:
            if d.startswith("*."):
                continue
            label = norm_title(registrable_domain(d).split(".")[0])
            if label and len(label) >= 4 and (label in t or (len(t) >= 4 and t in label)):
                return d, True
        return None, True
    return None, False


class PublisherIndex:
    """Fallback resolver: read the allowlisted publisher's own RSS / news sitemap once per run, match headlines."""
    PATHS = ("/feed", "/rss", "/rss.xml", "/feed.xml", "/news-sitemap.xml", "/sitemap-news.xml")

    def __init__(self, fetch=None):
        self._fetch = fetch or fetch_html
        self._cache: Dict[str, Dict[str, str]] = {}

    @staticmethod
    def parse(text: str) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for e in feedparser.parse(text).entries:
            if e.get("title") and e.get("link"):
                out[norm_title(e["title"])] = e["link"]
        if not out:  # Google-style news sitemap: <url><loc/><news:news><news:title/>
            for u in BeautifulSoup(text, "lxml-xml").find_all("url"):
                loc = u.find("loc")
                ttl = u.find("news:title") or u.find("title")
                if loc and ttl and loc.text.strip() and ttl.text.strip():
                    out[norm_title(ttl.text)] = loc.text.strip()
        return out

    def index(self, domain: str) -> Dict[str, str]:
        if domain not in self._cache:
            merged: Dict[str, str] = {}
            for host in (domain, "www." + domain):
                for path in self.PATHS:
                    try:
                        _, text = self._fetch(f"https://{host}{path}")
                        merged.update(self.parse(text))
                    except Exception as e:
                        log.debug("publisher feed %s%s unavailable: %s", host, path, e)
                if merged:
                    break
            self._cache[domain] = merged
        return self._cache[domain]

    def lookup(self, domain: str, title: str) -> Optional[str]:
        key = norm_title(title)
        if not key:
            return None
        idx = self.index(domain)
        if key in idx:
            return idx[key]
        if len(key) >= 20:  # tolerate truncated headlines
            for k, url in idx.items():
                if len(k) >= 20 and (k.startswith(key) or key.startswith(k)):
                    return url
        return None


def new_resolve_stats() -> Dict[str, int]:
    return {"considered": 0, "rejected_not_allowlisted": 0, "resolved_direct": 0, "resolved_decoder": 0,
            "resolved_publisher_feed": 0, "resolve_failed": 0, "skipped_non_article": 0, "topup_attempts": 0,
            "topup_successes": 0, "rejected_irrelevant": 0}


def non_article_patterns(cfg: Dict[str, Any]) -> list:
    return [re.compile(p, re.I) for p in (cfg.get("non_article_path_patterns") or [])]


def non_article_kind(url: str, pats: list) -> Optional[str]:
    """Matched page type ('video', 'gallery', ...) when the URL path is not a text article, else None."""
    path = urlparse(url).path
    for p in pats:
        m = p.search(path)
        if m:
            return (m.group(1) if m.groups() and m.group(1) else m.group(0)).strip("/") or "non-article"
    return None


def source_domain_label(source: Any) -> str:
    """Domain of an RSS <source> (href first, else its title) for reporting only."""
    if not source or not hasattr(source, "get"):
        return "(no source info)"
    href = source.get("href") or source.get("url") or ""
    return registrable_domain(href) if href else (source.get("title") or "(no source info)")


def resolve_entry(entry: Dict[str, Any], allow: Dict[str, int], max_tier: int, stats: Dict[str, int],
                  publisher_index: Optional[PublisherIndex] = None, decode=None,
                  rejected: Optional[Counter] = None, seen: Optional[list] = None, non_article: Optional[list] = None
                  ) -> Optional[Tuple[int, str, Optional[str]]]:
    """RSS entry -> (tier, real_url, publisher_name) or None. Cheap allowlist reject BEFORE any network call."""
    stats["considered"] += 1
    decode = decode or decode_google_news_link
    link = entry.get("link", "")
    src = entry.get("source") or {}
    src_title = src.get("title") if hasattr(src, "get") else None
    dom, had_info = domain_from_source(src, allow)
    label = source_domain_label(src)

    def note(result: str, tier: Any = None, **extra) -> None:
        if seen is not None:
            seen.append({"domain": label, "title": (entry.get("title") or "")[:120],
                         "tier": tier if tier is not None else "not_allowlisted", "result": result, **extra})

    if had_info and (dom is None or tier_for(dom, allow, max_tier) is None):
        stats["rejected_not_allowlisted"] += 1
        if rejected is not None:
            rejected[label] += 1
        note("rejected_not_allowlisted")
        return None
    real = decode(link)
    kind = "resolved_decoder" if is_google_news_host(link) else "resolved_direct"
    if not real and dom:
        real = (publisher_index or PublisherIndex()).lookup(dom, strip_publisher_suffix(entry.get("title", ""), src_title))
        kind = "resolved_publisher_feed"
    if not real:
        stats["resolve_failed"] += 1
        log.info("could not resolve %s", redact_url(link))
        note("resolve_failed", (allow_lookup(dom, allow) or (None, None))[1] if dom else None)
        return None
    tier = tier_for(real, allow, max_tier)
    if tier is None:
        stats["rejected_not_allowlisted"] += 1
        if rejected is not None:
            rejected[registrable_domain(real)] += 1
        note("rejected_not_allowlisted")
        return None
    page = non_article_kind(real, non_article) if non_article else None
    if page:   # a video/gallery/live/podcast/hub page has no article text: try the publisher's own article instead
        stats["skipped_non_article"] += 1
        alt = (publisher_index or PublisherIndex()).lookup(registrable_domain(real),
                                                           strip_publisher_suffix(entry.get("title", ""), src_title))
        if alt and not non_article_kind(alt, non_article) and tier_for(alt, allow, max_tier) is not None:
            real, kind = alt, "resolved_publisher_feed"
            tier = tier_for(real, allow, max_tier)
        else:
            note("skipped_non_article", tier, page=page, domain_real=registrable_domain(real))
            return None
    stats[kind] += 1
    note(kind, tier)
    return tier, real, src_title


def extract_images(url: str, html: str, soup=None) -> List[Dict[str, Any]]:
    """In-article <img> candidates [{src, alt, caption, w, h}] (max 8, tiny icons skipped)."""
    soup = soup or BeautifulSoup(html, "lxml")
    images = []
    root = soup.find("article") or soup.body or soup
    for im in root.find_all("img")[:30]:
        src = im.get("data-src") or im.get("src")
        if not src or src.startswith("data:"):
            continue
        try:
            w = int(str(im.get("width") or "0").strip("px") or 0)
        except ValueError:
            w = 0
        if 0 < w < 200:
            continue
        try:
            h = int(str(im.get("height") or "0").strip("px") or 0)
        except ValueError:
            h = 0
        fig = im.find_parent("figure")
        cap = fig.find("figcaption").get_text(" ", strip=True) if fig and fig.find("figcaption") else ""
        images.append({"src": urljoin(url, src), "alt": (im.get("alt") or "")[:200], "caption": cap[:200], "w": w, "h": h,
                       "title": (im.get("title") or "")[:200], "ctx": image_relevance.ctx_of(im, root)})
        if len(images) >= 8:
            break
    return images


def _yt_links(html: str) -> list:
    try:
        from .yt_link import extract_links
        return extract_links(html)
    except Exception:
        return []


def extract_source(url: str, html: str, token_cap: int) -> Optional[Dict[str, Any]]:
    import trafilatura
    text = trafilatura.extract(html, include_comments=False, include_tables=False, favor_precision=True)
    machine_translated = False
    if text:
        text, machine_translated = strip_disclaimers(text)   # site boilerplate never reaches the writer
    if not text or len(text) < MIN_TEXT_CHARS:
        return None
    meta = trafilatura.extract_metadata(html)
    soup = BeautifulSoup(html, "lxml")
    og = soup.find("meta", property="og:image") or soup.find("meta", attrs={"name": "twitter:image"}) or soup.find("meta", property="twitter:image")
    image = urljoin(url, og["content"]) if og and og.get("content") else None
    images = extract_images(url, html, soup)
    return {
        "url": url,
        "domain": registrable_domain(url),
        "title": (meta.title if meta and meta.title else (soup.title.string.strip() if soup.title and soup.title.string else "")),
        "publisher": (meta.sitename if meta and meta.sitename else None),
        "date": (meta.date if meta and meta.date else None),
        "author": (meta.author if meta and getattr(meta, "author", None) else None),
        "image": image,
        "images": images,
        "yt_links": _yt_links(html),
        "text": cap_text(text, token_cap),
        "machine_translated": machine_translated,
    }


def short_error(ex: BaseException) -> str:
    if isinstance(ex, requests.HTTPError):
        return f"HTTP {getattr(ex.response, 'status_code', '?')}"
    if isinstance(ex, requests.Timeout):
        return "timed out"
    if isinstance(ex, requests.ConnectionError):
        return "connection failed"
    if isinstance(ex, UnsafeURL):
        return "blocked by the safety guard"
    return type(ex).__name__


def topup_query(topic: Dict[str, Any], allow: Dict[str, int], max_domains: int = 12) -> str:
    """Headline restricted to allowlisted domains with site: operators (best tier first)."""
    doms = [d for d, _t in sorted(allow.items(), key=lambda kv: (kv[1], kv[0])) if not d.startswith("*.")][:max_domains]
    return f"{str(topic.get('topic') or topic.get('search_query'))} ({' OR '.join('site:' + d for d in doms)})"


def optional_corroboration_blocked(reserve: int) -> bool:
    """Optional Google News corroboration must never starve required lookups: skipped after any 429/cooldown in this run, and
    only done while the remaining budget exceeds the number of topics that may still need a required source."""
    st = GNEWS.stats.get(GNEWS.phase) or {}
    if GNEWS.stopped or GNEWS.cooldown or st.get("rate_limited", 0) > 0:
        return True
    return GNEWS.max is not None and (GNEWS.max - GNEWS.used) <= int(reserve)


def gather_topic(topic: Dict[str, Any], cfg: Dict[str, Any], allow: Dict[str, int],
                 fetch=fetch_html, news_search=None, stats: Optional[Dict[str, int]] = None,
                 publisher_index: Optional[PublisherIndex] = None, decode=None,
                 rejected: Optional[Counter] = None, seen: Optional[list] = None,
                 seed: Optional[List[Dict[str, Any]]] = None, diag: Optional[Dict[str, Any]] = None,
                 reserve: int = 0) -> Optional[Dict[str, Any]]:
    """Return topic with `sources` (>= min_sources independent domains) or None. `diag` (optional) receives plain facts
    about why a topic fell short (usable domains, non-article pages, fetch failures, top-up)."""
    cat = topic.get("category")
    base_allow = allow
    allow = {**allow, **source_policy.extra_allow(cfg, cat)}          # category-only lists (entertainment tier 3, sports official)
    editions = list(cfg.get("google_news_editions") or ["US:en"])
    if news_search is None:
        news_search = lambda q, h: search_editions(q, h, editions)  # noqa: E731
    stats = stats if stats is not None else new_resolve_stats()
    diag = diag if diag is not None else {}
    diag.update(fetch_failures=[], non_article=[], topup={"attempted": False, "added": 0}, usable=[], irrelevant=[])
    pats = non_article_patterns(cfg)
    max_tier = source_policy.max_tier_for(cfg, cat)
    seen = seen if seen is not None else []
    start = len(seen)

    def resolve(entries):
        out = []
        for e in entries:
            r = resolve_entry(e, allow, max_tier, stats, publisher_index, decode, rejected, seen, pats)
            if r:
                out.append(r)
        # host-level extras are widened above; the exact rule (path prefixes, tier lists per category) is enforced here
        out = [c for c in out if source_policy.evidence_tier(c[1], cfg, cat, base_allow) is not None]
        out.sort(key=lambda c: c[0])
        return out

    max_groups = int(cfg["max_sources_per_topic"])
    fetched = list(seed or [])   # brief links (already fetched, allowlisted) count like any other source
    domains = {registrable_domain(x["url"]) for x in fetched}
    groups = syndication.group_sources(fetched) if fetched else []

    def collect(cands, limit):
        nonlocal groups
        for tier, url, pub in cands:
            dom = registrable_domain(url)
            if dom in domains:
                continue
            try:
                final, html = fetch(url)
                if source_policy.evidence_tier(final, cfg, cat, base_allow) is None:
                    continue
                s = extract_source(final, html, int(cfg["source_token_cap"]))
            except Exception as ex:
                log.info("skip %s: %s", redact_url(url), ex)
                tries = next((g["tries"] for g in FETCH_RETRIES["gave_up"] if g["host"] == host_of(url)), 1)
                diag["fetch_failures"].append({"domain": dom, "error": short_error(ex), "tries": tries})
                continue
            if not s:
                diag["fetch_failures"].append({"domain": dom, "error": "no readable article text", "tries": 1})
                continue
            covers, why = relevance.source_covers_topic(topic, s, cfg)
            if not covers:   # e.g. a politics "Evening Briefing" for a film topic: never counts toward the source policy
                stats["rejected_irrelevant"] += 1
                diag["irrelevant"].append({"domain": dom, "title": str(s.get("title") or "")[:80], "why": why})
                log.info("source %s rejected as irrelevant: %s", dom, why)
                continue
            s["tier"] = tier
            s["publisher"] = s.get("publisher") or pub or dom
            fetched.append(s)
            domains.add(dom)
            groups = syndication.group_sources(fetched)
            if len(groups) >= max_groups or len(fetched) >= limit:
                break

    def independent():
        # independence = distinct syndication groups AND distinct registrable domains
        sources, kept_domains = [], set()
        for g in groups:
            k = dict(g["kept"])
            if k["domain"] in kept_domains:
                continue
            kept_domains.add(k["domain"])
            if g["wire"] and k["domain"] not in syndication.WIRE_DOMAINS.values() and len(g["members"]) > 1:
                k["via"] = g["wire"]
            sources.append(k)
        return sources[:max_groups]

    max_fetch = max_groups * 3   # wire copies are fetched too, so allow a few extra fetches
    sources = independent()
    need0, _r0 = source_policy.required(cfg, topic, sources)
    diag["google_news"] = "not needed: the discovery portals' own article(s) already meet the source policy"
    cands = []
    if not (sources and len(sources) >= need0):          # Google News only for topics that still lack sources
        diag["google_news"] = "searched"
        try:
            cands = resolve(news_search(topic["search_query"], int(cfg["recency_hours"])))
        except Exception as ex:
            if not fetched:
                raise
            diag["google_news"] = f"unavailable ({short_error(ex)}); relying on the discovery source(s)"
            cands = []
    collect(cands, max_fetch)
    sources = independent()
    need, rule = source_policy.required(cfg, topic, sources)
    if sources and len(sources) >= need and len(sources) < 2 and cfg.get("optional_corroboration", True) and not topic.get("brief")             and not optional_corroboration_blocked(reserve):
        # Flow v3: the required source(s) are in hand; Google News only OPTIONALLY adds a second source. Any failure (429, cooldown,
        # budget, no result) is recorded and never drops the topic.
        diag["corroboration"] = {"attempted": True, "added": 0}
        try:
            extra = resolve(news_search(topic["search_query"], int(cfg["recency_hours"])))
            before = len(sources)
            collect(extra, max_fetch)
            sources = independent()
            diag["corroboration"]["added"] = max(0, len(sources) - before)
        except Exception as ex:
            diag["corroboration"]["skipped"] = short_error(ex)
            log.info("optional corroboration skipped: %s", redact_url(str(ex)))
    if cfg.get("source_topup", True) and 1 <= len(sources) < need:
        # ONE extra search for the headline restricted to allowlisted domains (US + NP editions, same decoder budget)
        stats["topup_attempts"] += 1
        diag["topup"]["attempted"] = True
        try:
            extra = resolve(news_search(topup_query(topic, allow), int(cfg["recency_hours"])))
        except Exception as ex:
            log.info("source top-up search failed: %s", redact_url(str(ex)))
            extra = []
        before = len(sources)
        collect(extra, max_fetch + max_groups)
        sources = independent()
        need, rule = source_policy.required(cfg, topic, sources)
        diag["topup"]["added"] = max(0, len(sources) - before)
        if len(sources) > before:
            stats["topup_successes"] += 1
    mine = seen[start:]
    diag["usable"] = [x["domain"] for x in sources]
    diag["non_article"] = [{"domain": n.get("domain_real") or n["domain"], "page": n.get("page")}
                           for n in mine if n.get("result") == "skipped_non_article"]
    diag["not_allowlisted"] = sum(1 for n in mine if n.get("result") == "rejected_not_allowlisted")
    diag["policy"] = source_policy.applied(cfg, topic, sources)
    if len(sources) < need:
        return None
    return dict(topic, sources=sources, syndication_groups=syndication.describe(groups),
                independent_groups=len(sources), fetched_sources=len(fetched),
                machine_translated_sources=[x["url"] for x in sources if x.get("machine_translated")],
                source_policy_applied=source_policy.applied(cfg, topic, sources))


def brief_link_sources(b: Dict[str, Any], cfg: Dict[str, Any], allow, fetch=fetch_html, require_allowed=True):
    """Fetch the brief's links through the SSRF-guarded fetch. research: only allowlisted domains (<= max tier);
    original: any reachable link may support the notes. Unreachable links are skipped."""
    return fetch_link_sources(b["links"], cfg, allow, fetch, require_allowed)


def fetch_link_sources(urls, cfg: Dict[str, Any], allow, fetch=fetch_html, require_allowed=True):
    out = []
    for u in urls:
        tier = tier_for(u, allow, int(cfg["max_trust_tier"]))
        if require_allowed and tier is None:
            continue
        try:
            final, html = fetch(u)
            tier = tier_for(final, allow, int(cfg["max_trust_tier"]))
            if require_allowed and tier is None:
                continue
            s = extract_source(final, html, int(cfg["source_token_cap"]))
        except Exception as ex:
            log.info("brief link skipped %s: %s", redact_url(u), ex)
            continue
        if s:
            s["tier"] = tier if tier is not None else 9
            s["publisher"] = s.get("publisher") or registrable_domain(final)
            s["from_brief"] = True
            s["allowlisted"] = tier is not None and tier <= int(cfg["max_trust_tier"])
            s["url"] = u   # the owner's link, as given (footer + reviewer compare against it)
            out.append(s)
    return out


def mostly_devanagari(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return len(letters) >= 40 and sum(1 for c in letters if "ऀ" <= c <= "ॿ") / len(letters) > 0.5


def feed_matches(topic: Dict[str, Any], pool: List[Dict[str, Any]], cfg: Dict[str, Any], allow: Dict[str, int]) -> List[str]:
    """URLs of trusted-outlet feed items (discovery items + `source_feeds`) about the same story as `topic`: allowlisted for the topic's
    category, headline shares a named entity and >= 2 distinctive terms with the topic, or is a near-duplicate headline.
    Pure matching; the relevance gate runs again on the fetched article."""
    cat = topic.get("category")
    ents = set(relevance.entities(topic))
    terms = set(relevance.distinctive_terms(topic))
    out: List[tuple] = []
    for c in pool:
        u = c.get("url") or ""
        if not u or source_policy.evidence_tier(u, cfg, cat, allow) is None:
            continue
        text = str(c.get("text") or "")
        words = set(relevance.normalize(text).split())
        shared_e = ents & set(relevance.entities({"topic": text}))
        shared_t = terms & words
        sim = syndication.title_similarity(text, str(topic.get("topic") or ""))
        if (shared_e and len(shared_t) >= 2) or sim >= 0.5:
            out.append((-(len(shared_e) * 3 + len(shared_t)) - sim, u))
    out.sort(key=lambda x: x[0])
    return list(dict.fromkeys(u for _s, u in out))[:8]


def source_feed_items(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Items of the configured trusted-outlet feeds (one fetch per feed per run; failures are logged and skipped)."""
    from . import trend_scout
    items: List[Dict[str, Any]] = []
    for f in cfg.get("source_feeds") or []:
        try:
            items += trend_scout.discovery_rss(f, int(cfg["recency_hours"]), int(cfg.get("source_feed_max_items", 60)), None)["items"]
        except Exception as ex:
            log.warning("source feed %s failed: %s", redact_url(str(f.get("url"))), ex)
    return items


def discovery_seed(t: Dict[str, Any], cfg: Dict[str, Any], allow: Dict[str, int], fetch: Callable = fetch_html, limit: int = 5) -> List[Dict[str, Any]]:
    """The portals' OWN articles behind a discovery topic become source #1 (owner 2026-12-08): every discovery link whose host is trusted FOR THIS CATEGORY
    (base allowlist <= max tier, or the entertainment-tier portals / sports official bodies by their category lists) is fetched through the SSRF-guarded fetch,
    extracted and relevance-gated like any other source. Stops once the category's source policy is met, so no Google News search is needed."""
    cat = t.get("category")
    out: List[Dict[str, Any]] = []
    for u in list(t.get("discovery_links") or [])[:limit]:
        if source_policy.evidence_tier(u, cfg, cat, allow) is None:
            continue
        dom = registrable_domain(u)
        if any(registrable_domain(x["url"]) == dom for x in out):
            continue
        try:
            final, html = fetch(u)
            tier = source_policy.evidence_tier(final, cfg, cat, allow)
            if tier is None:
                continue
            s_ = extract_source(final, html, int(cfg["source_token_cap"]))
        except Exception as ex:
            log.info("discovery link skipped %s: %s", redact_url(u), ex)
            continue
        if not s_:
            continue
        covers, why = relevance.source_covers_topic(t, s_, cfg)
        if not covers and mostly_devanagari(str(s_.get("title") or "") + str(s_.get("text") or "")) and u in set(t.get("own_links") or t.get("discovery_links") or []):
            covers = True   # the scout built the (English) topic from THIS article's Nepali headline: Latin entities cannot appear in Devanagari text
        if not covers:
            log.info("discovery link %s rejected as irrelevant: %s", registrable_domain(final), why)
            continue
        s_.update(tier=tier, publisher=s_.get("publisher") or dom, from_discovery=True, url=u, domain=registrable_domain(final))
        out.append(s_)
        need, _r = source_policy.required(cfg, t, out)
        if len(out) >= need and len(out) >= 1:
            break
    return out


def match_discovery(topic: Dict[str, Any], cands: List[Dict[str, Any]], used: List[str]) -> Optional[str]:
    """ONE more discovery-feed item about the same story (another portal), for the second source of soft news before Google News is tried:
    a candidate whose headline shares a named entity with the topic or is a near-duplicate headline, on a host not used yet."""
    used_dom = {registrable_domain(u) for u in used}
    ents = set(relevance.entities(topic))
    for c in cands:
        u = c.get("url") or ""
        if not str(c.get("source", "")).startswith("discovery:") or not u or registrable_domain(u) in used_dom:
            continue
        text = str(c.get("text") or "")
        shared = ents & set(relevance.entities({"topic": text}))
        if shared or syndication.title_similarity(text, str(topic.get("topic") or "")) >= 0.5:
            return u
    return None


def gather_brief_topic(ctx, t, cfg, allow, stats, pindex, rejected, seen, fetch=fetch_html, news_search=None):
    from . import brief as briefmod
    b = briefmod.load_for_topic(ctx.root, t)
    if b["basis"] == "original":
        links = brief_link_sources(b, cfg, allow, fetch, require_allowed=False)
        # the owner's notes are the evidence; only ALLOWLISTED links count as extra evidence (and reach the footer);
        # other links are background context for the writer, never support
        ok = [x for x in links if x.pop("allowlisted", False)]
        bg = [{"url": x["url"], "publisher": x.get("publisher"), "text": x.get("text", "")[:2000]}
              for x in links if x not in ok]
        return dict(t, sources=[briefmod.notes_source(b)] + ok, brief_background=bg, syndication_groups=[],
                    independent_groups=1, fetched_sources=len(ok))
    seed = brief_link_sources(b, cfg, allow, fetch, require_allowed=True)
    g = gather_topic(t, cfg, allow, fetch=fetch, news_search=news_search, stats=stats, publisher_index=pindex,
                     rejected=rejected, seen=seen, seed=seed)
    if g is not None:
        g["brief_notes"] = b["details"]
    return g


def search_editions(query: str, hours: int, editions: list) -> list:
    """Google News RSS entries for every configured edition ('US:en', 'NP:en'), merged and de-duplicated by
    link (per-edition cap 25). One edition failing does not lose the others unless all fail."""
    out, seen_links, last_err = [], set(), None
    for ed in editions:
        gl, lang = edition_params(ed)
        try:
            entries = gnews_get(fetch_feed, google_news_rss_url(query, hours, hl_for(gl, lang), gl, f"{gl}:{lang}")).entries
        except Exception as e:
            last_err = e
            log.warning("news search edition %s failed: %s", ed, redact_url(str(e)))
            continue
        for e in entries[:25]:
            key = e.get("link") or e.get("title")
            if key not in seen_links:
                seen_links.add(key)
                out.append(e)
    if not out and last_err is not None:
        raise last_err
    return out


def run(ctx) -> Dict[str, Any]:
    cfg = ctx.cfg
    allow = build_allowlist(cfg)
    kept, dropped = [], []
    stats, pindex = new_resolve_stats(), PublisherIndex()
    errors = []
    rejected: Counter = Counter()
    candidate_sources: Dict[str, list] = {}
    reset_decoder()
    configure_fetch(cfg)
    n_req = sum(limits_.values()) if (limits_ := category_limits(cfg)) else int(cfg.get("max_articles_per_run", 3))
    GNEWS.begin("gather", scaled_gnews_cap(int(cfg.get("google_news_max_gather_queries", 40)), n_req, 4, 3.0))
    limits = category_limits(cfg)
    n_cat: Counter = Counter()
    scout_out = ctx.read("scout")
    scout_cands = list(scout_out.get("candidates") or [])
    feed_pool = [c for c in scout_cands if str(c.get("source", "")).startswith("discovery:")] + source_feed_items(cfg)
    for _ti, t in enumerate(scout_out["topics"]):
        if limits and n_cat[t.get("category")] >= limits.get(t.get("category"), 0) + 1:   # N + 1: one spare per category
            continue
        seen: list = []
        diag: Dict[str, Any] = {}
        candidate_sources[t.get("topic", "")] = seen
        try:
            if t.get("brief"):
                g = gather_brief_topic(ctx, t, cfg, allow, stats, pindex, rejected, seen)
            else:
                # a discovery link is evidence ONLY when its own domain is already allowlisted (then it is a normal source)
                own = list(t.get("discovery_links") or [])
                matched = [u for u in feed_matches(t, feed_pool, cfg, allow) if u not in own]
                # the scout's own links first, then trusted-outlet feed items about the same story (2nd independent source for hard news)
                seed = discovery_seed(dict(t, own_links=own, discovery_links=own + matched), cfg, allow, lambda u: fetch_html(u), 8)
                if seed and source_policy.required(cfg, t, seed)[0] > len(seed):   # e.g. soft news with only a tier-2 article: ONE more portal first
                    more = match_discovery(t, scout_cands, [x["url"] for x in seed])
                    if more:
                        seed += discovery_seed(dict(t, discovery_links=[more]), cfg, allow, lambda u: fetch_html(u), 1)
                g = gather_topic(t, cfg, allow, stats=stats, publisher_index=pindex, rejected=rejected, seen=seen, diag=diag,
                                 seed=seed or None, reserve=len(scout_out["topics"]) - _ti - 1)
        except Exception as e:  # e.g. Google News RSS unreachable: record and move on
            msg = f"{type(e).__name__}: {redact_url(str(e))}"
            diag.setdefault("google_news", "unavailable: " + msg)
            log.warning("gather failed for %r: %s", t.get("topic"), msg)
            errors.append({"topic": t.get("topic"), "error": msg})
            dropped.append({"topic": t["topic"], "reason": f"gather error: {msg}"})
            continue
        (kept if g else dropped).append(g or {"topic": t["topic"], "category": t.get("category"),
                                              "reason": "fewer than min_sources independent allowlisted sources", "detail": diag})
        if g:
            n_cat[t.get("category")] += 1
        if len(kept) >= int(cfg["max_articles_per_run"]) + (len(limits) if limits else 0):
            break
    log.info("link resolution: %s", stats)
    out = {"topics": kept, "dropped": dropped, "resolve_stats": stats, "fetch_errors": errors,
           "rejected_domains": dict(rejected.most_common(30)), "fetch_retries": dict(FETCH_RETRIES),
           "google_news": GNEWS.snapshot("gather"),
           "candidate_sources": candidate_sources, "decoder": DECODER.report(),
           "syndication_groups": {t["topic"]: t.get("syndication_groups", []) for t in kept},
           "syndication": {"topics": len(kept),
                           "groups_with_copies": sum(len(t.get("syndication_groups", [])) for t in kept),
                           "copies_collapsed": sum(len(g["members"]) - 1 for t in kept
                                                   for g in t.get("syndication_groups", []))}}
    ctx.write("gather", out)
    return out
