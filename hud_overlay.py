"""指·标 - floating gesture HUD overlay.

A small always-on-top, click-through, per-pixel-alpha card that pops up when a
gesture is recognised: a flat cartoon hand (hud_icons/*.png, drawn by the
_HandPainter code in this file) next to the action it performs
(e.g. thumb + middle pinch -> 左键单击).

Pure ctypes (Win32 layered window with UpdateLayeredWindow) + Pillow so it
works inside the share package's embedded Python runtime (no tkinter needed).

Public API (all thread-safe, call from the camera/engine thread):
    hud = GestureHUD()              create the (hidden) floating window
    hud.pulse("left_click")         transient event: show for ~0.8 s
    hud.set_state("move")           persistent while the gesture lasts; call
                                    with kind=None when it stops (auto-lingers)
    hud.set_enabled(False)          hide + ignore updates (tray toggle)
    hud.close()                     destroy window and stop the HUD thread
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import os
import threading
import time
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

# ── card geometry (logical px at 100% DPI) ─────────────────────────────────
PAD = 16            # transparent margin around the card (room for the shadow)
CARD_W = 292
CARD_H = 102
RADIUS = 24
ICON_TILE = 72      # rounded-square tile that hosts the hand diagram

LINGER_SECONDS = 0.35   # persistent states stay this long after the pose ends
ICON_SWAP_SECONDS = 0.95  # multi-icon gestures (move = palm / index) alternate

# ── colours ────────────────────────────────────────────────────────────────
C_LABEL = (74, 128, 108, 255)       # gesture name line
C_ACTION = (31, 42, 36, 255)        # action line
C_CARD = (251, 248, 241, 250)
C_CARD_LINE = (226, 217, 200, 255)
C_TILE = (233, 243, 238, 255)
C_TILE_LINE = (213, 228, 220, 255)

# ── watermark (bottom-right corner of the card) ────────────────────────────
WATERMARK_TEXT = "北宫问地"
WATERMARK_SIZE = 10.5               # logical px font size
WATERMARK_FILL = (122, 122, 122, 115)  # grey, semi-transparent
WATERMARK_MARGIN_R = 14             # distance from the card's right edge
WATERMARK_MARGIN_B = 7              # baseline distance from the card's bottom edge

# ── gesture dictionary: kind -> label / action / hand icon(s) ─────────────
ACTIONS: Dict[str, Dict[str, object]] = {
    "move":         {"label": "张开手掌",              "action": "移动光标",       "icons": ["hand_open"]},
    "freeze":       {"label": "拇指 + 小指 捏一下",     "action": "冻结光标 · 再捏解除", "icons": ["hand_stop"]},
    "left_click":   {"label": "拇指 + 中指 一捏",     "action": "左键单击",       "icons": ["pinch_small"]},
    "right_click":  {"label": "拇指 + 无名指 一捏",   "action": "右键",           "icons": ["ok_sign"]},
    "left_hold":    {"label": "拇指 + 中指 + 无名指", "action": "按住左键",       "icons": ["pinch_hold"]},
    "scroll_up":    {"label": "握拳 · 拇指朝上",           "action": "向上滚动",       "icons": ["thumb_up"]},
    "scroll_down":  {"label": "握拳 · 拇指朝下",           "action": "向下滚动",       "icons": ["thumb_down"]},
    "space":        {"label": "张掌 → 握拳松开",      "action": "空格 · 播放/暂停", "icons": ["fist"]},
    "fist_hold":    {"label": "握拳保持",              "action": "松开空格 · 1秒暂停", "icons": ["fist"]},
    "pause":        {"label": "握拳按住 1 秒",        "action": "已暂停追踪",     "icons": ["fist"]},
    "resume":       {"label": "握拳按住 1 秒",        "action": "恢复追踪",       "icons": ["fist"]},
    "taskview":     {"label": "拇指 / 食指 / 小指张开", "action": "任务视图 Win+Tab", "icons": ["love_you"]},
    "zoom":         {"label": "双掌张开 一开一合",    "action": "放大 / 缩小",    "icons": ["open_hands"]},
    "switch_screen": {"label": "双手握拳",            "action": "切换屏幕",       "icons": ["raised_hands"]},
}

# ──────────────────────────────────────────────────────────────────────────
#  Hand icons: flat cartoon hands drawn in code (pre-rendered to hud_icons/*.png)
# ──────────────────────────────────────────────────────────────────────────

_ICON_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hud_icons")

_PAL_FILL = (255, 233, 205, 255)   # warm cream skin
_PAL_INK = (58, 46, 39, 255)       # dark brown ink outline
_INK_W = 5.0                       # outline thickness in 240 px space
_ICON_SS = 4                       # supersampling factor
_ICON_CANVAS = 240

# hand geometry (240 px space; right hand, palm facing viewer, thumb on the left)
_PALM = (62, 150, 174, 230)
_PALM_R = 40
_BASE_Y = 162.0
_THUMB_BASE = (64.0, 186.0)
#         base x, width, length, angle (deg, + = tilt right)
_FINGERS = {
    "index":  (83.0, 25.0, 74.0, -8.0),
    "middle": (109.0, 26.0, 86.0, -1.0),
    "ring":   (135.0, 24.0, 78.0, 6.0),
    "pinky":  (158.0, 21.0, 60.0, 14.0),
}


def _qbez(p0, p1, p2, n=14):
    """Sample a quadratic bezier curve into points."""
    pts = []
    for i in range(n + 1):
        t = i / n
        a, b, c = (1 - t) ** 2, 2 * (1 - t) * t, t ** 2
        pts.append((a * p0[0] + b * p1[0] + c * p2[0], a * p0[1] + b * p1[1] + c * p2[1]))
    return pts


def _ring_pt(c, r, deg):
    a = math.radians(deg)
    return (c[0] + r * math.cos(a), c[1] + r * math.sin(a))


def _fpt(name, angle=None, length=None):
    bx, _w, ln, ang = _FINGERS[name]
    ang = ang if angle is None else angle
    ln = ln if length is None else length
    rad = math.radians(ang)
    return (bx + ln * math.sin(rad), _BASE_Y - ln * math.cos(rad))


class _HandPainter:
    """Draws one hand with thick ink outlines and flat fills (painter's order)."""

    def __init__(self, fill=_PAL_FILL, ink=_PAL_INK):
        side = _ICON_CANVAS * _ICON_SS
        self.im = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        self.d = ImageDraw.Draw(self.im)
        self.fill = fill
        self.ink = ink
        self.holes = []

    def cap(self, p0, p1, w, ink_w=_INK_W):
        """Rounded capsule with ink outline."""
        x0, y0, x1, y1 = p0[0] * _ICON_SS, p0[1] * _ICON_SS, p1[0] * _ICON_SS, p1[1] * _ICON_SS
        r0 = (w / 2 + ink_w) * _ICON_SS
        self.d.line([(x0, y0), (x1, y1)], fill=self.ink, width=int(round((w + 2 * ink_w) * _ICON_SS)))
        self.d.ellipse([x0 - r0, y0 - r0, x0 + r0, y0 + r0], fill=self.ink)
        self.d.ellipse([x1 - r0, y1 - r0, x1 + r0, y1 + r0], fill=self.ink)
        r1 = w / 2 * _ICON_SS
        self.d.line([(x0, y0), (x1, y1)], fill=self.fill, width=int(round(w * _ICON_SS)))
        self.d.ellipse([x0 - r1, y0 - r1, x0 + r1, y0 + r1], fill=self.fill)
        self.d.ellipse([x1 - r1, y1 - r1, x1 + r1, y1 + r1], fill=self.fill)

    def rrect(self, box, rad, ink_w=_INK_W):
        x0, y0, x1, y1 = [v * _ICON_SS for v in box]
        pad = ink_w * _ICON_SS
        self.d.rounded_rectangle([x0 - pad, y0 - pad, x1 + pad, y1 + pad], radius=(rad + ink_w) * _ICON_SS, fill=self.ink)
        self.d.rounded_rectangle([x0, y0, x1, y1], radius=rad * _ICON_SS, fill=self.fill)

    def ring(self, c, r_out, hole):
        """O-shaped pinch loop: ink + fill annulus around a see-through hole."""
        cx, cy = c[0] * _ICON_SS, c[1] * _ICON_SS
        for r, col in ((r_out + _INK_W, self.ink), (r_out, self.fill), (hole + _INK_W * 0.55, self.ink)):
            rr = r * _ICON_SS
            self.d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=col)
        self.holes.append((c, hole + _INK_W * 0.2))

    def stroke(self, pts, w):
        sp = [(x * _ICON_SS, y * _ICON_SS) for x, y in pts]
        ww = max(1, int(round(w * _ICON_SS)))
        self.d.line(sp, fill=self.ink, width=ww, joint="curve")
        rr = w * _ICON_SS / 2
        for p in (sp[0], sp[-1]):
            self.d.ellipse([p[0] - rr, p[1] - rr, p[0] + rr, p[1] + rr], fill=self.ink)

    def finish(self):
        for (cx, cy), hr in self.holes:      # punch the pinch loops through to transparency
            rr = hr * _ICON_SS
            cxs, cys = cx * _ICON_SS, cy * _ICON_SS
            self.d.ellipse([cxs - rr, cys - rr, cxs + rr, cys + rr], fill=(0, 0, 0, 0))
        return self.im


