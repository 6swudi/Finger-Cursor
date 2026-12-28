# -*- coding: utf-8 -*-
"""Re-render hud_icons/*.png from the hand-drawing code in hud_overlay.py.

Run after editing the poses / palette in hud_overlay.py:
    ..\.py312-embed\python.exe make_hud_icons.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import hud_overlay as ho  # noqa: E402


def main() -> None:
    os.makedirs(ho._ICON_DIR, exist_ok=True)
    for name in ho.ICON_NAMES:
        img = ho.draw_hand_icon(name, ho._ICON_CANVAS)
        img.save(os.path.join(ho._ICON_DIR, name + ".png"))
        print("wrote", name + ".png", img.size)


if __name__ == "__main__":
    main()
