"""Layered campaign config: campaign.yaml -> profile -> PMST_<KEY> env -> --set k=v."""
import copy
import json
import logging
import os
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

log = logging.getLogger(__name__)

# Only tuning keys may come from PMST_<KEY> env vars. Safety settings (dry_run, api.*, approval_mode, image_ok_domains,
# image_policy, state_file, models, prices, ...) are CLI/yaml only: dry_run=false and --target prod come from the CLI.
ENV_OVERRIDABLE = frozenset({"target_audience", "focus_target", "regions", "languages", "categories",
                             "include_keywords", "exclude_keywords", "recency_hours", "max_articles_per_run",
                             "max_candidates", "token_budget_usd_per_run", "freshness_window_days"})

BASE_DIR = Path(__file__).resolve().parent.parent


class ConfigError(ValueError):
    pass


def _coerce(value: str) -> Any:
    try:
        return yaml.safe_load(value)
    except yaml.YAMLError:
        return value


def deep_merge(base: Dict[str, Any], over: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _load_yaml(path: Path) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a mapping")
    return data


def _check_keys(defaults: Dict[str, Any], layer: Dict[str, Any], origin: str) -> None:
    unknown = [k for k in layer if k not in defaults]
    if unknown:
        raise ConfigError(f"Unknown config key(s) in {origin}: {unknown}")


def parse_overrides(pairs: Optional[List[str]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise ConfigError(f"--set expects key=value, got {pair!r}")
        key, val = pair.split("=", 1)
        out[key.strip()] = _coerce(val)
    return out


# Dict keys under which brand-new sub-keys are legitimate (everything else must already exist in campaign.yaml).
_OPEN_DICTS = {"prices", "source_allowlist", "publisher_names"}

LIST_KEYS = {"image_chain", "youtube_official_channels", "non_article_path_patterns", "regions", "languages", "categories", "include_keywords", "exclude_keywords", "image_ok_domains",
             "review.site_categories", "review.never_auto_categories", "review.never_auto_terms",
             "review.bot_author_ids"}
INT_KEYS = {"gallery_min_images", "gallery_max_images", "gallery_min_width", "gallery_max_fetches_per_post", "codex_timeout_s", "codex_max_posts_per_run", "youtube_embed_days", "fetch_max_retries", "image_poll_timeout_s", "image_poll_interval_s","max_trust_tier", "recency_hours", "min_sources", "max_sources_per_topic", "source_token_cap",
            "max_articles_per_run", "per_category", "max_candidates", "freshness_window_days", "youtube.max_searches", "youtube.max_results",
            "review.lookback_hours", "review.max_articles", "review.max_publish_per_day", "review.min_age_minutes", "review.min_age_minutes_human", "review.advisory_history_max",
            "review.corroboration_recency_hours"}
FLOAT_KEYS = {"scout_min_category_fit", "token_budget_usd_per_run", "auto_publish_threshold", "freshness_prefilter_threshold",
              "review.shingle_overlap_max", "review.human_min_claim_coverage", "review.max_removed_fraction"}
BOOL_KEYS = {"gallery_enabled", "codex_images", "codex_images_in_dry_run", "promo_images", "handout_images", "theme_graphics", "openverse", "youtube_embed", "auto_review_after_post", "source_topup", "dry_run", "allow_follow_ups", "youtube.enabled"}
DATE_KEYS = {"experiment_start", "experiment_end"}


def _set_path(cfg: Dict[str, Any], dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    cur = cfg
    for i, p in enumerate(parts[:-1]):
        if not isinstance(cur.get(p), dict):
            raise ConfigError(f"Unknown config key: {dotted}")
        cur = cur[p]
    last = parts[-1]
    if last not in cur and not (len(parts) > 1 and parts[0] in _OPEN_DICTS):
        raise ConfigError(f"Unknown config key: {dotted}")
    cur[last] = value


def _to_list(key: str, v: Any) -> List[str]:
    if isinstance(v, str):
        items = [x.strip() for x in v.split(",")]
    elif isinstance(v, (list, tuple)):
        items = [str(x).strip() for x in v]
    else:
        raise ConfigError(f"{key} must be a list or comma-separated string, got {v!r}")
    return [x for x in items if x]


def _to_int(key: str, v: Any) -> int:
    if isinstance(v, bool):
        raise ConfigError(f"{key} must be an integer, got {v!r}")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ConfigError(f"{key} must be an integer, got {v!r}")
    if f != int(f):
        raise ConfigError(f"{key} must be a whole number, got {v!r}")
    return int(f)


def _to_float(key: str, v: Any) -> float:
    if isinstance(v, bool):
        raise ConfigError(f"{key} must be a number, got {v!r}")
    try:
        return float(v)
    except (TypeError, ValueError):
        raise ConfigError(f"{key} must be a number, got {v!r}")


def _to_bool(key: str, v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.strip().lower() in ("true", "1", "yes", "on"):
        return True
    if isinstance(v, str) and v.strip().lower() in ("false", "0", "no", "off"):
        return False
    if v in (0, 1) and not isinstance(v, str):
        return bool(v)
    raise ConfigError(f"{key} must be true/false, got {v!r}")


def _to_date(key: str, v: Any) -> Optional[str]:
    if v in (None, ""):
        return None
    try:
        return date.fromisoformat(str(v)).isoformat()
    except ValueError:
        raise ConfigError(f"{key} must be an ISO date (YYYY-MM-DD), got {v!r}")


def normalize(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Type-coerce known keys in place (comma strings -> lists, numeric/bool strings) with clear errors."""
    def fix(container: Dict[str, Any], key: str, dotted: str) -> None:
        if key not in container or (container[key] is None and dotted == "per_category"):
            return
        if dotted in LIST_KEYS:
            container[key] = _to_list(dotted, container[key])
        elif dotted in INT_KEYS:
            container[key] = _to_int(dotted, container[key])
        elif dotted in FLOAT_KEYS:
            container[key] = _to_float(dotted, container[key])
        elif dotted in BOOL_KEYS:
            container[key] = _to_bool(dotted, container[key])
        elif dotted in DATE_KEYS:
            container[key] = _to_date(dotted, container[key])

    for k in LIST_KEYS | INT_KEYS | FLOAT_KEYS | BOOL_KEYS | DATE_KEYS:
        if "." in k:
            parent, child = k.split(".")
            if isinstance(cfg.get(parent), dict):
                fix(cfg[parent], child, k)
        else:
            try:
                fix(cfg, k, k)
            except (ConfigError, ValueError, OverflowError):
                if not (k.startswith(("image_", "codex_")) or k in
                        ("promo_images", "handout_images", "theme_graphics", "openverse")):
                    raise
                cfg.setdefault("_image_config_notes", []).append(f"image: invalid {k}; image selection disabled")
                cfg["image_policy"] = "none"
    return cfg


def validate(cfg: Dict[str, Any]) -> None:
    if cfg["approval_mode"] not in ("manual", "auto"):
        raise ConfigError("approval_mode must be 'manual' or 'auto'")
    if cfg["image_policy"] not in ("licensed_or_card", "none"):
        cfg.setdefault("_image_config_notes", []).append("image: invalid image_policy; image selection disabled")
        cfg["image_policy"] = "none"
    if cfg["media_layout"] not in ("none", "branded"):
        cfg.setdefault("_image_config_notes", []).append("image: invalid media_layout; using the default layout")
        cfg["media_layout"] = "none"
    langs = cfg["languages"]
    if not isinstance(langs, list) or not langs or any(l not in ("en", "ne") for l in langs):
        raise ConfigError("languages must be a non-empty list of 'en'/'ne'")
    if int(cfg["min_sources"]) < 1:
        raise ConfigError("min_sources must be >= 1")


def category_limits(cfg: Dict[str, Any]) -> Optional[Dict[str, int]]:
    """{category: max posts} when the run was asked for per-category counts (or the legacy per_category), else None."""
    cc = cfg.get("category_counts")
    if isinstance(cc, dict) and cc:
        return {str(k): int(v) for k, v in cc.items()}
    if cfg.get("per_category"):
        return {c: int(cfg["per_category"]) for c in cfg["categories"]}
    return None


def api_target(cfg: Dict[str, Any], name: str) -> Dict[str, Any]:
    """The non-secret API settings for --target <name> (local|prod); ConfigError when absent or incomplete."""
    t = (cfg.get("api") or {}).get(name)
    if not isinstance(t, dict):
        raise ConfigError(f"api target {name!r} is not defined in config (api.local / api.prod)")
    miss = [k for k in ("base_url", "cognito_pool_id", "cognito_client_id", "region") if not t.get(k)]
    if miss:
        raise ConfigError(f"api.{name} is missing {miss}")
    return t


def load_config(
    profile: Optional[str] = None,
    overrides: Optional[Dict[str, Any]] = None,
    env: Optional[Dict[str, str]] = None,
    base_dir: Path = BASE_DIR,
) -> Dict[str, Any]:
    env = os.environ if env is None else env
    base_dir = Path(base_dir)
    defaults = _load_yaml(base_dir / "config" / "campaign.yaml")
    cfg = copy.deepcopy(defaults)

    if profile:
        ppath = base_dir / "profiles" / f"{profile}.yaml"
        if not ppath.exists():
            raise ConfigError(f"Profile not found: {ppath}")
        layer = _load_yaml(ppath)
        _check_keys(defaults, layer, f"profile {profile}")
        cfg = deep_merge(cfg, layer)

    for key in defaults:
        ev = env.get("PMST_" + key.upper())
        if ev in (None, ""):
            continue
        if key not in ENV_OVERRIDABLE:
            log.warning("ignoring env PMST_%s: %r is not env-overridable (safety setting; use the CLI --set)",
                        key.upper(), key)
            continue
        cfg[key] = _coerce(ev)

    for key, val in (overrides or {}).items():
        _set_path(cfg, key, val)

    normalize(cfg)
    validate(cfg)
    return cfg


def write_resolved(cfg: Dict[str, Any], run_dir: Path, profile: Optional[str], overrides: Optional[Dict[str, Any]]) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / "config.json"
    doc = {
        "_meta": {
            "profile": profile,
            "overrides": overrides or {},
            "resolved_at": datetime.now(timezone.utc).isoformat(),
        },
        "config": cfg,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2, ensure_ascii=False, default=str)
    return path
