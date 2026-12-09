"""Build-time only: download Lucide icons (ISC licence) and pre-rasterise them to white-on-transparent PNGs in assets/icons/.
Needs `pip install resvg_py` (NOT a runtime dependency: the committed PNGs are what the pipeline uses). Run: python tools/build_icons.py"""
import io
import sys
import urllib.request
from pathlib import Path

import resvg_py
from PIL import Image

OUT = Path(__file__).resolve().parent.parent / "assets" / "icons"
BASE = "https://raw.githubusercontent.com/lucide-icons/lucide/main/"
NAMES = ["clapperboard", "film", "ticket", "popcorn", "clapperboard", "mic", "guitar", "headphones", "microphone", "trophy", "medal",
         "goal", "timer", "volleyball", "flag", "target", "chart-no-axes-column", "mountain", "mountain-snow", "landmark", "house", "map-pin", "map",
         "users", "handshake", "heart-handshake", "lamp", "drum", "flower-2", "flower", "party-popper", "sparkles", "chart-line", "coins", "trending-up",
         "banknote", "newspaper", "mic-vocal", "disc-3", "calendar-days", "globe", "plane", "graduation-cap", "church", "castle", "house", "sun", "wheat",
         "stethoscope", "leaf", "radio", "tv", "camera", "star", "award", "swords", "dribbble", "bike", "tent", "hand-heart", "utensils", "shopping-bag"]


def get(path):
    import time
    for i in range(5):
        try:
            return urllib.request.urlopen(urllib.request.Request(BASE + path, headers={"User-Agent": "pmst-build"}), timeout=30).read()
        except Exception:
            if i == 4:
                raise
            time.sleep(2)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    if not (OUT / "LICENSE-lucide.txt").exists():
        (OUT / "LICENSE-lucide.txt").write_bytes(get("LICENSE"))
    ok = []
    for n in dict.fromkeys(sys.argv[1:] or NAMES):
        try:
            svg = get(f"icons/{n}.svg").decode().replace("currentColor", "#ffffff").replace('width="24"', 'width="512"').replace('height="24"', 'height="512"')
            png = bytes(resvg_py.svg_to_bytes(svg_string=svg))
            Image.open(io.BytesIO(png)).convert("RGBA").save(OUT / f"{n}.png")
            ok.append(n)
        except Exception as e:
            print("skip", n, str(e)[:60])
    print("built", len(ok), ok)


if __name__ == "__main__":
    main()