def _draw_palm(p):
    p.rrect(_PALM, _PALM_R)


def _draw_finger(p, name, angle=None):
    bw, _w, _l, _a = _FINGERS[name]
    p.cap((bw, _BASE_Y), _fpt(name, angle), _FINGERS[name][1])


def _draw_fold(p, name, rise=14.0):
    bx, fw, _l, a = _FINGERS[name]
    rad = math.radians(a)
    p.cap((bx, _BASE_Y + 2), (bx + rise * 0.7 * math.sin(rad), _BASE_Y - rise + 2), fw + 5)


def _build_open(p):
    _draw_palm(p)
    for n in ("pinky", "ring", "middle", "index"):
        _draw_finger(p, n)
    p.cap(_THUMB_BASE, (36, 154), 31)
    # one palm crease so the open hand reads as a hand, not a glove
    p.stroke(_qbez((96, 196), (114, 190), (132, 180)), 3.2)


def _build_point(p):
    _draw_palm(p)
    for n in ("pinky", "ring", "middle"):
        _draw_fold(p, n)
    _draw_finger(p, "index")
    p.cap((66, 196), (112, 178), 32)


def _build_fist(p, thumb="fold"):
    if thumb == "down":                      # hand sits higher so the thumb pokes below
        p.rrect((62, 138, 174, 212), 38)
        for n in ("pinky", "ring", "middle", "index"):
            _draw_fold(p, n)
        p.cap((86, 156), (64, 214), 32)
        return
    p.rrect((62, 150, 174, 226), 38)
    for n in ("pinky", "ring", "middle", "index"):
        _draw_fold(p, n)
    if thumb == "up":
        p.cap((74, 188), (80, 104), 32)
    else:
        p.cap((64, 196), (114, 178), 32)


