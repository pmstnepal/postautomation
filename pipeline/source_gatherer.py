"""Stage 2: allowlisted, trust-tiered source gathering with SSRF-guarded fetch and trafilatura extraction."""
import base64
import ipaddress
import json
import logging
import re
import socket
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urljoin, urlparse

import feedparser
import requests
from bs4 import BeautifulSoup

from .common import fetch_feed, is_google_news_host, redact_url, registrable_domain
from .trend_scout import google_news_rss_url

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


def fetch_html(url: str, timeout: int = 15, max_redirects: int = 5) -> Tuple[str, str]:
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

def build_allowlist(cfg: Dict[str, Any], sources_json: Optional[Path] = None) -> Dict[str, int]:
    allow: Dict[str, int] = {}
    path = sources_json or Path(__file__).resolve().parent.parent / "config" / "sources.json"
    if path.exists():
        for s in json.loads(path.read_text(encoding="utf-8")).get("news_sources", []):
            d = registrable_domain(s.get("base_url", ""))
            if d:
                allow[d] = int(s.get("trust_tier", 3))
    for d, tier in (cfg.get("source_allowlist") or {}).items():
        allow[registrable_domain(d)] = int(tier)
    return allow


def tier_for(url: str, allow: Dict[str, int], max_tier: int) -> Optional[int]:
    tier = allow.get(registrable_domain(url))
    return tier if tier is not None and tier <= max_tier else None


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


def _gnews_decode(link: str) -> Optional[str]:
    """The ONE place that calls the third-party decoder (googlenewsdecoder, pinned). It only talks to Google;
    the publisher URL it returns is still fetched through the SSRF-guarded fetch_html."""
    try:
        from googlenewsdecoder import gnewsdecoder
        res = gnewsdecoder(link, interval=1, timeout=10)
    except Exception as e:
        log.debug("googlenewsdecoder failed for %s: %s", redact_url(link), e)
        return None
    if isinstance(res, dict) and res.get("status") and res.get("decoded_url"):
        return str(res["decoded_url"])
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
        d = registrable_domain(href)
        return (d if d in allow else None), True
    if title:
        t = norm_title(title)
        for d in allow:
            label = norm_title(d.split(".")[0])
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
            "resolved_publisher_feed": 0, "resolve_failed": 0}


def resolve_entry(entry: Dict[str, Any], allow: Dict[str, int], max_tier: int, stats: Dict[str, int],
                  publisher_index: Optional[PublisherIndex] = None, decode=None
                  ) -> Optional[Tuple[int, str, Optional[str]]]:
    """RSS entry -> (tier, real_url, publisher_name) or None. Cheap allowlist reject BEFORE any network call."""
    stats["considered"] += 1
    decode = decode or decode_google_news_link
    link = entry.get("link", "")
    src = entry.get("source") or {}
    src_title = src.get("title") if hasattr(src, "get") else None
    dom, had_info = domain_from_source(src, allow)
    if had_info and (dom is None or allow.get(dom, 99) > max_tier):
        stats["rejected_not_allowlisted"] += 1
        return None
    real = decode(link)
    kind = "resolved_decoder" if is_google_news_host(link) else "resolved_direct"
    if not real and dom:
        real = (publisher_index or PublisherIndex()).lookup(dom, strip_publisher_suffix(entry.get("title", ""), src_title))
        kind = "resolved_publisher_feed"
    if not real:
        stats["resolve_failed"] += 1
        log.info("could not resolve %s", redact_url(link))
        return None
    tier = tier_for(real, allow, max_tier)
    if tier is None:
        stats["rejected_not_allowlisted"] += 1
        return None
    stats[kind] += 1
    return tier, real, src_title


def extract_source(url: str, html: str, token_cap: int) -> Optional[Dict[str, Any]]:
    import trafilatura
    text = trafilatura.extract(html, include_comments=False, include_tables=False, favor_precision=True)
    if not text or len(text) < MIN_TEXT_CHARS:
        return None
    meta = trafilatura.extract_metadata(html)
    soup = BeautifulSoup(html, "lxml")
    og = soup.find("meta", property="og:image")
    image = urljoin(url, og["content"]) if og and og.get("content") else None
    return {
        "url": url,
        "domain": registrable_domain(url),
        "title": (meta.title if meta and meta.title else (soup.title.string.strip() if soup.title and soup.title.string else "")),
        "publisher": (meta.sitename if meta and meta.sitename else None),
        "date": (meta.date if meta and meta.date else None),
        "image": image,
        "text": cap_text(text, token_cap),
    }


def gather_topic(topic: Dict[str, Any], cfg: Dict[str, Any], allow: Dict[str, int],
                 fetch=fetch_html, news_search=None, stats: Optional[Dict[str, int]] = None,
                 publisher_index: Optional[PublisherIndex] = None, decode=None) -> Optional[Dict[str, Any]]:
    """Return topic with `sources` (>= min_sources independent domains) or None."""
    news_search = news_search or (lambda q, h: fetch_feed(google_news_rss_url(q, h)).entries)
    stats = stats if stats is not None else new_resolve_stats()
    entries = news_search(topic["search_query"], int(cfg["recency_hours"]))
    cands = []
    for e in entries[:25]:
        r = resolve_entry(e, allow, int(cfg["max_trust_tier"]), stats, publisher_index, decode)
        if r:
            cands.append(r)
    cands.sort(key=lambda c: c[0])

    sources, domains = [], set()
    for tier, url, pub in cands:
        dom = registrable_domain(url)
        if dom in domains:
            continue
        try:
            final, html = fetch(url)
            if tier_for(final, allow, int(cfg["max_trust_tier"])) is None:
                continue
            s = extract_source(final, html, int(cfg["source_token_cap"]))
        except Exception as ex:
            log.info("skip %s: %s", redact_url(url), ex)
            continue
        if not s:
            continue
        s["tier"] = tier
        s["publisher"] = s.get("publisher") or pub or dom
        sources.append(s)
        domains.add(dom)
        if len(sources) >= int(cfg["max_sources_per_topic"]):
            break
    if len(domains) < int(cfg["min_sources"]):
        return None
    return dict(topic, sources=sources)


def run(ctx) -> Dict[str, Any]:
    cfg = ctx.cfg
    allow = build_allowlist(cfg)
    kept, dropped = [], []
    stats, pindex = new_resolve_stats(), PublisherIndex()
    errors = []
    for t in ctx.read("scout")["topics"]:
        try:
            g = gather_topic(t, cfg, allow, stats=stats, publisher_index=pindex)
        except Exception as e:  # e.g. Google News RSS unreachable: record and move on
            msg = f"{type(e).__name__}: {redact_url(str(e))}"
            log.warning("gather failed for %r: %s", t.get("topic"), msg)
            errors.append({"topic": t.get("topic"), "error": msg})
            dropped.append({"topic": t["topic"], "reason": f"gather error: {msg}"})
            continue
        (kept if g else dropped).append(g or {"topic": t["topic"], "reason": "fewer than min_sources independent allowlisted sources"})
        if len(kept) >= int(cfg["max_articles_per_run"]):
            break
    log.info("link resolution: %s", stats)
    out = {"topics": kept, "dropped": dropped, "resolve_stats": stats, "fetch_errors": errors}
    ctx.write("gather", out)
    return out
