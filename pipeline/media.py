"""Stage 4: featured image (source og:image with credit), optional Pillow branded layout, upload via /media/upload."""
import io
import logging
from typing import Any, Dict, Optional

from PIL import Image, ImageDraw, ImageFont

from .source_gatherer import fetch_bytes

log = logging.getLogger(__name__)
BRAND_RGB = (0xFE, 0x52, 0x52)  # #fe5252
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MIN_WIDTH = 400
FORMATS = {"JPEG": ("image/jpeg", ".jpg"), "PNG": ("image/png", ".png"), "WEBP": ("image/webp", ".webp")}


def credit_line(source: Dict[str, Any]) -> str:
    return f"Image: © {source.get('publisher') or source['domain']}"


def validate_image(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    img.load()
    if img.format not in FORMATS:
        raise ValueError(f"unsupported image format {img.format}")
    if img.width < MIN_WIDTH:
        raise ValueError(f"image too small ({img.width}px)")
    return img


def branded_layout(img: Image.Image, credit: str) -> Image.Image:
    """Extend the canvas with a brand-colour frame and credit strip. The photo pixels are never modified."""
    img = img.convert("RGB")
    border = max(6, img.width // 100)
    strip = max(28, img.height // 14)
    canvas = Image.new("RGB", (img.width + 2 * border, img.height + border + strip), BRAND_RGB)
    canvas.paste(img, (border, border))
    draw = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.load_default(size=max(12, strip // 2))
    except TypeError:  # Pillow < 10.1
        font = ImageFont.load_default()
    draw.text((border + 6, border + img.height + strip // 4), credit, fill=(255, 255, 255), font=font)
    return canvas


def encode(img: Image.Image, fmt: str) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format=fmt, quality=88) if fmt in ("JPEG", "WEBP") else img.save(buf, format=fmt)
    return buf.getvalue()


def process_article(cfg: Dict[str, Any], article: Dict[str, Any], api=None, dry_run: bool = True,
                    fetch=fetch_bytes) -> Dict[str, Any]:
    topic = article["topic"]
    primary = topic["sources"][0]
    result: Dict[str, Any] = {"topic": topic["topic"], "imageKey": None, "image_credit": None,
                              "image_source_url": None, "youtubeLink": (topic.get("youtube") or {}).get("url")}
    if cfg["image_policy"] == "none":
        return result
    # first source (best tier first) that has an og:image
    src = next((s for s in topic["sources"] if s.get("image")), None)
    if not src:
        return result
    try:
        data, _ctype = fetch(src["image"], MAX_IMAGE_BYTES)
        img = validate_image(data)
        fmt = img.format
        if cfg["media_layout"] == "branded":
            img = branded_layout(img, credit_line(src))
            fmt = "JPEG"
            data = encode(img, fmt)
        ctype, ext = FORMATS[fmt]
        result.update(image_credit=credit_line(src), image_source_url=src["url"], image_url=src["image"],
                      content_type=ctype, bytes=len(data))
        if dry_run or api is None:
            result["upload"] = "skipped (dry run)"
        else:
            result["imageKey"] = api.upload_media(f"{primary['domain'].replace('.', '-')}{ext}", ctype, data)
    except Exception as e:  # image is optional; never fail the article for it
        log.warning("image skipped for %r: %s", topic["topic"], e)
        result["image_error"] = str(e)
    return result


def run(ctx, api=None) -> Dict[str, Any]:
    items = [process_article(ctx.cfg, a, api, ctx.dry_run) for a in ctx.read("write")["articles"]]
    out = {"items": items}
    ctx.write("media", out)
    return out