def _build_love(p):
    _draw_palm(p)
    _draw_fold(p, "middle")
    _draw_fold(p, "ring")
    _draw_finger(p, "index", angle=-18)
    _draw_finger(p, "pinky", angle=20)
    p.cap(_THUMB_BASE, (34, 152), 31)


def _build_pinch(p, ext, c, r_out=22.0, hole=9.0, ring_deg=138.0, palm=None):
    """Thumb meets the pinching finger on a ring loop sitting on that knuckle."""
    if palm:
        p.rrect(palm, 38)
    else:
        _draw_palm(p)
    p.cap(_THUMB_BASE, _ring_pt(c, r_out, ring_deg), 30)   # thumb first: the loop covers its tip
    for name, ang in ext.items():
        _draw_finger(p, name, angle=ang)
    p.ring(c, r_out, hole)


# icon name -> (builder, kwargs)
_POSES = {
    "hand_open": (_build_open, {}),
    "hand_point": (_build_point, {}),
    "fist": (_build_fist, {}),
    "thumb_up": (_build_fist, {"thumb": "up"}),
    "thumb_down": (_build_fist, {"thumb": "down"}),
    "love_you": (_build_love, {}),
    # thumb + middle pinch (left click): index, ring, pinky fanned out
    "pinch_small": (_build_pinch, {"ext": {"index": -26, "ring": 18, "pinky": 26}, "c": (109, 131)}),
    # thumb + ring pinch (right click): index, middle, pinky fanned out
    "ok_sign": (_build_pinch, {"ext": {"index": -28, "middle": -16, "pinky": 20}, "c": (137, 132)}),
    # thumb + middle + ring pinch (hold left): index + pinky fanned out
    "pinch_hold": (_build_pinch, {"ext": {"index": -28, "pinky": 26}, "c": (123, 131), "r_out": 23.5, "hole": 9.5}),
    # thumb + pinky pinch (freeze): index, middle, ring fanned out
    "hand_stop": (_build_pinch, {"ext": {"index": -26, "middle": -16, "ring": -8}, "c": (158, 131), "r_out": 21.5, "ring_deg": 142.0}),
}

