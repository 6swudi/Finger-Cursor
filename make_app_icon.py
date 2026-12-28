# -*- coding: utf-8 -*-
"""Render the 指·标 app icon from the same cartoon hand as the HUD.

Outputs (next to this file):
    app_icon.png   256x256 RGBA, used by the tray icon
    zhibiao.ico    multi-size (16/24/32/48/64/128/256), used by shortcuts

Run after editing the hand poses in hud_overlay.py:
    ..\\.py312-embed\\python.exe make_app_icon.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from PIL import Image, ImageDraw  # noqa: E402

import hud_overlay as ho  # noqa: E402

BG = (255, 214, 90, 255)   # warm yellow tile
HAND = "hand_open"         # open palm, same pose as the "move cursor" HUD icon
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)


def render(size: int = 1024) -> Image.Image:
    """Yellow rounded square + cream cartoon hand (drawn at 4x then downscaled)."""
    n = size * 4
    tile = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    ImageDraw.Draw(tile).rounded_rectangle([0, 0, n - 1, n - 1], int(n * 0.22), fill=BG)
    hand = ho.draw_hand_icon(HAND, int(n * 0.68))
    tile.alpha_composite(hand, ((n - hand.size[0]) // 2, (n - hand.size[1]) // 2))
    return tile.resize((size, size), Image.LANCZOS)


def main() -> None:
    master = render(1024)
    png_path = os.path.join(HERE, "app_icon.png")
    ico_path = os.path.join(HERE, "zhibiao.ico")
    master.resize((256, 256), Image.LANCZOS).save(png_path)
    master.save(ico_path, format="ICO", sizes=[(s, s) for s in ICO_SIZES])
    print("wrote", png_path)
    print("wrote", ico_path, ICO_SIZES)


if __name__ == "__main__":
    main()
