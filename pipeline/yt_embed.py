"""Official trailer / song embed for entertainment stories (owner decision 2026-12-08). Existing field: payload `youtubeLink`.

At most YT_MAX_CALLS search.list calls per run (the key is loaded by the pipeline's own credentials loader; never printed). Only an
OFFICIAL channel qualifies: the channel title carries the film/artist/producer name, or it is a film/music label channel whose video
title names the subject. Fan uploads, reactions, reviews, lyric re-uploads, covers, remixes and shorts are rejected. Recent only.
"""
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from . import relevance
from .core_facts import normalize

log = logging.getLogger(__name__)
YT_MAX_CALLS = 2
REJECT_TITLE = re.compile(r"react|review|lyric|lyrics|cover|fan[- ]?made|remix|mashup|slowed|reverb|status|shorts?|scene|dubbed|"
                          r"explained|breakdown|behind the|making of|compilation|full movie|full film|karaoke|whatsapp|tiktok|public talk", re.I)
WANT_TITLE = re.compile(r"official|trailer|teaser|music video|video song|\bsong\b|\bmv\b|full song|lyrical", re.I)
LABEL_CHANNEL = re.compile(r"official|films?|pictures|productions?|cinemas?|entertainment|music|records|studios?|movies?|originals", re.I)
SONG_WORDS = re.compile(r"\bsong\b|music video|single|album|\bmv\b|singer", re.I)
CALLS = {"n": 0}


def reset() -> None:
    CALLS["n"] = 0


def _search(api_key: str, params: Dict[str, Any]) -> Dict[str, Any]:
    from .trend_scout import _yt_get
    return _yt_get(api_key, "search", params)


def is_official(item: Dict[str, Any], topic: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> bool:
    sn = item.get("snippet") or {}
    title, chan = str(sn.get("title") or ""), str(sn.get("channelTitle") or "")
    if REJECT_TITLE.search(title) or not WANT_TITLE.search(title):
        return False
    ents = relevance.entities(topic)
    ttl, ch = " " + normalize(title) + " ", normalize(chan)
    names_subject = any(f" {e} " in ttl for e in ents) if ents else True
    chan_has_subject = any(w in ch.split() for e in ents for w in e.split() if len(w) >= 3)
    listed = {normalize(c) for c in (cfg.get("youtube_official_channels") or [])} if cfg else set()
    return names_subject and (chan_has_subject or ch in listed)   # a generic "... Movies Official" label channel is NOT enough


def find_official(api_key: Optional[str], cfg: Dict[str, Any], topic: Dict[str, Any], search: Optional[Callable] = None,
                  hard: bool = False, allow_release: bool = False) -> Optional[Dict[str, str]]:
    """-> {url, videoId, title, channel} or None. Entertainment only, never for hard news, <= YT_MAX_CALLS search calls per run."""
    if not api_key or hard or (topic.get("category") != "entertainment" and not allow_release) or not cfg.get("youtube_embed", True):
        return None
    search = search or _search
    ents = relevance.entities(topic)
    if not ents:
        return None
    subject = ents[0]
    kind = "official music video" if SONG_WORDS.search(f"{topic.get('topic', '')} {topic.get('search_query', '')}") else "official trailer"
    after = (datetime.now(timezone.utc) - timedelta(days=int(cfg.get("youtube_embed_days", 90)))).strftime("%Y-%m-%dT%H:%M:%SZ")
    for q in (f"{subject} {kind}",):
        if CALLS["n"] >= YT_MAX_CALLS:
            return None
        CALLS["n"] += 1
        try:
            res = search(api_key, {"part": "snippet", "type": "video", "q": q, "maxResults": 5, "publishedAfter": after,
                                   "videoEmbeddable": "true", "relevanceLanguage": "ne"})
        except Exception as e:
            log.info("youtube search failed: %s type=%s", type(e).__name__, "")
            return None
        for it in res.get("items", []):
            vid = (it.get("id") or {}).get("videoId")
            if vid and is_official(it, topic, cfg):
                sn = it["snippet"]
                return {"url": f"https://www.youtube.com/watch?v={vid}", "videoId": vid, "title": sn.get("title", ""),
                        "channel": sn.get("channelTitle", "")}
    return None