# every icon the HUD can show (single-hand poses + the two-hand pair poses)
ICON_NAMES = list(_POSES) + ["open_hands", "raised_hands"]


def _fit_icon(im, size, margin=0.06):
    """Crop to the drawn hand and centre it in a square canvas."""
    bbox = im.getbbox()
    if bbox is None:
        return Image.new("RGBA", (size, size), (0, 0, 0, 0))
    crop = im.crop(bbox)
    inner = size * (1 - 2 * margin)
    k = min(inner / crop.size[0], inner / crop.size[1])
    nw, nh = max(1, int(round(crop.size[0] * k))), max(1, int(round(crop.size[1] * k)))
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.alpha_composite(crop.resize((nw, nh), Image.LANCZOS), ((size - nw) // 2, (size - nh) // 2))
    return out


def _two_hand(name, size, mirror=True):
    build, kw = _POSES[name]
    p = _HandPainter()
    build(p, **kw)
    crop = p.finish().crop(p.im.getbbox())
    box_h = int(size * 0.80)
    gap = int(size * 0.03)
    box_w = (size - gap) // 2
    k = min(box_w / crop.size[0], box_h / crop.size[1])
    w1, h1 = max(1, int(crop.size[0] * k)), max(1, int(crop.size[1] * k))
    a = crop.resize((w1, h1), Image.LANCZOS)
    b = a.transpose(Image.FLIP_LEFT_RIGHT) if mirror else a
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    x0 = (size - (w1 * 2 + gap)) // 2
    y0 = (size - h1) // 2
    out.alpha_composite(a, (x0, y0))
    out.alpha_composite(b, (x0 + w1 + gap, y0))
    return out


def draw_hand_icon(name, size=240):
    """Draw one HUD hand icon from scratch at `size` px."""
    if name == "open_hands":
        return _two_hand("hand_open", size, mirror=True)   # zoom: two open palms
    if name == "raised_hands":
        return _two_hand("fist", size, mirror=False)       # switch screen: two fists
    pose = _POSES.get(name)
    if pose is None:
        raise ValueError(f"unknown hand icon: {name}")
    build, kw = pose
    p = _HandPainter()
    build(p, **kw)
    return _fit_icon(p.finish(), size)


_icon_cache: Dict[Tuple[str, int], Image.Image] = {}


def render_icon(name: str, size: int) -> Image.Image:
    """Load a pre-rendered PNG from hud_icons/, else draw the same icon on the fly."""
    if name not in _POSES and name not in ("open_hands", "raised_hands"):
        raise ValueError(f"unknown hand icon: {name}")
    path = os.path.join(_ICON_DIR, name + ".png")
    try:
        with Image.open(path) as im:
            return im.convert("RGBA").resize((size, size), Image.LANCZOS)
    except OSError:
        return draw_hand_icon(name, size)


def _cached_icon(name: str, size: int) -> Image.Image:
    key = (name, size)
    if key not in _icon_cache:
        _icon_cache[key] = render_icon(name, size)
    return _icon_cache[key]


# ──────────────────────────────────────────────────────────────────────────
#  Card rendering
# ──────────────────────────────────────────────────────────────────────────

_FONT_FILES = {
    "bold": [r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"],
    "regular": [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\simhei.ttf"],
}
_font_cache: Dict[Tuple[str, int], ImageFont.FreeTypeFont] = {}


def _font(bold: bool, px: int) -> ImageFont.FreeTypeFont:
    key = ("bold" if bold else "regular", px)
    if key in _font_cache:
        return _font_cache[key]
    for path in _FONT_FILES["bold" if bold else "regular"]:
        try:
            f = ImageFont.truetype(path, px)
            _font_cache[key] = f
            return f
        except OSError:
            continue
    f = ImageFont.load_default()
    _font_cache[key] = f  # type: ignore[assignment]
    return f  # type: ignore[return-value]


def render_card(kind: str, action_override: Optional[str], icon_name: str, scale: float) -> Image.Image:
    """Full HUD bitmap: soft shadow + rounded light card + hand icon + texts."""
    info = ACTIONS.get(kind) or ACTIONS["move"]
    label = str(info["label"])
    action = action_override or str(info["action"])

    ss = 2  # supersample for crisp text / curves
    k = scale * ss
    out_w = int(round((CARD_W + 2 * PAD) * scale))
    out_h = int(round((CARD_H + 2 * PAD) * scale))
    w, h = out_w * ss, out_h * ss

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))

    # 1) soft drop shadow behind the card
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ds = ImageDraw.Draw(shadow)
    sb = ((PAD * k, (PAD + 5) * k, (PAD + CARD_W) * k, (PAD + CARD_H + 5) * k))
    ds.rounded_rectangle(sb, radius=RADIUS * k, fill=(0, 0, 0, 95))
    shadow = shadow.filter(ImageFilter.GaussianBlur(9.0 * k))
    img = Image.alpha_composite(img, shadow)

    d = ImageDraw.Draw(img)
    # 2) card body
    cb = (PAD * k, PAD * k, (PAD + CARD_W) * k, (PAD + CARD_H) * k)
    d.rounded_rectangle(cb, radius=RADIUS * k, fill=C_CARD, outline=C_CARD_LINE, width=max(1, int(1.2 * k)))
    d = ImageDraw.Draw(img)

    # 3) icon tile
    tx0 = PAD + 12
    ty0 = PAD + (CARD_H - ICON_TILE) / 2
    tile = (tx0 * k, ty0 * k, (tx0 + ICON_TILE) * k, (ty0 + ICON_TILE) * k)
    d.rounded_rectangle(tile, radius=17 * k, fill=C_TILE, outline=C_TILE_LINE, width=max(1, int(1.2 * k)))
    icon_px = int(round(60 * k))
    icon = _cached_icon(icon_name, icon_px)
    img.alpha_composite(icon, (int(round((tx0 + (ICON_TILE - 60) / 2) * k)), int(round((ty0 + (ICON_TILE - 60) / 2) * k))))

    # 4) texts
    d = ImageDraw.Draw(img)
    text_x = tx0 + ICON_TILE + 13
    f_label = _font(False, int(round(12.5 * k)))
    f_action = _font(True, int(round(18.5 * k)))
    d.text((text_x * k, (PAD + 23) * k), label, font=f_label, fill=C_LABEL)
    # orange live dot + action
    d.text((text_x * k, (PAD + 45) * k), action, font=f_action, fill=C_ACTION)

    # 5) grey semi-transparent watermark in the bottom-right corner of the card
    wm_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    dw = ImageDraw.Draw(wm_layer)
    f_wm = _font(False, int(round(WATERMARK_SIZE * k)))
    dw.text(((PAD + CARD_W - WATERMARK_MARGIN_R) * k,
             (PAD + CARD_H - WATERMARK_MARGIN_B) * k),
            WATERMARK_TEXT, font=f_wm, fill=WATERMARK_FILL, anchor="rs")
    img = Image.alpha_composite(img, wm_layer)

    img = img.resize((out_w, out_h), Image.LANCZOS)
    return img


# ──────────────────────────────────────────────────────────────────────────
#  Win32 layered window plumbing
# ──────────────────────────────────────────────────────────────────────────

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_WS_POPUP = 0x80000000
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000
_ULW_ALPHA = 0x02
_SW_SHOWNOACTIVATE = 4
_SW_HIDE = 0
_WM_NCHITTEST = 0x0084
_HTTRANSPARENT = -1
_CLASS_NAME = "FingerCursorGestureHUD"


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", wt.BYTE), ("BlendFlags", wt.BYTE),
                ("SourceConstantAlpha", wt.BYTE), ("AlphaFormat", wt.BYTE)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", ctypes.c_void_p),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
                ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


_WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


@_WNDPROC
def _wndproc(hwnd, msg, wparam, lparam):  # type: ignore[no-untyped-def]
    if msg == _WM_NCHITTEST:
        return _HTTRANSPARENT
    return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)


_user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
_user32.DefWindowProcW.restype = ctypes.c_ssize_t
_user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
_user32.RegisterClassExW.restype = wt.ATOM
_user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                    wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
_user32.CreateWindowExW.restype = wt.HWND
_user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
_user32.DestroyWindow.argtypes = [wt.HWND]
_user32.UnregisterClassW.argtypes = [wt.LPCWSTR, wt.HINSTANCE]
_kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
_kernel32.GetModuleHandleW.restype = wt.HINSTANCE
_user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
_user32.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
_user32.MonitorFromPoint.restype = wt.HMONITOR
_user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.POINTER(_MONITORINFO)]
_user32.GetDC.argtypes = [wt.HWND]
_user32.GetDC.restype = wt.HDC
_user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
_user32.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT), ctypes.POINTER(wt.SIZE),
                                        wt.HDC, ctypes.POINTER(wt.POINT), wt.COLORREF,
                                        ctypes.POINTER(_BLENDFUNCTION), wt.DWORD]
