"""Low-information image guard: blank / near-uniform images, tiny images, extreme aspect ratios (logos on white, solid colours, default share
images) never become a post image. Used by posters, handouts, collage inputs and single photos."""
from typing import Optional

from PIL import Image, ImageStat

MIN_STDDEV = 25.0        # greyscale standard deviation
MAX_UNIFORM = 0.70       # share of pixels within +-8 grey levels of the dominant level
MIN_SIDE = 200
MAX_ASPECT = 3.0


def low_information(img: Image.Image) -> Optional[str]:
    """Reason string when the image carries too little information to be a story image, else None."""
    w, h = img.size
    if min(w, h) < MIN_SIDE:
        return f"too small ({w}x{h})"
    if max(w / h, h / w) > MAX_ASPECT:
        return f"extreme aspect ratio ({w}x{h})"
    g = img.convert("L").resize((64, 64), Image.BILINEAR)
    sd = ImageStat.Stat(g).stddev[0]
    hist = g.histogram()
    best = max(sum(hist[max(0, i - 8):i + 9]) for i in range(256))
    uniform = best / (64 * 64)
    if uniform > MAX_UNIFORM:
        return f"mostly blank/uniform ({uniform:.0%} of the area)"
    if sd < MIN_STDDEV:
        return f"low contrast (std-dev {sd:.0f})"
    return None
