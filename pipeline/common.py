"""Shared helpers: run context (stage files), hashing, domains."""
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple
from urllib.parse import urlparse, urlsplit, urlunsplit, parse_qsl, urlencode

TRACKING_PARAMS = {"fbclid", "gclid", "ref", "ocid", "cmpid"}


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_url(url: str) -> str:
    """Lower-case host, drop fragment, tracking params and trailing slash; sort query."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    netloc = host + (f":{parts.port}" if parts.port and parts.port not in (80, 443) else "")
    query = sorted(
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS
    )
    path = parts.path.rstrip("/") or "/"
    scheme = "https" if parts.scheme in ("http", "https") else parts.scheme
    return urlunsplit((scheme, netloc, path, urlencode(query), ""))


def external_id(primary_url: str) -> str:
    return sha256_hex(canonical_url(primary_url))


# Small multi-label public-suffix list (covers the regions this pipeline reads). Not a full PSL on purpose:
# keeps the runtime offline and dependency-free.
MULTI_LABEL_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk", "com.au", "net.au", "org.au", "gov.au", "edu.au",
    "co.nz", "org.nz", "co.in", "net.in", "org.in", "gov.in", "com.np", "org.np", "gov.np", "edu.np",
    "net.np", "com.pk", "com.bd", "com.sg", "com.hk", "co.jp", "or.jp", "co.kr", "com.cn", "com.br",
    "co.za", "com.mx", "com.tr", "com.my", "com.ph", "com.lk",
}


def registrable_domain(url_or_host: str) -> str:
    host = urlparse(url_or_host).hostname if "//" in url_or_host else url_or_host
    host = (host or "").lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    labels = host.split(".")
    if len(labels) >= 3 and ".".join(labels[-2:]) in MULTI_LABEL_SUFFIXES:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:]) if len(labels) >= 2 else host


def host_of(url_or_host: str) -> str:
    """Lower-cased hostname without a leading www. and without trailing dots."""
    host = urlparse(url_or_host).hostname if "//" in url_or_host else (url_or_host or "").split("/")[0].split(":")[0]
    host = (host or "").lower().strip(".")
    return host[4:] if host.startswith("www.") else host


def allow_key(entry: str) -> str:
    """Normalise an allowlist entry. '*.gov.np' stays a suffix rule; a bare registrable domain stays as is;
    an explicit subdomain entry ('english.onlinekhabar.com') is kept as that host (NOT collapsed)."""
    e = (entry or "").strip().lower()
    if e.startswith("*."):
        return "*." + host_of(e[2:])
    return host_of(e)


def allow_lookup(url_or_host: str, allow: Dict[str, int]) -> Optional[Tuple[str, int]]:
    """Most specific allowlist match for a URL/host -> (matched_key, tier), or None.
    - 'example.com'      matches example.com and any subdomain of it (label boundary).
    - 'a.example.com'    matches only a.example.com (and its subdomains), never example.com itself.
    - '*.gov.np'         matches any host ending in '.gov.np' (label boundary; gov.np itself and evilgov.np do not).
    A host can only match via exact/label-boundary suffix comparison on the parsed hostname."""
    host = host_of(url_or_host)
    if not host:
        return None
    best: Optional[Tuple[str, int]] = None
    for key, tier in allow.items():
        if key.startswith("*."):
            suffix = key[2:]
            ok = host.endswith("." + suffix) and len(host) > len(suffix) + 1
        else:
            ok = host == key or host.endswith("." + key)
        if ok and (best is None or len(key) > len(best[0])):
            best = (key, tier)
    return best


def is_google_news_host(url_or_host: str) -> bool:
    """Exact host match (not substring), so notnews.google.com.evil.example never qualifies."""
    host = urlparse(url_or_host).hostname if "//" in url_or_host else url_or_host
    return (host or "").lower().strip(".") == "news.google.com"


_SECRET_RE = re.compile(r"(?i)(?<![A-Za-z_])(key|api_key|apikey|token|access_token|client_secret)=([^&\s'\"]+)")


def redact_url(text: str) -> str:
    """Mask secret-looking query params (key=, token=, ...) in a URL or any text (e.g. exception messages)."""
    return _SECRET_RE.sub(lambda m: f"{m.group(1)}=REDACTED", str(text))


def safe_float(value: Any, default: float = 0.0) -> float:
    try:
        f = float(value)
        return f if f == f and f not in (float("inf"), float("-inf")) else default
    except (TypeError, ValueError):
        return default


def safe_int(value: Any, default: int = -1) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# ---- secrets from owner-only KEY=VALUE files (never from the repo, never logged) -------------------

log = logging.getLogger(__name__)
PMST_DIR = Path.home() / ".pmst"   # owner-only credential folder (outside the repo)


class CredentialsError(RuntimeError):
    """Credentials file missing/unreadable/incomplete. Messages carry the PATH and key NAMES only, never values."""


def read_env_file(path, required: Iterable[str] = ()) -> Dict[str, str]:
    """Parse a KEY=VALUE file (UTF-8, blank and # lines ignored, split on the first '='). Fails closed."""
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise CredentialsError(f"credentials file not found: {p}") from None
    except (OSError, UnicodeDecodeError):
        # `from None`: a decode error message can embed file bytes
        raise CredentialsError(f"credentials file unreadable (permissions or not UTF-8): {p}") from None
    values: Dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        values[k.strip()] = v
    missing = [k for k in required if not values.get(k)]
    if missing:
        raise CredentialsError(f"credentials file {p} is missing key(s): {missing}")
    return values


def secret_path(env_var: str, filename: str, env=None) -> Path:
    env = os.environ if env is None else env
    override = env.get(env_var)
    if not override:
        return PMST_DIR / filename
    p = Path(override).expanduser().resolve()
    repo = Path(__file__).resolve().parent.parent
    if p == repo or repo in p.parents:
        raise CredentialsError(f"{env_var} points inside the repository ({p}); credential files must live outside it")
    log.warning("%s override in use; resolved path: %s", env_var, p)
    return p


def poster_credentials(env=None) -> Tuple[Path, str, str]:
    """(path, username, password) for the newsdesk poster bot (role user; server forces pending)."""
    path = secret_path("PMST_POSTER_CREDENTIALS_FILE", "newsdesk.env", env)
    v = read_env_file(path, ("COGNITO_USERNAME", "COGNITO_PASSWORD"))
    return path, v["COGNITO_USERNAME"], v["COGNITO_PASSWORD"]


def reviewer_credentials(env=None) -> Tuple[Path, str, str]:
    """(path, username, password) for the reviewer bot (moderator). Loader only; the reviewer is Phase 2."""
    path = secret_path("PMST_REVIEWER_CREDENTIALS_FILE", "reviewbot.env", env)
    v = read_env_file(path, ("COGNITO_USERNAME", "COGNITO_PASSWORD"))
    return path, v["COGNITO_USERNAME"], v["COGNITO_PASSWORD"]


def anthropic_key(env=None) -> str:
    """ANTHROPIC_API_KEY env var (dev override) else the PMST_ANTHROPIC_KEY_FILE file. Fails closed."""
    env = os.environ if env is None else env
    if env.get("ANTHROPIC_API_KEY"):
        return env["ANTHROPIC_API_KEY"]
    return read_env_file(secret_path("PMST_ANTHROPIC_KEY_FILE", "anthropic.env", env), ("ANTHROPIC_API_KEY",))["ANTHROPIC_API_KEY"]


def youtube_key(env=None) -> Optional[str]:
    """YOUTUBE_API_KEY env var (dev override) else the PMST_YOUTUBE_KEY_FILE file. Optional: a missing file means
    None (YouTube sources are skipped). A present-but-broken file still raises."""
    env = os.environ if env is None else env
    if env.get("YOUTUBE_API_KEY"):
        return env["YOUTUBE_API_KEY"]
    path = secret_path("PMST_YOUTUBE_KEY_FILE", "youtube.env", env)
    try:
        return read_env_file(path, ("YOUTUBE_API_KEY",))["YOUTUBE_API_KEY"]
    except CredentialsError:
        if not path.exists():
            log.info("YouTube key file not found (%s); skipping YouTube sources", path)
            return None
        raise


def http_get(url: str, timeout: int = 20, **kw):
    """requests.get with a timeout; raises on HTTP errors."""
    import requests
    r = requests.get(url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0 (compatible; PMSTNewsBot/1.0)"}, **kw)
    r.raise_for_status()
    return r


def fetch_feed(url: str, timeout: int = 20):
    """feedparser over a timed requests fetch. Raises on network/HTTP failure (callers log redact_url(url))."""
    import feedparser
    return feedparser.parse(http_get(url, timeout).content)


def has_never_term(text: str, term: str) -> bool:
    """Never-auto matcher shared by the pipeline and the reviewer. English: case-insensitive match on word STARTS (stems:
    'kill' hits killed/killing). Devanagari: whole word with common Nepali postpositions/plural."""
    import unicodedata
    dev = "ऀ-ॿ"
    suffix = "(?:हरू(?:ले|को|मा|लाई)?|ले|को|का|की|मा|लाई|बाट|देखि|नै|हरु)?"
    text = unicodedata.normalize("NFC", text or "")
    term = unicodedata.normalize("NFC", term)
    if re.search(f"[{dev}]", term):
        return re.search(f"(?<![\\w{dev}])" + re.escape(term) + suffix + f"(?![\\w{dev}])", text) is not None
    return re.search(r"(?<!\w)" + re.escape(term), text, re.I) is not None


DISCLAIMER_RE = re.compile(
    r"(?:automatically|machine|auto)[- ]?translated|translated\s+(?:automatically\s+)?by\s+(?:ai|a machine|machine|google)|"
    r"may contain\s+(?:some\s+)?(?:inaccuracies|language errors|errors)|language errors|ai[- ]generated translation|"
    r"(?:news|report|article|story)\s+(?:has been|was)\s+(?:automatically\s+)?translated", re.I)


def strip_disclaimers(text: str):
    """Drop site boilerplate sentences ("This news has been automatically translated by AI", "may contain some inaccuracies")
    from extracted source text. -> (clean text, found)."""
    found, out_lines = False, []
    for line in str(text or "").split("\n"):
        keep = []
        for sent in re.split(r"(?<=[.!?])\s+", line):
            if DISCLAIMER_RE.search(sent):
                found = True
            else:
                keep.append(sent)
        out_lines.append(" ".join(keep))
    return "\n".join(out_lines).strip(), found


class GoogleNewsBudget(RuntimeError):
    """The per-phase Google News request budget is used up."""


class GoogleNewsLimiter:
    """ONE polite client for every Google News request of a run (scout + gather share it): minimum interval between requests,
    one back-off retry on HTTP 429 (Retry-After respected, capped), a per-phase request budget, and counters for the summary.
    Defaults are inert (interval 0, no budget) so plain library/test calls are unaffected; the pipeline configures it."""

    def __init__(self):
        self.min_interval, self.retry_cap, self.retry_default = 0.0, 10.0, 4.0
        self.sleep, self.clock = time.sleep, time.monotonic
        self.last, self.max, self.used, self.phase = 0.0, None, 0, "adhoc"
        self.stopped = False        # the FIRST HTTP 429 of a run stops every further Google News call (discovery feeds carry on)
        self.stats: Dict[str, Dict[str, int]] = {}
        self.state_path = None      # runs/google_news_state.json: the last 429 survives across runs (cooldown)
        self.cooldown: Dict[str, Any] = {}

    def _save_429(self) -> None:
        if not self.state_path:
            return
        try:
            import json
            from datetime import datetime, timezone
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps({"last_429": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")
        except Exception as ex:   # never let bookkeeping break a run
            log.warning("could not write the Google News state: %s", ex)

    def configure(self, cfg: Dict[str, Any], state_path=None) -> None:
        self.min_interval = max(0.0, min(30.0, float(cfg.get("google_news_min_interval_s", 1.5))))
        self.retry_cap = max(0.0, min(60.0, float(cfg.get("google_news_retry_after_cap_s", 10))))
        self.stats = {}
        self.last = 0.0
        self.stopped = False
        self.state_path, self.cooldown = state_path, {}
        minutes = float(cfg.get("google_news_cooldown_minutes", 180) or 0)
        if state_path and minutes > 0:
            try:
                import json
                from datetime import datetime, timezone
                last = datetime.fromisoformat(json.loads(state_path.read_text(encoding="utf-8"))["last_429"])
                age = (datetime.now(timezone.utc) - last).total_seconds() / 60
                if 0 <= age < minutes:
                    self.stopped = True
                    self.cooldown = {"active": True, "last_429": last.isoformat(), "minutes_since": round(age, 1),
                                     "cooldown_minutes": minutes, "note": "Google News skipped: it answered HTTP 429 recently"}
            except Exception:
                pass

    def begin(self, phase: str, max_queries: Optional[int]) -> None:
        self.phase, self.max, self.used = phase, (None if max_queries is None else max(0, int(max_queries))), 0
        self.stats.setdefault(phase, {"requests": 0, "rate_limited": 0, "retried": 0, "over_cap_skipped": 0})

    def snapshot(self, phase: str) -> Dict[str, Any]:
        d = dict(self.stats.get(phase) or {"requests": 0, "rate_limited": 0, "retried": 0, "over_cap_skipped": 0})
        if self.cooldown:
            d["cooldown"] = dict(self.cooldown)
        return d

    def _st(self) -> Dict[str, int]:
        return self.stats.setdefault(self.phase, {"requests": 0, "rate_limited": 0, "retried": 0, "over_cap_skipped": 0})

    def _wait(self) -> None:
        gap = self.min_interval - (self.clock() - self.last)
        if self.last and gap > 0:
            self.sleep(gap)
        self.last = self.clock()

    def get(self, fetch, url: str):
        import requests
        st = self._st()
        if self.stopped:
            st["over_cap_skipped"] += 1
            raise GoogleNewsBudget("Google News stopped for this run after the first HTTP 429 (relying on the discovery feeds)")
        if self.max is not None and self.used >= self.max:
            st["over_cap_skipped"] += 1
            raise GoogleNewsBudget(f"Google News request budget ({self.max}) used up for this phase")
        self._wait()
        self.used += 1
        st["requests"] += 1
        try:
            return fetch(url)
        except requests.HTTPError as e:
            if getattr(e.response, "status_code", None) != 429:
                raise
            st["rate_limited"] += 1
            self.stopped = True
            st["stopped_after_429"] = 1
            self._save_429()
            ra = (getattr(e.response, "headers", None) or {}).get("Retry-After", "")
            wait = min(self.retry_cap, float(ra)) if str(ra).strip().isdigit() else self.retry_default
            st["retried"] += 1
            self.sleep(max(0.0, min(wait, self.retry_cap)))
            self.last = self.clock()
            st["requests"] += 1
            try:
                return fetch(url)
            except requests.HTTPError as e2:
                if getattr(e2.response, "status_code", None) == 429:
                    st["rate_limited"] += 1
                raise


GNEWS = GoogleNewsLimiter()


def gnews_get(fetch, url: str):
    return GNEWS.get(fetch, url)


def prompt_tag() -> str:
    """Per-run random delimiter tag name, e.g. 'src_ab12cd'."""
    import secrets
    return "src_" + secrets.token_hex(3)


def escape_text(text: Any) -> str:
    """Neutralise <, >, \" in untrusted text so it cannot close/forge delimiter tags or attributes."""
    return str(text if text is not None else "").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


class RunContext:
    def __init__(self, run_id: str, cfg: Dict[str, Any], root: Path, llm=None, dry_run: Optional[bool] = None):
        self.run_id = run_id
        self.cfg = cfg
        self.root = Path(root)
        self.run_dir = self.root / "runs" / run_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.llm = llm
        self.dry_run = cfg["dry_run"] if dry_run is None else dry_run

    def stage_path(self, stage: str) -> Path:
        return self.run_dir / f"{stage}.json"

    def has(self, stage: str) -> bool:
        return self.stage_path(stage).exists()

    def read(self, stage: str) -> Any:
        with open(self.stage_path(stage), "r", encoding="utf-8") as f:
            return json.load(f)

    def write(self, stage: str, data: Any) -> None:
        tmp = self.stage_path(stage).with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False, default=str)
        os.replace(tmp, self.stage_path(stage))


def scaled_gnews_cap(base: int, requested_posts: int, floor: int, per_sqrt: float) -> int:
    """Per-run Google News cap that grows SUB-linearly with the number of requested posts (never above the configured cap)."""
    import math
    return max(1, min(int(base), int(floor + math.ceil(per_sqrt * math.sqrt(max(1, int(requested_posts)))))))