_user32.UpdateLayeredWindow.restype = wt.BOOL
_gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
_gdi32.CreateCompatibleDC.restype = wt.HDC
_gdi32.DeleteDC.argtypes = [wt.HDC]
_gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
_gdi32.SelectObject.restype = wt.HGDIOBJ
_gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
_gdi32.CreateDIBSection.argtypes = [wt.HDC, ctypes.POINTER(_BITMAPINFO), wt.UINT,
                                    ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
_gdi32.CreateDIBSection.restype = wt.HBITMAP


def _system_scale() -> float:
    try:
        dpi = _user32.GetDpiForSystem()
        return max(1.0, min(3.0, float(dpi) / 96.0))
    except Exception:
        return 1.0


def _work_area_near_cursor() -> Tuple[int, int, int, int]:
    pt = wt.POINT()
    _user32.GetCursorPos(ctypes.byref(pt))
    hmon = _user32.MonitorFromPoint(pt, 2)  # MONITOR_DEFAULTTONEAREST
    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(_MONITORINFO)
    if hmon and _user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        r = mi.rcWork
        return r.left, r.top, r.right, r.bottom
    sw = _user32.GetSystemMetrics(0)
    sh = _user32.GetSystemMetrics(1)
    return 0, 0, sw, sh


def _premult_bgra(img: Image.Image) -> bytes:
    r, g, b, a = img.split()
    r = ImageChops.multiply(r, a)
    g = ImageChops.multiply(g, a)
    b = ImageChops.multiply(b, a)
    return Image.merge("RGBA", (b, g, r, a)).tobytes()


class GestureHUD:
    """Thread-safe controller for the floating gesture card."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._enabled = True
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._error: Optional[BaseException] = None

        self._state_kind: Optional[str] = None
        self._state_action: Optional[str] = None
        self._state_t0 = 0.0
        self._last_seen = 0.0
        self._has_state = False

        self._pulse_kind: Optional[str] = None
        self._pulse_action: Optional[str] = None
        self._pulse_t0 = 0.0
        self._pulse_until = 0.0

        self._hwnd = None
        self._scale = _system_scale()
        self._win_w = int(round((CARD_W + 2 * PAD) * self._scale))
        self._win_h = int(round((CARD_H + 2 * PAD) * self._scale))
        self._thread = threading.Thread(target=self._run, name="gesture-hud", daemon=True)
        self._thread.start()
        if not self._ready.wait(2.5):
            raise RuntimeError("HUD window did not start in time")
        if self._error is not None:
            raise RuntimeError(f"HUD window failed: {self._error}")

    # ── public API ────────────────────────────────────────────────────────
    def pulse(self, kind: str, action: Optional[str] = None, duration: float = 0.8) -> None:
        if kind not in ACTIONS:
            return
        now = time.monotonic()
        with self._lock:
            self._pulse_kind = kind
            self._pulse_action = action
            self._pulse_t0 = now
            self._pulse_until = now + max(0.1, duration)

    def set_state(self, kind: Optional[str], action: Optional[str] = None) -> None:
        """Persistent gesture while it lasts; call with kind=None when it stops."""
        now = time.monotonic()
        with self._lock:
            if kind is not None:
                if kind not in ACTIONS:
                    return
                if kind != self._state_kind or now - self._last_seen > LINGER_SECONDS:
                    self._state_t0 = now
                self._state_kind = kind
                self._state_action = action
                self._last_seen = now
                self._has_state = True
            else:
                self._has_state = False

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._enabled = bool(enabled)

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1.5)
        with self._lock:
            if self._hwnd:
                try:
                    _user32.DestroyWindow(self._hwnd)
                except Exception:
                    pass
                self._hwnd = None

    # ── window thread ─────────────────────────────────────────────────────
    def _run(self) -> None:
        try:
            hinst = _kernel32.GetModuleHandleW(None)
            wc = _WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wc.lpfnWndProc = ctypes.cast(_wndproc, ctypes.c_void_p)
            wc.hInstance = hinst
            wc.lpszClassName = _CLASS_NAME
            if not _user32.RegisterClassExW(ctypes.byref(wc)):
                err = ctypes.get_last_error()
                if err != 1410:  # ERROR_CLASS_ALREADY_EXISTS
                    raise OSError(err, "RegisterClassExW failed")
            ex = _WS_EX_LAYERED | _WS_EX_TRANSPARENT | _WS_EX_TOPMOST | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE
            hwnd = _user32.CreateWindowExW(ex, _CLASS_NAME, "指·标 HUD", _WS_POPUP,
                                           0, 0, self._win_w, self._win_h, None, None, hinst, None)
            if not hwnd:
                raise OSError(ctypes.get_last_error(), "CreateWindowExW failed")
            self._hwnd = hwnd
        except BaseException as exc:  # surface it to the constructor
            self._error = exc
            self._ready.set()
            return
        self._ready.set()

        alpha = 0.0
        shown = False
        cur_key = None
        cur_img: Optional[Image.Image] = None
        cur_pos = (0, 0)
        cur_kind: Optional[str] = None

        while not self._stop.is_set():
            time.sleep(0.028)
            now = time.monotonic()
            with self._lock:
                enabled = self._enabled
                has_state = self._has_state
                st_kind, st_action, st_t0, last_seen = (
                    self._state_kind, self._state_action, self._state_t0, self._last_seen)
                pu_kind, pu_action, pu_t0, pu_until = (
                    self._pulse_kind, self._pulse_action, self._pulse_t0, self._pulse_until)

            active: Optional[Tuple[str, Optional[str], float]] = None
            if enabled:
                if pu_kind and now < pu_until:
                    active = (pu_kind, pu_action, pu_t0)
                elif st_kind and (has_state or now - last_seen <= LINGER_SECONDS):
                    active = (st_kind, st_action, st_t0)

            target = 255.0 if active else 0.0
            if target > alpha:
                alpha = min(target, alpha + 90.0)       # ~0.11 s fade-in
            else:
                alpha = max(target, alpha - 75.0)       # ~0.13 s fade-out

            if active is not None:
                kind, action_override, t0 = active
                info = ACTIONS[kind]
                icons = list(info["icons"])  # type: ignore[arg-type]
                icon_name = icons[int((now - t0) / ICON_SWAP_SECONDS) % len(icons)]
                label = str(info["label"])
                action = action_override or str(info["action"])
                if kind != cur_kind or cur_img is None:
                    cur_kind = kind
                    # anchor to the bottom-right of the monitor under the cursor
                    left, top, right, bottom = _work_area_near_cursor()
                    margin = int(round(18 * self._scale))
                    pad = int(round(PAD * self._scale))
                    cur_pos = (right - self._win_w + pad - margin,
                               bottom - self._win_h + pad - margin)
                key = (kind, icon_name, label, action)
                if key != cur_key:
                    cur_img = render_card(kind, action, icon_name, self._scale)
                    cur_key = key
                if not shown and alpha > 0:
                    _user32.ShowWindow(hwnd, _SW_SHOWNOACTIVATE)
                    shown = True
                if cur_img is not None and alpha > 0:
                    self._present(cur_img, cur_pos[0], cur_pos[1], int(alpha))
            else:
                if shown:
                    if alpha <= 0:
                        _user32.ShowWindow(hwnd, _SW_HIDE)
                        shown = False
                        cur_key = None
                        cur_kind = None
                    elif cur_img is not None:
                        self._present(cur_img, cur_pos[0], cur_pos[1], int(alpha))

        if shown:
            _user32.ShowWindow(hwnd, _SW_HIDE)

    def _present(self, img: Image.Image, x: int, y: int, alpha: int) -> None:
        w, h = img.size
        data = _premult_bgra(img)
        hdc_screen = _user32.GetDC(None)
        hdc_mem = _gdi32.CreateCompatibleDC(hdc_screen)
        if not hdc_mem:
            _user32.ReleaseDC(None, hdc_screen)
            return
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h      # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB
        bits = ctypes.c_void_p()
        hbmp = _gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not hbmp:
            _gdi32.DeleteDC(hdc_mem)
            _user32.ReleaseDC(None, hdc_screen)
            return
        ctypes.memmove(bits, data, len(data))
        old = _gdi32.SelectObject(hdc_mem, hbmp)
        blend = _BLENDFUNCTION(0, 0, max(0, min(255, alpha)), 1)  # AC_SRC_OVER / AC_SRC_ALPHA
        pt_dst = wt.POINT(int(x), int(y))
        pt_src = wt.POINT(0, 0)
        size = wt.SIZE(w, h)
        _user32.UpdateLayeredWindow(self._hwnd, hdc_screen, ctypes.byref(pt_dst), ctypes.byref(size),
                                    hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), _ULW_ALPHA)
        _gdi32.SelectObject(hdc_mem, old)
        _gdi32.DeleteObject(hbmp)
        _gdi32.DeleteDC(hdc_mem)
        _user32.ReleaseDC(None, hdc_screen)
