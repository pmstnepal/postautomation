"""Re-image published / pending BOT posts with the NEW image chain (owner 2026-12-08 night): YouTube thumbnail for trailer / release topics, else the source article's
main image with "Photo: <photographer> / <publisher>", else Codex illustration / theme; rendered as the 1080x1080 square with the article's CURRENT title.

    python -m pipeline.reimage --target prod --ids <id,id> [--apply] [--include-pending] [--gallery]

Default = PREVIEW: nothing is uploaded or changed; the rendered PNG + chosen source + credit are saved to <image_review_dir>/<date>/<slug>/reimage-preview.png and a
table is printed. --apply: re-GET and compare the reviewHash, upload the previewed image, PUT {title, slug, content (footer credit updated when it can be rebuilt),
imageKey} - never the status - and re-GET to verify imageKey and status."""
import argparse
import json
import logging
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PIL import Image

from .llm import LLM
from . import image_relevance, codex_images, config as cfgmod, gallery as gallerymod, media, review, source_gatherer, source_images

log = logging.getLogger("pipeline.reimage")
ROOT = Path(__file__).resolve().parent.parent
EXIT_OK, EXIT_INPUT, EXIT_FAIL = 0, 2, 1


def load_history(root: Path) -> List[Dict[str, Any]]:
    try:
        return json.loads((root / "runs" / "content_history.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def history_for(hist: List[Dict[str, Any]], art: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for e in reversed(hist):
        if e.get("slug") == art.get("slug") or (e.get("article_id") and str(e.get("article_id")) == str(art.get("id"))):
            return e
    return None


def build_topic(cfg: Dict[str, Any], art: Dict[str, Any], rec: Optional[Dict[str, Any]], fetch_page: Callable) -> Dict[str, Any]:
    """Sources = the footer's source links (the pipeline record keeps no URLs), each fetched and extracted (images included)."""
    foot = review.parse_footer(art.get("content") or "")
    sources: List[Dict[str, Any]] = []
    for s in foot["sources"]:
        try:
            final, html = fetch_page(s["url"])
            ext = source_gatherer.extract_source(final, html, int(cfg["source_token_cap"]))
            if ext:
                sources.append(dict(ext, url=s["url"], publisher=ext.get("publisher") or s.get("label")))
        except Exception as e:
            log.info("source not loaded %s: %s", s["url"][:60], e)
    title = str(art.get("title") or "")
    return {"topic": title, "search_query": art.get("seoFocusKeyword") or title, "focus_keyword": art.get("seoFocusKeyword") or "",
            "category": art.get("category"), "topic_class": (rec or {}).get("topic_class"), "sources": sources}


def preview_one(cfg: Dict[str, Any], art: Dict[str, Any], topic: Dict[str, Any], fetch_bytes: Callable, fetch_page: Callable, yt_key: Optional[str],
                review_dir: Path, now: datetime) -> Dict[str, Any]:
    c = dict(cfg, codex_images_in_dry_run=bool(cfg.get("codex_images", True)))   # a preview may use the Codex fallback too (still no upload)
    folder = review_dir / now.strftime("%Y-%m-%d") / (art.get("slug") or "post")
    folder.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="reimage_"))
    try:
        article = {"topic": topic, "draft": {"title": art.get("title") or "", "html": review.plain_body(art.get("content") or "")}}
        item = media.process_article(c, article, None, True, fetch=fetch_bytes, out_dir=tmp, yt_key=yt_key, fetch_page=fetch_page)
        sq = next(tmp.glob("*-1080x1080.png"), None)
        if sq is None:
            raise RuntimeError(item.get("image_error") or "the image chain produced no image")
        png = folder / "reimage-preview.png"
        shutil.copy2(sq, png)
        shutil.copy2(sq, folder / "B-final.png")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    src = (item.get("image_source_url") or "")
    meta = {"id": art["id"], "slug": art.get("slug"), "origin": item.get("image_origin"), "credit": item.get("image_credit"), "source_url": src,
            "title": art.get("title"), "reviewHash": art.get("reviewHash"), "preview": str(png)}
    (folder / "reimage-preview.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return dict(meta, size=Image.open(png).size, status="preview", folder=str(folder))


def gallery_preview(cfg: Dict[str, Any], art: Dict[str, Any], topic: Dict[str, Any], fetch_bytes: Callable, review_dir: Path, now: datetime, llm: Any = None) -> Dict[str, Any]:
    """Optional gallery from the post's footer sources (their pages are fetched by build_topic): >= gallery_min_images good extra images, else none."""
    row = {"id": art["id"], "slug": art.get("slug"), "reviewHash": art.get("reviewHash"), "title": art.get("title")}
    if str(art.get("galleryImages") or "").strip() not in ("", "[]", "null"):
        return dict(row, status="skipped: the post already has a gallery", gallery_count=0)
    notes: List[str] = []
    feat = source_images.find(cfg, topic, fetch_bytes, media.MAX_FETCH_BYTES, notes)   # what the featured image normally is -> excluded
    found = gallerymod.find(cfg, topic, fetch_bytes, media.MAX_FETCH_BYTES, feat["image"] if feat else None, feat["image_url"] if feat else None,
                          llm=llm, story=image_relevance.story_text(str(art.get("title") or ""), str(art.get("excerpt") or "")))
    items = found["items"]
    if not items:
        return dict(row, status="no gallery: " + ("; ".join(found["skipped"][-1:]) or "no extra images"), gallery_count=0, skipped=found["skipped"])
    folder = review_dir / now.strftime("%Y-%m-%d") / (art.get("slug") or "post") / "gallery"
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for n, it in enumerate(items, 1):
        pth = folder / f"{n}.jpg"
        it["image"].convert("RGB").save(pth, "JPEG", quality=88)
        paths.append(str(pth))
    credits = [it["credit"] for it in items]
    (folder / "gallery-preview.json").write_text(json.dumps({"credits": credits, "paths": paths}, ensure_ascii=False, indent=1), encoding="utf-8")
    return dict(row, status="preview", gallery_count=len(items), credits=credits, paths=paths, skipped=found["skipped"], folder=str(folder))


def gallery_apply(cfg: Dict[str, Any], api: Any, art: Dict[str, Any], row: Dict[str, Any], media_cdn: Optional[str], fetch_bytes: Callable,
                  sleep: Callable) -> Dict[str, Any]:
    fresh = api.get_article_by_id(art["id"])
    if fresh.get("reviewHash") != art.get("reviewHash"):
        return dict(row, status="stopped: the article changed since the preview (reviewHash differs)")
    keys, credits = [], []
    for pth, cr in zip(row["paths"], row["credits"]):
        try:
            data, ctype, ext = media.prepare_upload(Image.open(pth).convert("RGB"), default_fmt="JPEG")
            key = media.raw_key_to_media_key(api.upload_media(f"pmst-gallery{ext}", ctype, data))
            if media.wait_until_ready(media_cdn, key, float(cfg["image_poll_interval_s"]), float(cfg["image_poll_timeout_s"]), fetch_bytes, sleep):
                keys.append(key)
                credits.append(cr)
        except Exception as e:
            log.info("gallery image skipped: %s", e)
    if len(keys) < int(gallerymod.setting(cfg, "gallery_min_images")):
        return dict(row, status="skipped: fewer than the minimum gallery images were ready (post unchanged)")
    content = fresh.get("content") or ""
    foot = review.parse_footer(content)
    text = gallerymod.credit_text(credits, foot.get("image_credit"))
    nc = review.set_footer_credit(content, foot.get("image_credit"), cfg.get("publisher_names"), gallery=text) if foot.get("present") else None
    if nc is None:
        return dict(row, status="skipped: footer cannot be rebuilt to credit the gallery (post unchanged)")
    api.put_article(art["id"], {"title": fresh.get("title"), "slug": fresh.get("slug"), "content": nc, "galleryImages": gallerymod.payload_value(keys)})   # never the status
    after = api.get_article_by_id(art["id"])
    if str(after.get("status")) != str(fresh.get("status")):
        return dict(row, status=f"FAILED: status changed {fresh.get('status')} -> {after.get('status')} (check the post)")
    if gallerymod.valid_keys(json.loads(after.get("galleryImages") or "[]")) != keys:
        return dict(row, status="FAILED: galleryImages after the PUT differs (the API ignored it?)")
    return dict(row, status="applied", gallery_count=len(keys))


def apply_one(cfg: Dict[str, Any], api: Any, art: Dict[str, Any], row: Dict[str, Any], media_cdn: Optional[str], fetch_bytes: Callable,
              sleep: Callable) -> Dict[str, Any]:
    fresh = api.get_article_by_id(art["id"])
    if fresh.get("reviewHash") != art.get("reviewHash"):
        return dict(row, status="stopped: the article changed since the preview (reviewHash differs)")
    img = Image.open(row["preview"]).convert("RGB")
    data, ctype, ext = media.prepare_upload(img, default_fmt="JPEG")
    raw = api.upload_media(f"pmst-reimage{ext}", ctype, data)
    key = media.raw_key_to_media_key(raw)
    if not media.wait_until_ready(media_cdn, key, float(cfg["image_poll_interval_s"]), float(cfg["image_poll_timeout_s"]), fetch_bytes, sleep):
        return dict(row, status="skipped: the CDN thumbnail is not ready (current image kept)")
    content = fresh.get("content") or ""
    nc = review.set_footer_credit(content, row.get("credit"), cfg.get("publisher_names")) if row.get("credit") else None
    body = {"title": fresh.get("title"), "slug": fresh.get("slug"), "content": nc if nc is not None else content, "imageKey": key}
    api.put_article(art["id"], body)                       # never the status
    after = api.get_article_by_id(art["id"])
    if str(after.get("imageKey")) != key:
        return dict(row, status="FAILED: imageKey after the PUT differs (the API ignored it?)")
    if str(after.get("status")) != str(fresh.get("status")):
        return dict(row, status=f"FAILED: status changed {fresh.get('status')} -> {after.get('status')} (check the post)")
    return dict(row, status="applied" + ("" if nc is not None else " (footer kept: could not be rebuilt)"), imageKey=key)


def reimage(cfg: Dict[str, Any], api: Any, ids: List[str], apply: bool = False, include_pending: bool = False, root: Path = ROOT,
            media_cdn: Optional[str] = None, fetch_bytes: Callable = source_gatherer.fetch_bytes, fetch_page: Callable = source_gatherer.fetch_html,
            yt_key: Optional[str] = None, review_dir: Optional[Path] = None, now: Optional[datetime] = None,
            sleep: Callable = lambda s: None, gallery: bool = False, llm: Any = None) -> List[Dict[str, Any]]:
    now = now or datetime.now()
    review_dir = review_dir or Path(cfg.get("image_review_dir") or codex_images.DEFAULT_REVIEW_DIR)
    hist = load_history(root)
    bots = cfg["review"].get("bot_author_ids")
    rows: List[Dict[str, Any]] = []
    codex_images.Budget.reset()
    for i in ids:
        row: Dict[str, Any] = {"id": i}
        try:
            art = api.get_article_by_id(i)
            row["slug"] = art.get("slug")
            ok_status = {"published"} | ({"pending"} if include_pending else set())
            if str(art.get("status")) not in ok_status:
                rows.append(dict(row, status=f"skipped: status {art.get('status')!r}"))
                continue
            if not review.is_bot(art, bots):
                rows.append(dict(row, status="skipped: not a bot post (users' posts are never edited)"))
                continue
            topic = build_topic(cfg, art, history_for(hist, art), fetch_page)
            if gallery:
                res = gallery_preview(cfg, art, topic, fetch_bytes, review_dir, now, llm)
                if apply and res.get("status") == "preview":
                    res = gallery_apply(cfg, api, art, res, media_cdn, fetch_bytes, sleep)
                rows.append(res)
                continue
            res = preview_one(cfg, art, topic, fetch_bytes, fetch_page, yt_key, review_dir, now)
            if apply:
                res = apply_one(cfg, api, art, res, media_cdn, fetch_bytes, sleep)
            rows.append(res)
        except Exception as e:
            rows.append(dict(row, status=f"FAILED: {type(e).__name__}: {str(e)[:120]}"))
    return rows


def table(rows: List[Dict[str, Any]]) -> str:
    out = ["id | slug | origin | credit | size | status"]
    for r in rows:
        if "gallery_count" in r:
            out.append(f"{r.get('id')} | {r.get('slug')} | gallery x{r['gallery_count']} | {'; '.join(r.get('credits') or [])} | - | {r.get('status')}")
            continue
        out.append(f"{r.get('id')} | {r.get('slug')} | {r.get('origin')} | {r.get('credit')} | {'x'.join(map(str, r['size'])) if r.get('size') else '-'} | {r.get('status')}")
    return "\n".join(out)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="pipeline.reimage")
    ap.add_argument("--target", choices=["local", "prod"], default="local")
    ap.add_argument("--ids", required=True, help="comma-separated article ids")
    ap.add_argument("--apply", action="store_true", help="upload and PUT (default: preview only)")
    ap.add_argument("--include-pending", action="store_true")
    ap.add_argument("--gallery", action="store_true", help="add an optional photo gallery from the post's sources (only when >= gallery_min_images good extra images exist)")
    ap.add_argument("--set", dest="sets", action="append", default=[], metavar="KEY=VALUE")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        cfg = cfgmod.load_config(None, cfgmod.parse_overrides(args.sets))
        t = cfgmod.api_target(cfg, args.target)
    except cfgmod.ConfigError as e:
        log.error("%s", e)
        return EXIT_INPUT
    ids = [i.strip() for i in args.ids.split(",") if i.strip()]
    if not ids:
        return EXIT_INPUT
    from .common import youtube_key
    api = review.build_reviewer_api(cfg, args.target)
    try:
        ykey = youtube_key()
    except Exception:
        ykey = None
    rows = reimage(cfg, api, ids, apply=args.apply, include_pending=args.include_pending, media_cdn=t.get("media_cdn"), yt_key=ykey, gallery=args.gallery,
                   llm=(LLM(cfg) if args.gallery else None))
    print(table(rows))
    return EXIT_FAIL if any(str(r.get("status", "")).startswith("FAILED") for r in rows) else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
