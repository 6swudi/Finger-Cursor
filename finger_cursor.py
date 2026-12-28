"""指·标 - 隔空手势鼠标。基于开源项目 Gesture Mouse (MIT) 二次开发。

Designed for eating / reading consumer content: the camera drives a RELATIVE
cursor plus discrete commands, never an absolute "hand as mouse" mapping.

Gestures (all finger checks use tip-vs-knuckle distance from the wrist):

    open palm ............................. move cursor (relative, follows the index tip;
                                             one full sweep = the current screen)
    thumb tip + pinky tip pinched together  toggle cursor freeze (pinch once = frozen,
                                             pinch again = follow; other gestures still work)
    thumb tip + middle tip pinched ......... left click (release & pinch again = repeat;
                                             quick double pinch = double click)
    thumb tip + ring tip pinched ........... right click
    thumb pinches middle + ring together ... hold left mouse button down (release = up)
    thumb up (fist + thumb straight up) ... hold 0.2s = scroll up continuously, drop = stop
                                             moving hand up ramps speed (1x -> 5x in ~1s);
                                             stop moving = hold speed, move down = slow down
    thumb down (fist + thumb straight down)  hold 0.2s = scroll down continuously, drop = stop
                                             moving hand down ramps speed the same way
    open palm -> fist 0.15-1s ............. media play / pause (space)
    open palm -> fist held >= 1s .......... pause / resume tracking
    two open palms for 3 frames ........... zoom browser (spread = zoom in, pinch = zoom out)
    two-fist for 2 frames ................. switch cursor to the next monitor
                                             (primary -> upper-left -> lower-left -> primary)
                                             and park the cursor in that screen's centre
    middle + ring folded, thumb+index+pinky open = Windows+Tab (Task View)

Clicks come from tip-to-tip pinches only: the old index-press / three-finger
press gestures are gone.  Cursor movement is relative to the current mouse
position, re-anchored whenever a hand appears, so the cursor never jumps back
to where the hand was last seen.  Movement is mapped to the CURRENT monitor
only; other monitors are reached with the two-fist screen switch.

Tray menu: pause/resume, show/hide the camera preview, quit. Run
`python install.py` once to start automatically with Windows.
"""

from __future__ import annotations

import ctypes
import logging
import math
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Protocol, Sequence, Set, Tuple

import cv2
import mediapipe as mp
import pystray
from PIL import Image, ImageDraw

try:  # floating gesture card (pillow + ctypes only; cosmetic, never fatal)
    # Embedded python ships a ._pth file, so the script folder is NOT on sys.path
    # automatically - add it or `import hud_overlay` fails when launched as a script.
    _HERE = str(Path(__file__).resolve().parent)
    if _HERE not in sys.path:
        sys.path.insert(0, _HERE)
    from hud_overlay import GestureHUD
except Exception:  # pragma: no cover
    GestureHUD = None  # type: ignore[assignment,misc]

log = logging.getLogger("finger_cursor")

# ══════════════════════════════════════════════════════════════════════════
#  CONFIG - tweak these values, everything else is implementation detail
# ══════════════════════════════════════════════════════════════════════════

# ── Camera ────────────────────────────────────────────────────────────────
CAMERA_INDEX = 0            # 1, 2, ... if you have more than one webcam
FRAME_WIDTH = 640
FRAME_HEIGHT = 480
MIRROR_CAMERA = True        # flip the image so moving right moves the cursor right

# ── Cursor movement (relative, covers the CURRENT monitor) ────────────────
# Full sweep across ACTIVE_REGION (normalized camera coordinates) equals a
# full sweep across the monitor the cursor is on. 1.0 = default, 2.0 = twice
# as fast.  Other monitors are reached with the two-fist screen switch.
ACTIVE_REGION = (0.20, 0.15, 0.80, 0.65)
SENSITIVITY = 0.70          # reverted: 0.60 + 0.86 smoothing felt too sluggish
MOVE_DEADZONE = 0.0025      # normalized camera movement below this is ignored (static jitter)
SMOOTHING = 0.78            # 0.0 = raw and jittery, 1.0 = very smooth but laggy
INVERT_Y = False

# ── Finger bend detection ─────────────────────────────────────────────────
EXTENDED_RATIO = 1.08       # tip further than knuckle * 1.08 = straight
BEND_RATIO = 0.92           # tip closer than knuckle * 0.92 = bent

# ── Freeze cursor: thumb tip + pinky tip pinched together = on/off toggle ──
PINCH_PINKY_ON = 0.26       # |thumb tip - pinky tip| / hand scale below this = pinch starts
PINCH_PINKY_OFF = 0.38      # above this = pinch released (hysteresis, one toggle per pinch)

# ── Pinch clicks: thumb+middle = left, thumb+ring = right, all three = left hold ──
PINCH_FINGER_ON = 0.32      # |thumb tip - middle/ring tip| / hand scale: pinch starts
PINCH_FINGER_OFF = 0.48     # above this: pinch released (hysteresis)
PINCH_CONFIRM_FRAMES = 2    # must stay pinched this many frames before it counts
LEFT_CLICK_COOLDOWN = 0.08  # short cooldown: pinch-release-pinch quickly = repeated clicks
LEFT_CLICK_DELAY = 0.18     # buffer a single left click this long so a quick second pinch
                            # can still become a real double click
MIN_DOUBLE_GAP = 0.06       # minimum spacing between the two clicks of a double click
PINCH_PAIR_MARGIN = 0.15    # thumb+middle vs thumb+ring ratio gap above which only the
                            # closer finger counts as pinched (stray ring latch -> hold)
RIGHT_CLICK_COOLDOWN = 0.25

# ── Press machine (palm -> fist only; old index/3-finger press removed) ───
PRESS_CONFIRM_SECONDS = 0.12   # how long a bend must last before it counts
PRESS_EXTRA_WAIT_SECONDS = 0.08  # wait a little longer while another finger is mid-bend

# ── Thumb up / thumb down = scroll ────────────────────────────────────────
THUMB_CONFIRM_FRAMES = 2       # thumb must point up/down this many frames in a row
THUMB_HOLD_SECONDS = 0.20      # hold the pose this long before scrolling starts
THUMB_SCROLL_STEP = 20         # wheel clicks per burst at 1x (was 10; 2x the old speed)
THUMB_SCROLL_INTERVAL = 0.09   # burst every 0.09s
# Moving the hand in the scroll direction ramps the speed up; stopping holds it.
THUMB_SCROLL_MAX_MULT = 5.0    # top speed multiplier (5x = 100 clicks per burst)
THUMB_ACCEL_SECONDS = 1.0      # steady movement for this long reaches the top speed
THUMB_MOVE_SPEED_MIN = 0.10    # normalized camera units/sec; below this = standing still
THUMB_ACCEL_SPEED_REF = 0.25   # speed that counts as "normal" movement (1x ramp rate)
THUMB_ACCEL_RATE_MIN = 0.35    # slow movement still ramps, at this fraction of the rate
THUMB_ACCEL_RATE_MAX = 3.0     # fast movement ramps up to this many times faster
THUMB_MIN_EXTENSION = 0.45     # thumb length (MCP->tip) in hand units, below = folded
THUMB_MIN_RISE = 0.35          # vertical tip rise in hand units, below = not up/down
THUMB_PROTRUDE = 0.20          # tip must stick out beyond the knuckles by this much
THUMB_INVERT = False           # true = swap scroll up/down

# ── Two fists = switch to the next monitor ────────────────────────────────
TWO_FIST_CONFIRM_FRAMES = 2    # both hands clenched this many frames to switch

# ── Palm open -> fist (media key / pause tracking) ────────────────────────
PALM_OPEN_FRAMES = 3           # palm must be open this many frames before a fist counts
SHORT_FIST_MIN_SECONDS = 0.15  # fist held at least this long before release
LONG_FIST_SECONDS = 1.00       # fist held this long = pause / resume tracking
PAUSE_CLICK_LOCKOUT = 0.50     # ignore clicks right after a pause/resume toggle
MEDIA_KEY = "space"            # media play/pause key sent on a short fist

# ── Two open palms = zoom ─────────────────────────────────────────────────
TWO_HAND_CONFIRM_FRAMES = 3    # both hands open this many frames to enter zoom
TWO_HAND_RELEASE_SECONDS = 0.30  # zoom ends this long after hands drop
ZOOM_STEP_RATIO = 0.07         # palm distance change needed for one zoom step (7%)

# ── Main-hand lock: ignore small far/background hands, keep one hand in control ──
MAIN_SCALE_MIN_RATIO = 0.62    # palm smaller than this * locked palm = too far, ignored
MAIN_SCALE_MAX_RATIO = 1.60    # palm bigger than this * locked palm = a closer hand
MAIN_LOCK_LOST_SECONDS = 0.80  # main hand gone this long before another hand may take over
MAIN_SWITCH_FRAMES = 6         # a newcomer must stay stable this many frames to take over

# ── Task View pose: middle + ring folded, thumb + index + pinky open ──────
TASKVIEW_CONFIRM_FRAMES = 3    # pose must hold this many frames before firing
TASKVIEW_COOLDOWN = 0.80       # minimum seconds between two Win+Tab triggers

# ── Tracking quality (raise for precision, lower if the CPU struggles) ────
MODEL_COMPLEXITY = 0        # 0 = fast, 1 = more accurate
MIN_DETECTION_CONFIDENCE = 0.60
MIN_TRACKING_CONFIDENCE = 0.60
MAX_NUM_HANDS = 2           # 2 is needed for the two-palm zoom

# ── Preview window (toggle it from the tray menu) ─────────────────────────
PREVIEW_ON_START = False    # true = camera window opens with the app
SHOW_LANDMARKS = True
PREVIEW_WINDOW_NAME = "ZhiBiao Preview"   # ASCII only: OpenCV window titles garble CJK on Windows

# ── Floating gesture HUD (small card: hand diagram + action name) ─────────
SHOW_GESTURE_HUD = True      # false = never create the floating card
GESTURE_HUD_ON_START = True  # tray menu can toggle it at runtime

# ── Background agent ──────────────────────────────────────────────────────
CAMERA_RETRY_SECONDS = 3.0  # wait this long before retrying a missing camera
LOG_FILE_NAME = "finger_cursor.log"  # written next to this file, so it never floods a console

# Landmark indices as defined by MediaPipe Hands.
WRIST = 0
THUMB_MCP, THUMB_TIP = 2, 4
INDEX_PIP, INDEX_TIP = 6, 8
MIDDLE_PIP, MIDDLE_TIP = 10, 12
RING_PIP, RING_TIP = 14, 16
PINKY_PIP, PINKY_TIP = 18, 20
MIDDLE_MCP = 9
KNUCKLES = (5, 9, 13, 17)   # finger MCP joints (the top of a clenched fist)
FINGER_TIPS = (INDEX_TIP, MIDDLE_TIP, RING_TIP, PINKY_TIP)
FINGER_PIPS = (INDEX_PIP, MIDDLE_PIP, RING_PIP, PINKY_PIP)
FINGER_NAMES = ("index", "middle", "ring", "pinky")
FOUR_FINGERS = frozenset(FINGER_NAMES)


# ══════════════════════════════════════════════════════════════════════════
#  Cursor backend
# ══════════════════════════════════════════════════════════════════════════

def _setup_logging() -> None:
    """Log to a file (started via pythonw there is no console) and to stderr if present."""
    handlers: List[logging.Handler] = []
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    try:
        handlers.append(logging.FileHandler(Path(__file__).resolve().with_name(LOG_FILE_NAME), encoding="utf-8"))
    except OSError:
        pass  # read-only folder: console output is all we can do
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        handlers=handlers or [logging.NullHandler()],
        force=True,
    )
    logging.getLogger("PIL").setLevel(logging.WARNING)


def _enable_dpi_awareness() -> None:
    """Make Windows report real pixels, otherwise the cursor drifts on scaled displays."""
    if sys.platform != "win32":
        return
    try:
        # per-monitor DPI aware v2 (Windows 10 1703+)
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor DPI aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


_enable_dpi_awareness()
import pyautogui  # noqa: E402  - must come after DPI awareness is set

if sys.platform == "win32":
    from ctypes import wintypes as _wt

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", _wt.LONG),
            ("dy", _wt.LONG),
            ("mouseData", _wt.DWORD),
            ("dwFlags", _wt.DWORD),
            ("time", _wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", _wt.WORD),
            ("wScan", _wt.WORD),
            ("dwFlags", _wt.DWORD),
            ("time", _wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]

    class _INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", _wt.DWORD), ("u", _INPUTUNION)]

    _INPUT_MOUSE = 0
    _INPUT_KEYBOARD = 1
    _MOUSEEVENTF_MOVE = 0x0001
    _MOUSEEVENTF_ABSOLUTE = 0x8000
    _MOUSEEVENTF_VIRTUALDESK = 0x4000
    _MOUSEEVENTF_WHEEL = 0x0800
    _KEYEVENTF_KEYUP = 0x0002
    _VK_CONTROL = 0x11
    _WHEEL_DELTA = 120


class Mouse(Protocol):
    """The little bit of OS mouse control the gesture engine needs."""

    def monitors(self) -> List[Tuple[int, int, int, int]]:
        """All monitors as (left, top, width, height), primary first."""
        ...
    def virtual_rect(self) -> Tuple[int, int, int, int]: ...
    def position(self) -> Tuple[int, int]: ...
    def move_by(self, dx: float, dy: float) -> None: ...
    def move_to(self, x: int, y: int) -> None: ...
    def left_click(self) -> None: ...
    def double_click(self) -> None: ...
    def left_down(self) -> None: ...
    def left_up(self) -> None: ...
    def right_click(self) -> None: ...
    def scroll(self, clicks: int) -> None: ...
    def zoom(self, clicks: int) -> None: ...
    def media_play_pause(self) -> None: ...
    def task_view(self) -> None: ...


class Win32Mouse:
    """Relative cursor movement on the current monitor + button/key helpers."""

    def __init__(self) -> None:
        pyautogui.FAILSAFE = False  # we move the pointer ourselves
        pyautogui.PAUSE = 0.0
        # Ctrl+wheel zoom is injected by a worker thread (see zoom())
        self._zoom_lock = threading.Lock()
        self._zoom_pending = 0
        self._zoom_wake = threading.Event()
        if sys.platform == "win32":
            threading.Thread(target=self._zoom_worker, name="zoom-input", daemon=True).start()

    def monitors(self) -> List[Tuple[int, int, int, int]]:
        """Monitor rectangles as (left, top, width, height): primary first, then
        the others ordered top-to-bottom / left-to-right (for this desk that is
        primary -> upper-left -> lower-left -> back to primary)."""
        if sys.platform == "win32":
            try:
                from ctypes import wintypes

                class _RECT(ctypes.Structure):
                    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

                class _MONITORINFO(ctypes.Structure):
                    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", _RECT),
                                ("rcWork", _RECT), ("dwFlags", wintypes.DWORD)]

                user32 = ctypes.windll.user32
                found: List[Tuple[int, int, int, int, bool]] = []
                proc_type = ctypes.WINFUNCTYPE(
                    ctypes.c_int, wintypes.HMONITOR, wintypes.HDC,
                    ctypes.POINTER(_RECT), wintypes.LPARAM,
                )

                def _cb(hmon, hdc, lprc, data):
                    info = _MONITORINFO()
                    info.cbSize = ctypes.sizeof(_MONITORINFO)
                    if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                        r = info.rcMonitor
                        found.append((
                            int(r.left), int(r.top),
                            int(r.right - r.left), int(r.bottom - r.top),
                            bool(info.dwFlags & 1),  # MONITORINFOF_PRIMARY
                        ))
                    return 1

                user32.EnumDisplayMonitors(0, 0, proc_type(_cb), 0)
                if found:
                    primary = [m for m in found if m[4]][:1]
                    others = sorted((m for m in found if not m[4]), key=lambda m: (m[1], m[0]))
                    return [(m[0], m[1], m[2], m[3]) for m in primary + others]
            except Exception:
                pass
        width, height = pyautogui.size()
        return [(0, 0, int(width), int(height))]

    def virtual_rect(self) -> Tuple[int, int, int, int]:
        if sys.platform == "win32":
            user32 = ctypes.windll.user32
            vx = int(user32.GetSystemMetrics(76))   # SM_XVIRTUALSCREEN
            vy = int(user32.GetSystemMetrics(77))   # SM_YVIRTUALSCREEN
            vw = int(user32.GetSystemMetrics(78))   # SM_CXVIRTUALSCREEN
            vh = int(user32.GetSystemMetrics(79))   # SM_CYVIRTUALSCREEN
            if vw > 0 and vh > 0:
                return vx, vy, vw, vh
        width, height = pyautogui.size()
        return 0, 0, int(width), int(height)

    def position(self) -> Tuple[int, int]:
        if sys.platform == "win32":
            from ctypes import wintypes

            point = wintypes.POINT()
            if ctypes.windll.user32.GetCursorPos(ctypes.byref(point)):
                return int(point.x), int(point.y)
        x, y = pyautogui.position()
        return int(x), int(y)

    def _win_move_to(self, x: int, y: int) -> None:
        """Move the cursor with a real mouse-input event (SendInput + absolute
        virtual-desktop coordinates).

        SetCursorPos only relocates the pointer; modern XAML/WinUI surfaces
        (the Windows 11 desktop right-click menu, flyouts, tooltips) track
        pointer input, so they ignore such jumps and show no hover highlight
        or preview.  SendInput goes through the normal mouse input stack, so
        hovering highlights menu items exactly like a physical mouse.
        """
        vx, vy, vw, vh = self.virtual_rect()
        cx = min(max(int(x), vx), vx + max(vw - 1, 0))
        cy = min(max(int(y), vy), vy + max(vh - 1, 0))
        nx = int(round((cx - vx) * 65535 / max(vw - 1, 1)))
        ny = int(round((cy - vy) * 65535 / max(vh - 1, 1)))
        inp = _INPUT()
        inp.type = _INPUT_MOUSE
        inp.mi.dx = nx
        inp.mi.dy = ny
        inp.mi.mouseData = 0
        inp.mi.dwFlags = _MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK
        inp.mi.time = 0
        inp.mi.dwExtraInfo = 0
        ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))

    def move_by(self, dx: float, dy: float) -> None:
        x, y = self.position()
        nx, ny = int(round(x + dx)), int(round(y + dy))
        if sys.platform == "win32":
            self._win_move_to(nx, ny)
        else:
            pyautogui.moveTo(nx, ny, _pause=False)

    def move_to(self, x: int, y: int) -> None:
        if sys.platform == "win32":
            self._win_move_to(int(x), int(y))
        else:
            pyautogui.moveTo(int(x), int(y), _pause=False)

    def left_click(self) -> None:
        pyautogui.click(button="left")

    def double_click(self) -> None:
        pyautogui.doubleClick(button="left", interval=MIN_DOUBLE_GAP)

    def left_down(self) -> None:
        pyautogui.mouseDown(button="left")

    def left_up(self) -> None:
        pyautogui.mouseUp(button="left")

    def right_click(self) -> None:
        pyautogui.click(button="right")

    def scroll(self, clicks: int) -> None:
        pyautogui.scroll(int(clicks))

    def zoom(self, clicks: int) -> None:
        """Ctrl + wheel (browser zoom).

        The Ctrl key is pressed with SendInput and held ~50 ms around the
        wheel event on a worker thread.  pyautogui.PAUSE is 0 in this app, so
        the old keyDown("ctrl") / scroll() / keyUp("ctrl") sequence was
        injected inside the same millisecond: the target window handles the
        wheel message only after Ctrl was already released, sees no modifier
        and scrolls (or nothing at all) instead of zooming.  Holding Ctrl
        until the wheel has been dispatched fixes that.
        """
        if not clicks:
            return
        if sys.platform == "win32":
            with self._zoom_lock:
                self._zoom_pending += int(clicks)
                self._zoom_wake.set()
            return
        pyautogui.keyDown("ctrl")
        try:
            pyautogui.scroll(int(clicks))
        finally:
            pyautogui.keyUp("ctrl")

    # ── Ctrl+wheel input worker (Windows) ────────────────────────────────
    @staticmethod
    def _win_key(vk: int, up: bool) -> None:
        inp = _INPUT()
        inp.type = _INPUT_KEYBOARD
        inp.ki.wVk = vk
        inp.ki.wScan = 0
        inp.ki.dwFlags = _KEYEVENTF_KEYUP if up else 0
        inp.ki.time = 0
        inp.ki.dwExtraInfo = 0
        ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))

    @staticmethod
    def _win_wheel(notches: int) -> None:
        inp = _INPUT()
        inp.type = _INPUT_MOUSE
        inp.mi.mouseData = (notches * _WHEEL_DELTA) & 0xFFFFFFFF
        inp.mi.dwFlags = _MOUSEEVENTF_WHEEL
        ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))

    def _zoom_worker(self) -> None:
        while True:
            self._zoom_wake.wait()
            self._zoom_wake.clear()
            with self._zoom_lock:
                pending = self._zoom_pending
                self._zoom_pending = 0
            if not pending:
                continue
            try:
                self._win_key(_VK_CONTROL, up=False)
                time.sleep(0.03)            # let the window see Ctrl is down
                sign = 1 if pending > 0 else -1
                left = abs(pending)
                while left > 0:
                    chunk = min(left, 3)    # <= 3 notches per wheel event
                    self._win_wheel(sign * chunk)
                    left -= chunk
                    if left:
                        time.sleep(0.03)
                time.sleep(0.02)            # ...and keep it down while dispatched
            except Exception:
                log.exception("zoom input failed")
            finally:
                try:
                    self._win_key(_VK_CONTROL, up=True)
                except Exception:
                    pass

    def media_play_pause(self) -> None:
        pyautogui.press(MEDIA_KEY)

    def task_view(self) -> None:
        """Open Windows Task View / Task Switcher (Win+Tab)."""
        pyautogui.keyDown("win")
        try:
            pyautogui.press("tab")
        finally:
            pyautogui.keyUp("win")


# ══════════════════════════════════════════════════════════════════════════
#  Hand data
# ══════════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class Hand:
    """A single hand as normalized (x, y) landmark points."""

    points: Sequence[Tuple[float, float]]

    @classmethod
    def from_landmarks(cls, landmarks: Sequence[object]) -> "Hand":
        return cls([(float(p.x), float(p.y)) for p in landmarks])

    def point(self, index: int) -> Tuple[float, float]:
        return self.points[index]

    def distance(self, a: int, b: int) -> float:
        (x1, y1), (x2, y2) = self.points[a], self.points[b]
        return math.hypot(x1 - x2, y1 - y2)

    def hand_scale(self) -> float:
        """Rough hand size, used to make thresholds independent of camera distance."""
        return max(self.distance(WRIST, MIDDLE_MCP), 1e-6)

    def finger_states(self) -> Dict[str, str]:
        """'ext' = straight, 'bent' = curled toward the palm, 'mid' = in between."""
        out: Dict[str, str] = {}
        for name, tip, pip in zip(FINGER_NAMES, FINGER_TIPS, FINGER_PIPS):
            ratio = self.distance(tip, WRIST) / max(self.distance(pip, WRIST), 1e-6)
            if ratio > EXTENDED_RATIO:
                out[name] = "ext"
            elif ratio < BEND_RATIO:
                out[name] = "bent"
            else:
                out[name] = "mid"
        return out

    def is_open_palm(self) -> bool:
        return all(state == "ext" for state in self.finger_states().values())

    def thumb_direction(self) -> int:
        """+1 = thumb points straight up, -1 = straight down, 0 = anything else.

        The thumb must be extended, mostly vertical, and its tip must stick
        out past the knuckles (above the fist for up, below the fist/wrist for
        down) so a folded thumb inside a normal fist never reads as up/down.
        """
        (tx, ty), (mx, my) = self.point(THUMB_TIP), self.point(THUMB_MCP)
        dx, dy = tx - mx, ty - my
        scale = self.hand_scale()
        if math.hypot(dx, dy) / scale < THUMB_MIN_EXTENSION:
            return 0        # thumb folded into the palm
        if abs(dy) < THUMB_MIN_RISE * scale:
            return 0        # not vertical enough
        if abs(dy) < abs(dx) * 1.2:
            return 0        # more sideways than up/down
        knuckle_ys = [self.point(i)[1] for i in KNUCKLES]
        if dy < 0:          # tip above the thumb base: thumb points up
            return 1 if ty < min(knuckle_ys) - THUMB_PROTRUDE * scale else 0
        return -1 if ty > max(max(knuckle_ys), self.point(WRIST)[1]) + THUMB_PROTRUDE * scale else 0

    def thumbs_scroll_direction(self) -> int:
        """+1 = fist with thumb up, -1 = fist with thumb down, 0 = neither."""
        if not all(state == "bent" for state in self.finger_states().values()):
            return 0
        return self.thumb_direction()

    def thumb_extended(self) -> bool:
        """True when the thumb sticks out from the palm (not folded across it)."""
        return self.distance(THUMB_MCP, THUMB_TIP) / self.hand_scale() >= THUMB_MIN_EXTENSION

    def is_taskview_pose(self) -> bool:
        """Middle and ring folded, thumb + index + pinky spread open."""
        states = self.finger_states()
        return (
            states["middle"] == "bent"
            and states["ring"] == "bent"
            and states["index"] == "ext"
            and states["pinky"] == "ext"
            and self.thumb_extended()
        )

    def hand_center(self) -> Tuple[float, float]:
        """Midpoint between wrist and middle knuckle: stable tracking point for hand motion."""
        (wx, wy), (mx, my) = self.point(WRIST), self.point(MIDDLE_MCP)
        return ((wx + mx) * 0.5, (wy + my) * 0.5)

    def is_fist(self) -> bool:
        """A plain clenched fist (thumb folded, not sticking up or down)."""
        return (
            all(state == "bent" for state in self.finger_states().values())
            and self.thumb_direction() == 0
        )

    def pinch_ratio(self) -> float:
        """Thumb tip to pinky tip distance in hand units (small = pinched together)."""
        return self.distance(THUMB_TIP, PINKY_TIP) / self.hand_scale()

    def pinch_middle_ratio(self) -> float:
        """Thumb tip to middle tip distance in hand units (left-click pinch)."""
        return self.distance(THUMB_TIP, MIDDLE_TIP) / self.hand_scale()

    def pinch_ring_ratio(self) -> float:
        """Thumb tip to ring tip distance in hand units (right-click pinch)."""
        return self.distance(THUMB_TIP, RING_TIP) / self.hand_scale()


# ══════════════════════════════════════════════════════════════════════════
#  Smoothing - 1 euro filter (adaptive low pass: steady when slow, quick when fast)
# ══════════════════════════════════════════════════════════════════════════

class _LowPass:
    def __init__(self) -> None:
        self.value: Optional[float] = None

    def __call__(self, value: float, alpha: float) -> float:
        if self.value is None:
            self.value = value
        else:
            self.value = alpha * value + (1.0 - alpha) * self.value
        return self.value

    def reset(self) -> None:
        self.value = None


class OneEuroFilter:
    def __init__(self, min_cutoff: float, beta: float, d_cutoff: float = 1.0) -> None:
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.d_cutoff = d_cutoff
        self._x = _LowPass()
        self._dx = _LowPass()
        self._prev: Optional[float] = None

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2.0 * math.pi * max(cutoff, 1e-6))
        return 1.0 / (1.0 + tau / dt)

    def __call__(self, value: float, dt: float) -> float:
        dt = min(max(dt, 1e-4), 0.2)
        if self._prev is None:
            self._prev = value
            self._dx(0.0, 1.0)
            return self._x(value, 1.0)
        derivative = (value - self._prev) / dt
        self._prev = value
        smoothed_derivative = self._dx(derivative, self._alpha(self.d_cutoff, dt))
        cutoff = self.min_cutoff + self.beta * abs(smoothed_derivative)
        return self._x(value, self._alpha(cutoff, dt))

    def reset(self) -> None:
        self._x.reset()
        self._dx.reset()
        self._prev = None


# ══════════════════════════════════════════════════════════════════════════
#  Gesture engine - all gesture logic, no camera or OpenCV window involved
# ══════════════════════════════════════════════════════════════════════════

class GestureEngine:
    """Turns a stream of hands into relative cursor movement, clicks, scroll, zoom."""

    def __init__(self, mouse: Mouse, hud: Optional["GestureHUD"] = None) -> None:
        self.mouse = mouse
        self._hud = hud
        self._monitors = list(mouse.monitors())
        if not self._monitors:
            self._monitors = [(0, 0, *mouse.virtual_rect()[2:])]
        px, py = mouse.position()
        self.monitor_index = self._monitor_index_at(px, py)

        smoothing = min(max(SMOOTHING, 0.0), 1.0)
        min_cutoff = 8.0 - 7.0 * smoothing
        beta = 6.0 - 4.0 * smoothing
        self._filter_x = OneEuroFilter(min_cutoff, beta)
        self._filter_y = OneEuroFilter(min_cutoff, beta)

        self.gesture = "NO HAND"
        self.paused = False
        self.cursor: Optional[Tuple[float, float]] = None  # normalized current-monitor pos
        self.pinch_ratio = float("nan")

        # relative cursor movement
        self._move_last: Optional[Tuple[float, float]] = None
        self._move_last_time = 0.0
        self._resid_x = 0.0
        self._resid_y = 0.0
        # thumb+pinky pinch toggles the cursor freeze on/off (one pinch = flip)
        self._frozen = False
        self._freeze_pinched = False
        self._freeze_pinch_frames = 0

        # pinch clicks (thumb+middle = left, thumb+ring = right, all three = left hold)
        self._pinch_mid_latched = False
        self._pinch_ring_latched = False
        self._pinch_mid_prev = False
        self._pinch_ring_prev = False
        self._pinch_mid_frames = 0
        self._pinch_ring_frames = 0
        self._left_hold_active = False

        # rest pose snapshot (what the hand looked like right before a press)
        self._rest_base: Optional[Set[str]] = None
        self._rest_ready = False

        # press machine (palm -> fist hand-over only)
        self._press_active = False
        self._press_t0 = 0.0
        self._press_base: Set[str] = set()
        self._press_ready = False
        self._press_dispatched = False
        self._press_kind: Optional[str] = None
        self._press_max_bent: Set[str] = set()

        # thumb up / thumb down scroll
        self._thumb_scroll_dir = 0      # 0 = idle, +1 = scrolling up, -1 = down
        self._thumb_next_at = 0.0
        self._thumb_cand_dir = 0
        self._thumb_cand_since = 0.0
        self._thumb_cand_frames = 0
        # speed ramp driven by hand movement while scrolling
        self._thumb_accel = 0.0         # 0..1 progress toward THUMB_SCROLL_MAX_MULT
        self._thumb_speed = 1.0         # current multiplier (1..THUMB_SCROLL_MAX_MULT)
        self._thumb_last_pos: Optional[Tuple[float, float]] = None
        self._thumb_last_time = 0.0
        self._thumb_vy = 0.0            # smoothed vertical velocity, camera units/sec
        self._thumb_max_logged = False

        # palm-open -> fist
        self._palm_frames = 0
        self._palm_ready = False
        self._fist_active = False
        self._fist_started = 0.0
        self._fist_long_fired = False

        # clicks
        # click cooldowns
        self._last_left_click = -1e9
        self._last_right_click = -1e9
        self._suppress_clicks_until = 0.0
        # buffered left click / double-click pairing
        self._left_pinch_at: Optional[float] = None   # first pinch of a possible pair
        self._pending_left_at: Optional[float] = None  # when to send the buffered click
        self._pending_left_pair = False                # buffered click is the 2nd of a pair

        # middle+ring folded, thumb+index+pinky open = Task View (Win+Tab)
        self._tv_frames = 0
        self._tv_latched = False
        self._last_taskview = -1e9

        # two-palm zoom
        self._two_frames = 0
        self._zoom_active = False
        self._zoom_ref: Optional[float] = None
        self._two_lost_since: Optional[float] = None

        # two-fist monitor switch
        self._fist_pair_frames = 0
        self._fist_pair_armed = True

        # main-hand lock (ignore small far/background hands, keep one hand in control)
        self._main_scale: Optional[float] = None
        self._main_center: Optional[Tuple[float, float]] = None
        self._main_seen = 0.0
        self._switch_frames = 0
        self._switch_center: Optional[Tuple[float, float]] = None
        self._switch_scale = 0.0

    def _monitor_index_at(self, x: float, y: float) -> int:
        for i, (left, top, width, height) in enumerate(self._monitors):
            if left <= x < left + width and top <= y < top + height:
                return i
        return 0  # primary

    def _hud_pulse(self, kind: str, duration: float = 0.8, action: Optional[str] = None) -> None:
        """Transient HUD feedback for one-shot actions (clicks, keys, pause...)."""
        if self._hud is None:
            return
        try:
            self._hud.pulse(kind, action=action, duration=duration)
        except Exception:
            log.debug("hud pulse failed", exc_info=True)

    # ── public ────────────────────────────────────────────────────────────
    def process(self, hands: Sequence[Hand], now: float) -> str:
        """Handle one frame given the detected hands. Returns the current gesture name."""
        self._flush_pending_left(now)
        live = [h for h in hands if h is not None][:2]
        live = self._pick_hands(live, now)

        # ── two fists = switch to the next monitor (edge triggered) ───
        if len(live) >= 2 and all(h.is_fist() for h in live[:2]):
            if self._zoom_active:
                self._zoom_active = False
                self._zoom_ref = None
                self._two_lost_since = None
                log.info("zoom mode off")
            self._two_frames = 0
            self._fist_pair_frames += 1
            if (
                self._fist_pair_frames >= TWO_FIST_CONFIRM_FRAMES
                and self._fist_pair_armed
                and not self.paused
            ):
                self._fist_pair_armed = False  # one switch per clench, release to re-arm
                self._switch_monitor()
            else:
                self._reset_single_state()
            self.gesture = "SWITCH SCREEN"
            return self.gesture
        self._fist_pair_frames = 0
        self._fist_pair_armed = True

        # ── two-palm zoom mode ────────────────────────────────────────
        if self._zoom_active:
            if len(live) >= 2 and all(h.is_open_palm() for h in live[:2]):
                self._two_lost_since = None
                self._zoom_update(live[:2], now)
                self.gesture = "ZOOM"
                return self.gesture
            if self._two_lost_since is None:
                self._two_lost_since = now
            if now - self._two_lost_since < TWO_HAND_RELEASE_SECONDS:
                self.gesture = "ZOOM"
                return self.gesture
            self._zoom_active = False
            self._zoom_ref = None
            self._two_frames = 0
            self._two_lost_since = None
            self._reset_single_state()
            log.info("zoom mode off")

        if len(live) >= 2 and all(h.is_open_palm() for h in live[:2]):
            # both hands open: confirm the zoom entry; while confirming keep the
            # cursor still so entering zoom never nudges it
            self._two_frames += 1
            self._break_move()
            if self._two_frames >= TWO_HAND_CONFIRM_FRAMES and not self.paused:
                self._enter_zoom(live[:2])
                self.gesture = "ZOOM"
                return self.gesture
            self.gesture = "TWO HANDS"
            return self.gesture
        self._two_frames = 0

        if not live:
            self._hand_lost()
            return self.gesture
        # with a second (size-compatible) hand around, the main hand keeps
        # working on its own unless the pair forms a two-hand gesture
        return self._process_single(live[0], now)

    def set_paused(self, paused: bool, now: float) -> None:
        """Pause or resume tracking (long fist or tray menu)."""
        self.paused = paused
        self._cancel_press()
        self._break_move()
        self._palm_frames = 0
        self._palm_ready = False
        self._rest_base = None
        self._rest_ready = False
        self._frozen = False
        self._freeze_pinched = False
        self._freeze_pinch_frames = 0
        self._left_pinch_at = None
        self._pending_left_at = None
        self._pending_left_pair = False
        self._reset_thumb()
        self._reset_pinches()
        self._tv_frames = 0
        self._tv_latched = False
        self._fist_active = False
        self._fist_long_fired = False
        self._suppress_clicks_until = max(self._suppress_clicks_until, now + PAUSE_CLICK_LOCKOUT)
        log.info("tracking %s", "paused" if paused else "resumed")
        self._hud_pulse("pause" if paused else "resume", 1.6 if paused else 1.0)

    def _switch_monitor(self) -> None:
        """Move the cursor to the centre of the next monitor in the cycle."""
        self.monitor_index = (self.monitor_index + 1) % len(self._monitors)
        left, top, width, height = self._monitors[self.monitor_index]
        cx, cy = left + width // 2, top + height // 2
        self.mouse.move_to(cx, cy)
        self._reset_single_state()
        self.cursor = (0.5, 0.5)
        log.info(
            "two fists -> screen %d/%d (%dx%d at %d,%d), cursor centred at (%d,%d)",
            self.monitor_index + 1, len(self._monitors), width, height, left, top, cx, cy,
        )
        self._hud_pulse("switch_screen", 1.1)

    def shutdown(self) -> None:
        """Nothing is ever held down, so nothing to release."""
        pass

    # ── main-hand lock ────────────────────────────────────────────────────
    def _track_switch(self, cand: Tuple[Hand, float, Tuple[float, float]]) -> int:
        """Count stable frames for a would-be new main hand."""
        _hand, scale, center = cand
        same = (
            self._switch_center is not None
            and math.hypot(center[0] - self._switch_center[0],
                           center[1] - self._switch_center[1]) < 0.15
            and abs(scale - self._switch_scale) / max(self._switch_scale, 1e-6) < 0.25
        )
        self._switch_frames = self._switch_frames + 1 if same else 1
        self._switch_center, self._switch_scale = center, scale
        return self._switch_frames

    def _lock_main(self, info: Tuple[Hand, float, Tuple[float, float]], now: float, why: str) -> None:
        """Make this hand the locked main hand."""
        _hand, scale, center = info
        if self._main_scale is not None:
            log.info("main hand switched: %s (palm %.0f px -> %.0f px)",
                     why, self._main_scale * FRAME_WIDTH, scale * FRAME_WIDTH)
        else:
            log.info("main hand locked: %s (palm %.0f px)", why, scale * FRAME_WIDTH)
        self._main_scale = scale
        self._main_center = center
        self._main_seen = now
        self._switch_frames = 0
        self._switch_center = None
        self._reset_single_state()

    def _pick_hands(self, live: List[Hand], now: float) -> List[Hand]:
        """Main-hand lock: ignore small far/background hands and keep one hand in control.

        Rule 1: a hand whose palm is much smaller than the locked main palm is
                ignored completely (not single-hand input, not a second hand).
        Rule 2: among hands of similar size the one nearest to the previous
                main palm stays main; a different hand only takes over after
                the main hand has been gone for MAIN_LOCK_LOST_SECONDS and the
                newcomer has stayed stable for MAIN_SWITCH_FRAMES frames.
        """
        if not live:
            return []
        infos = [(h, h.hand_scale(), h.hand_center()) for h in live]
        if self._main_scale is None or self._main_center is None:
            best = max(infos, key=lambda t: t[1])
            self._lock_main(best, now, "first hand")
            others = [t for t in infos
                      if t is not best and t[1] >= MAIN_SCALE_MIN_RATIO * best[1]]
            return [best[0]] + [t[0] for t in others]

        ref = self._main_scale
        ok = [t for t in infos if MAIN_SCALE_MIN_RATIO * ref <= t[1] <= MAIN_SCALE_MAX_RATIO * ref]
        bigger = [t for t in infos if t[1] > MAIN_SCALE_MAX_RATIO * ref]
        challenger = max(bigger, key=lambda t: t[1]) if bigger else None
        if challenger is not None and self._track_switch(challenger) >= MAIN_SWITCH_FRAMES:
            self._lock_main(challenger, now, "closer hand")
            return [challenger[0]]
        if ok:
            if challenger is None:
                self._switch_frames = 0
                self._switch_center = None
            ok.sort(key=lambda t: math.hypot(t[2][0] - self._main_center[0],
                                             t[2][1] - self._main_center[1]))
            main = ok[0]
            self._main_scale = 0.85 * self._main_scale + 0.15 * main[1]
            self._main_center = main[2]
            self._main_seen = now
            return [t[0] for t in ok[:2]]

        # no size-compatible hand this frame
        if now - self._main_seen < MAIN_LOCK_LOST_SECONDS:
            return []
        # the main hand has been gone for a while: the best remaining hand
        # takes over once it has stayed stable for a few frames
        best = max(infos, key=lambda t: t[1])
        frames = self._switch_frames if best is challenger else self._track_switch(best)
        if frames >= MAIN_SWITCH_FRAMES:
            self._lock_main(best, now, "main hand gone")
            return [best[0]]
        return []

    # ── single hand frame ─────────────────────────────────────────────────
    def _process_single(self, hand: Hand, now: float) -> str:
        states = hand.finger_states()
        bent = {k for k, v in states.items() if v == "bent"}
        all_ext = all(v == "ext" for v in states.values())
        fist_now = len(bent) == 4
        # index + pinky folded = hand is closed (fist or near-fist); the folded
        # thumb then rests right next to the middle/ring tips, so a closed hand
        # must never be read as a thumb pinch (fixes fist vs LEFT HOLD mix-up)
        closed_hand = states["index"] == "bent" and states["pinky"] == "bent"
        # thumb+pinky pinch = toggle the cursor freeze (pinch once on, once off)
        self.pinch_ratio = hand.pinch_ratio()
        if closed_hand:
            self._freeze_pinched = False
            self._freeze_pinch_frames = 0
        elif self._freeze_pinched:
            if self.pinch_ratio > PINCH_PINKY_OFF:
                self._freeze_pinched = False
        elif self.pinch_ratio < PINCH_PINKY_ON:
            self._freeze_pinch_frames += 1
            if self._freeze_pinch_frames >= PINCH_CONFIRM_FRAMES:
                self._freeze_pinched = True
                self._freeze_pinch_frames = 0
                self._toggle_freeze()
        else:
            self._freeze_pinch_frames = 0

        # palm-open bookkeeping (prerequisite for fists)
        if all_ext:
            self._palm_frames += 1
            if self._palm_frames >= PALM_OPEN_FRAMES:
                self._palm_ready = True
        else:
            self._palm_frames = 0
            self._palm_ready = False

        # ── thumb up / thumb down = scroll (takes priority over press/fist)
        if self._update_thumb_scroll(hand, now):
            if self._fist_active:
                # fist turned into a thumb pose: drop the fist without a media key
                self._fist_active = False
                self._fist_long_fired = False
            if self._press_active:
                self._cancel_press()
            self._rest_base = None
            self._rest_ready = False
            self._break_move()
            return self.gesture

        # ── pinch clicks (thumb+middle left / thumb+ring right / all = hold)
        if self._update_pinch_clicks(hand, now, closed_hand):
            if self._fist_active:
                self._fist_active = False
                self._fist_long_fired = False
            if self._press_active:
                self._cancel_press()
            self._rest_base = None
            self._rest_ready = False
            if self._left_hold_active and not self.paused and not self._frozen:
                # left button held = drag: keep following the index fingertip
                # so the cursor moves with the hand while the button stays down
                self._move_step(hand, now)
            else:
                self._break_move()
            return self.gesture

        # ── middle + ring folded, thumb + index + pinky open = Task View ──
        if self._update_taskview(hand, now):
            if self._fist_active:
                self._fist_active = False
                self._fist_long_fired = False
            if self._press_active:
                self._cancel_press()
            self._rest_base = None
            self._rest_ready = False
            self._break_move()
            return self.gesture

        # ── active fist: hold to pause, short hold to media key ───────
        if self._fist_active:
            if fist_now:
                held = now - self._fist_started
                if not self._fist_long_fired and held >= LONG_FIST_SECONDS:
                    self._fist_long_fired = True
                    log.info("long fist %.2fs -> tracking %s", held,
                             "paused" if not self.paused else "resumed")
                    self.set_paused(not self.paused, now)
                self._break_move()
                self.gesture = "PAUSED" if self.paused else "FIST"
                return self.gesture
            held = now - self._fist_started
            if not self._fist_long_fired and held >= SHORT_FIST_MIN_SECONDS:
                self._media(now)
            self._fist_active = False
            self._fist_long_fired = False
            # fall through and handle the release frame normally

        # ── rest poses: cursor movement (blocked while the freeze is on) ──
        if self._freeze_pinched:
            # the toggle pinch itself folds the pinky: the other three open
            # fingers still count as a rest pose so the pinch leaves no trace
            rest = all(states[k] == "ext" for k in ("index", "middle", "ring"))
        else:
            rest = all_ext
        base = {k for k, v in states.items() if v == "ext"}

        if rest:
            if self._press_active:
                self._finish_press(now)
            self._rest_base = base
            self._rest_ready = self._palm_ready

            if self._frozen:
                self._break_move()
                self.gesture = "FROZEN"
            elif all_ext and not self.paused:
                self._move_step(hand, now)
                self.gesture = "MOVE"
            else:
                self._break_move()
                self.gesture = "IDLE"
            return self.gesture

        # ── non-rest pose: a press is in progress ─────────────────────
        self._break_move()
        if not self._press_active and self._rest_base is not None:
            self._press_active = True
            self._press_t0 = now
            self._press_base = set(self._rest_base)
            self._press_ready = self._rest_ready
            self._press_dispatched = False
            self._press_kind = None
            self._press_max_bent = set()
            self._rest_base = None
            self._rest_ready = False

        if self._press_active:
            return self._update_press(states, now)

        self.gesture = "IDLE"
        return self.gesture

    # ── pinch clicks ──────────────────────────────────────────────────────
    def _update_pinch_clicks(self, hand: Hand, now: float, closed_hand: bool = False) -> bool:
        """Thumb+middle pinch = left click, thumb+ring pinch = right click,
        thumb pinching middle+ring together = hold left button down.
        Returns True while any pinch state is active (blocks fist/move).

        Clicks fire on the rising edge of each pinch (latch with hysteresis),
        so releasing and pinching again quickly repeats the click; the other
        pinch never fires while both fingers are pinched.  A closed hand
        (index + pinky folded, i.e. a fist) is never treated as a pinch.
        """
        mid_r = hand.pinch_middle_ratio()
        ring_r = hand.pinch_ring_ratio()
        if closed_hand:
            # a clenched fist puts the folded thumb right next to the middle
            # and ring tips: force the ratios apart so a fist never pinches
            mid_r = ring_r = 9.9
        elif mid_r < PINCH_FINGER_ON and ring_r < PINCH_FINGER_ON and abs(mid_r - ring_r) > PINCH_PAIR_MARGIN:
            # only the closer finger really touches the thumb; the other one
            # merely passes nearby.  Without this a thumb+middle click often
            # tripped the ring latch too and turned into LEFT HOLD (killed
            # double clicks).
            if mid_r < ring_r:
                ring_r = 9.9
            else:
                mid_r = 9.9
        if self._pinch_mid_latched:
            self._pinch_mid_frames = 0
            if mid_r > PINCH_FINGER_OFF:
                self._pinch_mid_latched = False
        elif mid_r < PINCH_FINGER_ON:
            self._pinch_mid_frames += 1
            if self._pinch_mid_frames >= PINCH_CONFIRM_FRAMES:
                self._pinch_mid_latched = True
                self._pinch_mid_frames = 0
        else:
            self._pinch_mid_frames = 0

        if self._pinch_ring_latched:
            self._pinch_ring_frames = 0
            if ring_r > PINCH_FINGER_OFF:
                self._pinch_ring_latched = False
        elif ring_r < PINCH_FINGER_ON:
            self._pinch_ring_frames += 1
            if self._pinch_ring_frames >= PINCH_CONFIRM_FRAMES:
                self._pinch_ring_latched = True
                self._pinch_ring_frames = 0
        else:
            self._pinch_ring_frames = 0

        mid_now = self._pinch_mid_latched
        ring_now = self._pinch_ring_latched
        mid_rise = mid_now and not self._pinch_mid_prev
        ring_rise = ring_now and not self._pinch_ring_prev
        both_now = mid_now and ring_now
        can_act = (not self.paused) and now >= self._suppress_clicks_until

        # both fingers pinched with the thumb = hold the left button
        if both_now:
            if not self._left_hold_active and can_act:
                self._flush_pending_left(now, force=True)
                self._left_hold_active = True
                self.mouse.left_down()
                log.info("left hold start (thumb+middle+ring)")
            self.gesture = "LEFT HOLD"
        else:
            if self._left_hold_active:
                self._left_hold_active = False
                self.mouse.left_up()
                log.info("left hold end")

            if mid_now and mid_rise:
                self.gesture = self._on_left_pinch(now)
            elif ring_now and ring_rise and not mid_now:
                self._flush_pending_left(now, force=True)
                self._right_click(now)
                self.gesture = "RIGHT CLICK"
            else:
                self.gesture = "PINCH" if (mid_now or ring_now) else "IDLE"

        self._pinch_mid_prev = mid_now
        self._pinch_ring_prev = ring_now
        return mid_now or ring_now or self._left_hold_active

    def _reset_pinches(self) -> None:
        """Release a held left button and clear pinch latches (hand lost / pause)."""
        if self._left_hold_active:
            self._left_hold_active = False
            self.mouse.left_up()
            log.info("left hold end")
        self._pinch_mid_latched = False
        self._pinch_ring_latched = False
        self._pinch_mid_prev = False
        self._pinch_ring_prev = False
        self._pinch_mid_frames = 0
        self._pinch_ring_frames = 0

    def _toggle_freeze(self) -> None:
        """Flip the persistent cursor freeze (one thumb+pinky pinch = one flip).

        While frozen only cursor movement is blocked; clicks, left hold,
        scroll, fist/media/pause, task view and zoom all keep working.
        """
        self._frozen = not self._frozen
        self._break_move()
        log.info("cursor freeze %s (thumb+pinky pinch)", "on" if self._frozen else "off")
        self._hud_pulse("freeze" if self._frozen else "resume", 1.2)

    # ── middle+ring folded = Task View (Win+Tab) ──────────────────────────
    def _update_taskview(self, hand: Hand, now: float) -> bool:
        """Middle + ring folded, thumb + index + pinky spread = Windows+Tab.

        Fires once per pose (must hold TASKVIEW_CONFIRM_FRAMES frames, release
        the pose to re-arm).  Returns True while the pose is active so cursor
        movement and the press machine are skipped.
        """
        if not hand.is_taskview_pose():
            self._tv_frames = 0
            self._tv_latched = False
            return False
        self._tv_frames += 1
        if (
            not self._tv_latched
            and self._tv_frames >= TASKVIEW_CONFIRM_FRAMES
            and not self.paused
            and now >= self._suppress_clicks_until
            and now - self._last_taskview >= TASKVIEW_COOLDOWN
        ):
            self._tv_latched = True
            self._last_taskview = now
            self.mouse.task_view()
            log.info("task view (middle+ring folded)")
            self._hud_pulse("taskview", 1.1)
        self.gesture = "TASK VIEW"
        return True

    # ── thumb up / thumb down scroll ──────────────────────────────────────
    def _update_thumb_scroll(self, hand: Hand, now: float) -> bool:
        """Drive the thumb-up/thumb-down scroll. Returns True while the frame
        belongs to this gesture (so press / fist / cursor movement are skipped).

        Start: thumb held up (or down) for THUMB_HOLD_SECONDS, then one scroll
        burst immediately and another every THUMB_SCROLL_INTERVAL while held.
        Speed ramp: moving the hand in the scroll direction (up while the thumb
        points up, down while it points down) raises the multiplier from 1x
        toward THUMB_SCROLL_MAX_MULT; stopping the hand keeps the current
        multiplier without accelerating further; moving backwards lowers it.
        Stop: the instant the thumb pose disappears, changes direction, or the
        hand leaves the frame (reset) - no trailing bursts.
        """
        thumb_dir = hand.thumbs_scroll_direction()
        if self._thumb_scroll_dir != 0:
            if thumb_dir == self._thumb_scroll_dir:
                self._update_thumb_speed(hand, now)
                if now >= self._thumb_next_at:
                    if not self.paused and now >= self._suppress_clicks_until:
                        direction = self._thumb_scroll_dir * (-1 if THUMB_INVERT else 1)
                        step = max(1, int(round(THUMB_SCROLL_STEP * self._thumb_speed)))
                        self.mouse.scroll(int(direction * step))
                    self._thumb_next_at = now + THUMB_SCROLL_INTERVAL
                self.gesture = "SCROLL UP" if self._thumb_scroll_dir > 0 else "SCROLL DOWN"
                return True
            log.info("thumb scroll stop")
            self._reset_thumb()
            # fall through: the same frame may start the opposite direction

        if thumb_dir != 0:
            if self._thumb_cand_dir == thumb_dir:
                self._thumb_cand_frames += 1
            else:
                self._thumb_cand_dir = thumb_dir
                self._thumb_cand_frames = 1
                self._thumb_cand_since = now
            if (
                self._thumb_cand_frames >= THUMB_CONFIRM_FRAMES
                and now - self._thumb_cand_since >= THUMB_HOLD_SECONDS
            ):
                self._thumb_scroll_dir = thumb_dir
                self._thumb_next_at = now + THUMB_SCROLL_INTERVAL
                self._thumb_accel = 0.0
                self._thumb_speed = 1.0
                self._thumb_vy = 0.0
                self._thumb_last_pos = hand.hand_center()
                self._thumb_last_time = now
                self._thumb_max_logged = False
                if not self.paused and now >= self._suppress_clicks_until:
                    direction = thumb_dir * (-1 if THUMB_INVERT else 1)
                    self.mouse.scroll(int(direction * THUMB_SCROLL_STEP))
                label = "up" if thumb_dir > 0 else "down"
                log.info("thumb %s held %.2fs -> scroll %s",
                         label, now - self._thumb_cand_since, label)
                self.gesture = "SCROLL UP" if thumb_dir > 0 else "SCROLL DOWN"
                return True
            self.gesture = "THUMB UP..." if thumb_dir > 0 else "THUMB DOWN..."
            return True

        self._thumb_cand_dir = 0
        self._thumb_cand_frames = 0
        return False

    def _update_thumb_speed(self, hand: Hand, now: float) -> None:
        """Ramp the scroll multiplier from hand movement along the scroll direction.

        Hand position is tracked at the palm centre (wrist/middle-knuckle
        midpoint) in normalized camera coordinates; image y grows downwards.
        """
        pos = hand.hand_center()
        if self._thumb_last_pos is None:
            self._thumb_last_pos = pos
            self._thumb_last_time = now
            return
        dt = now - self._thumb_last_time
        if dt <= 1e-4:
            return
        dt = min(dt, 0.25)
        dy = pos[1] - self._thumb_last_pos[1]
        self._thumb_last_pos = pos
        self._thumb_last_time = now
        raw_vy = dy / dt
        alpha = 1.0 - math.exp(-dt / 0.08)   # ~0.34 at 30 fps
        self._thumb_vy += (raw_vy - self._thumb_vy) * alpha

        # positive = hand travelling the same way as the scroll (up for thumb up)
        along = -self._thumb_vy * self._thumb_scroll_dir
        if abs(along) <= THUMB_MOVE_SPEED_MIN:
            return                            # standing still: hold speed, no more ramp
        rate = max(
            THUMB_ACCEL_RATE_MIN,
            min(THUMB_ACCEL_RATE_MAX, abs(along) / THUMB_ACCEL_SPEED_REF),
        )
        delta = dt / THUMB_ACCEL_SECONDS * rate
        if along > 0:
            self._thumb_accel = min(1.0, self._thumb_accel + delta)
        else:
            self._thumb_accel = max(0.0, self._thumb_accel - delta)
        self._thumb_speed = 1.0 + (THUMB_SCROLL_MAX_MULT - 1.0) * self._thumb_accel
        if not self._thumb_max_logged and self._thumb_accel >= 1.0:
            self._thumb_max_logged = True
            log.info("thumb scroll speed max %.1fx", self._thumb_speed)

    def _reset_thumb(self) -> None:
        if self._thumb_scroll_dir != 0:
            log.info("thumb scroll stop")
        self._thumb_scroll_dir = 0
        self._thumb_next_at = 0.0
        self._thumb_cand_dir = 0
        self._thumb_cand_frames = 0
        self._thumb_cand_since = 0.0
        self._thumb_accel = 0.0
        self._thumb_speed = 1.0
        self._thumb_last_pos = None
        self._thumb_last_time = 0.0
        self._thumb_vy = 0.0
        self._thumb_max_logged = False

    # ── press machine ─────────────────────────────────────────────────────
    def _update_press(self, states: Dict[str, str], now: float) -> str:
        cur_bent = {k for k, v in states.items() if v == "bent"}
        newly = self._press_base & cur_bent
        self._press_max_bent |= newly
        elapsed = now - self._press_t0

        if not self._press_dispatched:
            if elapsed >= PRESS_CONFIRM_SECONDS:
                waiting = any(
                    states[f] == "mid" for f in self._press_base if f not in cur_bent
                )
                if waiting and elapsed < PRESS_CONFIRM_SECONDS + PRESS_EXTRA_WAIT_SECONDS:
                    self.gesture = "PRESS..."
                    return self.gesture
                self._dispatch_press(newly, now)
            if not self._press_active:      # fist dispatch handed over
                return self.gesture
            if not self._press_dispatched:
                self.gesture = "PRESS..."
                return self.gesture

        kind = self._press_kind
        if kind == "fist":
            self.gesture = "FIST"
        else:
            self.gesture = "IGNORE"
        return self.gesture

    def _dispatch_press(self, newly: Set[str], now: float) -> None:
        self._press_dispatched = True
        if newly == FOUR_FINGERS and self._press_ready:
            self._press_kind = "fist"
            self._fist_active = True
            self._fist_started = now
            self._fist_long_fired = False
            # the press machine hands over to the fist branch
            self._press_active = False
            self._press_base = set()
            self._press_dispatched = False
            self._press_kind = None
            self.gesture = "FIST"
            log.info("fist started")
        else:
            self._press_kind = "ignore"
            self.gesture = "IGNORE"
            log.info("press ignored: %s", sorted(newly))

    def _finish_press(self, now: float) -> None:
        """Called when the hand returns to a rest pose."""
        self._cancel_press()

    def _cancel_press(self) -> None:
        self._press_active = False
        self._press_dispatched = False
        self._press_kind = None
        self._press_base = set()
        self._press_max_bent = set()

    # ── actions ───────────────────────────────────────────────────────────
    @staticmethod
    def _double_click_window() -> float:
        """Seconds within which a second left pinch still counts as a double click.

        The OS double-click time (default 0.5 s) plus the single-click buffer:
        a second pinch arriving that late still lands inside the OS window.
        """
        try:
            ms = ctypes.windll.user32.GetDoubleClickTime()
        except Exception:
            ms = 500
        return max(0.2, ms / 1000.0) + LEFT_CLICK_DELAY

    def _on_left_pinch(self, now: float) -> str:
        """A thumb+middle pinch just started: buffer a single click briefly so a
        quick second pinch can still become a real double click.  Returns the
        gesture name to show."""
        if self._left_pinch_at is not None and now - self._left_pinch_at <= self._double_click_window():
            self._left_pinch_at = None
            if self._pending_left_at is not None:
                # first click is still buffered: send both clicks back to back
                self._pending_left_at = None
                self._pending_left_pair = False
                self._double_click(now)
            else:
                # first click already went out: send the second one right away,
                # keeping a minimum gap so the OS reads it as a double click
                self._pending_left_at = max(now, self._last_left_click + MIN_DOUBLE_GAP)
                self._pending_left_pair = True
            return "DOUBLE CLICK"
        # first pinch: hold the single click back for a short moment
        self._left_pinch_at = now
        self._pending_left_at = now + LEFT_CLICK_DELAY
        self._pending_left_pair = False
        return "LEFT CLICK"

    def _flush_pending_left(self, now: float, force: bool = False) -> None:
        """Send the buffered left click once its short delay has passed."""
        if self._pending_left_at is None:
            return
        if not force and now < self._pending_left_at:
            return
        pair = self._pending_left_pair
        self._pending_left_at = None
        self._pending_left_pair = False
        self._left_click(now, force=pair or force)

    def _left_click(self, now: float, force: bool = False) -> bool:
        if self.paused or now < self._suppress_clicks_until:
            return False
        if not force and now - self._last_left_click < LEFT_CLICK_COOLDOWN:
            return False
        self.mouse.left_click()
        self._last_left_click = now
        log.info("left click")
        self._hud_pulse("left_click", 0.8)
        return True

    def _double_click(self, now: float) -> bool:
        if self.paused or now < self._suppress_clicks_until:
            return False
        self.mouse.double_click()
        self._last_left_click = now
        log.info("double click")
        self._hud_pulse("left_click", 0.9)
        return True

    def _right_click(self, now: float) -> bool:
        if self.paused or now < self._suppress_clicks_until:
            return False
        if now - self._last_right_click < RIGHT_CLICK_COOLDOWN:
            return False
        self.mouse.right_click()
        self._last_right_click = now
        log.info("right click")
        self._hud_pulse("right_click", 0.8)
        return True

    def _media(self, now: float) -> bool:
        if self.paused or now < self._suppress_clicks_until:
            return False
        self.mouse.media_play_pause()
        log.info("short fist -> media play/pause (%s)", MEDIA_KEY)
        self._hud_pulse("space", 0.95)
        return True

    # ── relative cursor ───────────────────────────────────────────────────
    def _move_step(self, hand: Hand, now: float) -> None:
        x, y = hand.point(INDEX_TIP)
        if self._move_last is None:
            # (re)anchor on the current fingertip: cursor stays where it is
            self._filter_x.reset()
            self._filter_y.reset()
            fx = self._filter_x(x, 1.0 / 30.0)
            fy = self._filter_y(y, 1.0 / 30.0)
            self._move_last = (fx, fy)
            self._move_last_time = now
            self._resid_x = 0.0
            self._resid_y = 0.0
            return

        dt = min(max(now - self._move_last_time, 1e-3), 0.2)
        self._move_last_time = now
        fx = self._filter_x(x, dt)
        fy = self._filter_y(y, dt)
        last_x, last_y = self._move_last
        if math.hypot(fx - last_x, fy - last_y) < MOVE_DEADZONE:
            # Hand is still: absorb camera jitter around the anchor. The anchor
            # is NOT moved, so a real slow drift still accumulates and moves.
            return
        self._move_last = (fx, fy)

        ax0, ay0, ax1, ay1 = ACTIVE_REGION
        _, _, screen_w, screen_h = self._monitors[self.monitor_index]
        gain_x = screen_w / max(ax1 - ax0, 1e-6) * SENSITIVITY
        gain_y = screen_h / max(ay1 - ay0, 1e-6) * SENSITIVITY
        self._resid_x += (fx - last_x) * gain_x
        self._resid_y += (fy - last_y) * gain_y * (-1.0 if INVERT_Y else 1.0)

        mx = int(round(self._resid_x))
        my = int(round(self._resid_y))
        if mx != 0 or my != 0:
            self._resid_x -= mx
            self._resid_y -= my
            self.mouse.move_by(mx, my)

        left, top, _, _ = self._monitors[self.monitor_index]
        px, py = self.mouse.position()
        self.cursor = (
            min(1.0, max(0.0, (px - left) / max(screen_w, 1))),
            min(1.0, max(0.0, (py - top) / max(screen_h, 1))),
        )

    def _break_move(self) -> None:
        if self._move_last is not None:
            self._filter_x.reset()
            self._filter_y.reset()
        self._move_last = None
        self._resid_x = 0.0
        self._resid_y = 0.0

    # ── two-palm zoom ─────────────────────────────────────────────────────
    def _palm_center(self, hand: Hand) -> Tuple[float, float]:
        wx, wy = hand.point(WRIST)
        mx, my = hand.point(MIDDLE_MCP)
        return ((wx + mx) * 0.5 * FRAME_WIDTH, (wy + my) * 0.5 * FRAME_HEIGHT)

    def _enter_zoom(self, hands: Sequence[Hand]) -> None:
        self._zoom_active = True
        self._two_lost_since = None
        self._reset_single_state()
        c1 = self._palm_center(hands[0])
        c2 = self._palm_center(hands[1])
        self._zoom_ref = max(math.hypot(c2[0] - c1[0], c2[1] - c1[1]), 1e-4)
        log.info("zoom mode on (palm distance %.0f px)", self._zoom_ref)

    def _zoom_update(self, hands: Sequence[Hand], now: float) -> None:
        c1 = self._palm_center(hands[0])
        c2 = self._palm_center(hands[1])
        d = math.hypot(c2[0] - c1[0], c2[1] - c1[1])
        if self._zoom_ref is None or self._zoom_ref <= 0.0:
            self._zoom_ref = max(d, 1e-4)
            return
        if d <= 0.0:
            return
        # At most one wheel notch per frame, re-anchored to the measured
        # distance: a big spread takes several frames instead of a wild burst,
        # and hand-tracking jitter below ZOOM_STEP_RATIO fires nothing.
        if d >= self._zoom_ref * (1.0 + ZOOM_STEP_RATIO):
            self._zoom_ref = d
            self.mouse.zoom(1)      # palms spread apart = zoom in
            log.info("zoom in (distance %.0f px)", d)
        elif d <= self._zoom_ref / (1.0 + ZOOM_STEP_RATIO):
            self._zoom_ref = d
            self.mouse.zoom(-1)     # palms move together = zoom out
            log.info("zoom out (distance %.0f px)", d)

    # ── resets ────────────────────────────────────────────────────────────
    def _reset_single_state(self) -> None:
        self._break_move()
        self._cancel_press()
        self._reset_thumb()
        self._reset_pinches()
        self._tv_frames = 0
        self._tv_latched = False
        self._fist_active = False
        self._fist_started = 0.0
        self._fist_long_fired = False
        self._palm_frames = 0
        self._palm_ready = False
        self._rest_base = None
        self._rest_ready = False
        self._freeze_pinched = False
        self._freeze_pinch_frames = 0

    def _hand_lost(self) -> None:
        self._reset_single_state()
        self._two_frames = 0
        self.gesture = "PAUSED" if self.paused else "NO HAND"


# ══════════════════════════════════════════════════════════════════════════
#  Preview window
# ══════════════════════════════════════════════════════════════════════════

def _draw_preview(frame, engine: GestureEngine, hand_landmarks, fps: float) -> None:
    height, width = frame.shape[:2]

    x0, y0, x1, y1 = ACTIVE_REGION
    cv2.rectangle(
        frame,
        (int(x0 * width), int(y0 * height)),
        (int(x1 * width), int(y1 * height)),
        (90, 200, 140),
        1,
    )

    if SHOW_LANDMARKS and hand_landmarks:
        for landmarks in hand_landmarks:
            mp.solutions.drawing_utils.draw_landmarks(
                frame,
                landmarks,
                mp.solutions.hands.HAND_CONNECTIONS,
                mp.solutions.drawing_styles.get_default_hand_landmarks_style(),
                mp.solutions.drawing_styles.get_default_hand_connections_style(),
            )

    if engine.cursor is not None:
        cx, cy = int(engine.cursor[0] * width), int(engine.cursor[1] * height)
        cv2.circle(frame, (cx, cy), 6, (0, 255, 255), 2)

    overlay = frame.copy()
    cv2.rectangle(overlay, (0, 0), (width, 56), (25, 25, 25), -1)
    cv2.addWeighted(overlay, 0.6, frame, 0.4, 0, frame)

    if engine.paused:
        label, colour = "PAUSED", (0, 140, 255)
    elif engine.gesture == "NO HAND":
        label, colour = "NO HAND", (180, 180, 180)
    else:
        label, colour = engine.gesture, (0, 255, 120)

    cv2.putText(frame, label, (12, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.72, colour, 2, cv2.LINE_AA)
    cv2.putText(
        frame,
        f"{fps:4.0f} FPS | palm/index=move | pinky pinch=freeze on/off | thumb+middle=left | thumb+ring=right | all 3=left hold | thumb up/down=scroll | fold mid+ring=task view | palm>fist=media/pause | 2 fists=next screen | 2 palms=zoom",
        (12, 48),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.33,
        (215, 215, 215),
        1,
        cv2.LINE_AA,
    )

    if engine.paused:
        text = "TRACKING PAUSED"
        size = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.8, 2)[0]
        cv2.putText(
            frame,
            text,
            ((width - size[0]) // 2, height // 2),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.8,
            (0, 140, 255),
            2,
            cv2.LINE_AA,
        )


# ══════════════════════════════════════════════════════════════════════════
#  Tray icon - the app's only always-visible control
# ══════════════════════════════════════════════════════════════════════════

def _tray_image(paused: bool) -> "Image.Image":
    """App icon (yellow tile + hand, app_icon.png); paused dims it and adds pause bars."""
    size = 64
    path = Path(__file__).resolve().parent / "app_icon.png"
    try:
        with Image.open(path) as im:
            image = im.convert("RGBA").resize((size, size), Image.LANCZOS)
    except OSError:
        image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        ImageDraw.Draw(image).rounded_rectangle((2, 2, size - 3, size - 3), 14, fill=(255, 214, 90, 255))
    if paused:
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((2, 2, size - 3, size - 3), 14, fill=(40, 30, 20, 105))
        draw.rounded_rectangle((20, 18, 29, 46), 3, fill=(255, 255, 255, 255))
        draw.rounded_rectangle((35, 18, 44, 46), 3, fill=(255, 255, 255, 255))
    return image


class AgentState:
    """State shared between the tray thread and the tracking loop."""

    def __init__(self) -> None:
        self.preview = PREVIEW_ON_START
        self.hud = GESTURE_HUD_ON_START
        self.stop = threading.Event()


def _refresh_tray(icon: "pystray.Icon", engine: GestureEngine, state: AgentState) -> None:
    """Keep the icon colour, tooltip and (dynamic) menu labels in sync."""
    try:
        icon.icon = _tray_image(engine.paused)
        icon.title = "指·标 - paused" if engine.paused else "指·标 - tracking"
        icon.update_menu()
    except Exception:  # tray backends differ; never let cosmetic updates kill tracking
        log.debug("tray refresh failed", exc_info=True)


def _notify(icon: "pystray.Icon", message: str) -> None:
    try:
        icon.notify(message, "指·标")
    except Exception:
        log.debug("tray notification failed", exc_info=True)


def _start_tray(engine: GestureEngine, state: AgentState) -> "pystray.Icon":
    def toggle_pause(icon, item) -> None:
        engine.set_paused(not engine.paused, time.monotonic())
        _refresh_tray(icon, engine, state)

    def toggle_preview(icon, item) -> None:
        state.preview = not state.preview
        _refresh_tray(icon, engine, state)

    def toggle_hud(icon, item) -> None:
        state.hud = not state.hud
        _refresh_tray(icon, engine, state)

    def quit_app(icon, item) -> None:
        state.stop.set()
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem(
            lambda item: "Resume tracking" if engine.paused else "Pause tracking",
            toggle_pause,
            default=True,  # left-clicking the tray icon pauses/resumes
        ),
        pystray.MenuItem(
            lambda item: "Hide preview" if state.preview else "Show preview",
            toggle_preview,
        ),
        pystray.MenuItem(
            lambda item: "Hide gesture HUD" if state.hud else "Show gesture HUD",
            toggle_hud,
        ),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit 指·标", quit_app),
    )
    icon = pystray.Icon(
        "finger-cursor",
        _tray_image(engine.paused),
        "指·标 - paused" if engine.paused else "指·标 - tracking",
        menu,
    )
    threading.Thread(target=icon.run, name="tray", daemon=True).start()
    return icon


# ══════════════════════════════════════════════════════════════════════════
#  Gesture HUD state mapping
# ══════════════════════════════════════════════════════════════════════════

def _hud_state(engine: GestureEngine) -> Tuple[Optional[str], Optional[str]]:
    """Map what the engine is doing right now to a persistent HUD entry.

    Only poses that last a while are handled here; one-shot actions (clicks,
    space, task view, pause, screen switch) are pulsed from inside the engine.
    """
    if engine.paused:
        return None, None
    gesture = engine.gesture
    if gesture == "MOVE":
        return "move", None
    if engine._frozen:
        return "freeze", None
    if gesture == "FIST":
        return "fist_hold", None
    if gesture == "LEFT HOLD":
        return "left_hold", None
    if gesture == "ZOOM":
        return "zoom", None
    if gesture in ("SCROLL UP", "SCROLL DOWN"):
        speed = getattr(engine, "_thumb_speed", 1.0)
        if speed >= 1.08:
            arrow = "向上滚动" if gesture == "SCROLL UP" else "向下滚动"
            return ("scroll_up" if gesture == "SCROLL UP" else "scroll_down"), f"{arrow} ×{speed:.1f}"
        return ("scroll_up" if gesture == "SCROLL UP" else "scroll_down"), None
    return None, None


# ══════════════════════════════════════════════════════════════════════════
#  Entry point
# ══════════════════════════════════════════════════════════════════════════

def _pin_window_on_top() -> None:
    """Keep the preview visible while the pointer is busy on other windows."""
    try:
        cv2.setWindowProperty(PREVIEW_WINDOW_NAME, cv2.WND_PROP_TOPMOST, 1)
    except cv2.error:
        pass  # not every OpenCV backend supports this; Q then needs a click on the preview


def _window_closed() -> bool:
    try:
        return cv2.getWindowProperty(PREVIEW_WINDOW_NAME, cv2.WND_PROP_VISIBLE) < 1
    except cv2.error:
        return True


def _close_preview() -> None:
    try:
        cv2.destroyWindow(PREVIEW_WINDOW_NAME)
    except cv2.error:
        pass


def _open_capture(index: int) -> "cv2.VideoCapture":
    if sys.platform == "win32":
        # Media Foundation first: the DirectShow backend throttles some webcams to
        # about 20 fps, which makes the cursor feel sluggish. DirectShow is kept as
        # a fallback for cameras Media Foundation refuses to open.
        backends: List[int] = [cv2.CAP_MSMF, cv2.CAP_DSHOW]
    else:
        backends = [cv2.CAP_ANY]

    for backend in backends:
        capture = cv2.VideoCapture(index, backend)
        if capture.isOpened():
            capture.set(cv2.CAP_PROP_FRAME_WIDTH, FRAME_WIDTH)
            capture.set(cv2.CAP_PROP_FRAME_HEIGHT, FRAME_HEIGHT)
            capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            # Some backends open happily and then never deliver a frame; make sure
            # this camera is actually usable before committing to it.
            for _ in range(3):
                ok, _frame = capture.read()
                if ok:
                    return capture
        capture.release()

    raise RuntimeError(
        f"No webcam could be opened at CAMERA_INDEX={index}. "
        "Close other apps that use the camera, or change CAMERA_INDEX in the config."
    )


def main() -> int:
    _setup_logging()
    log.info("starting 指·标 v6 - based on Gesture Mouse (MIT)")

    mouse = Win32Mouse()
    hud = None
    if SHOW_GESTURE_HUD:
        if GestureHUD is None:
            log.warning("gesture HUD unavailable (hud_overlay/Pillow missing) - continuing without it")
        else:
            try:
                hud = GestureHUD()
                log.info("gesture HUD ready (scale %.2f)", hud._scale)
            except Exception:
                log.exception("gesture HUD failed to start - continuing without it")
                hud = None
    engine = GestureEngine(mouse, hud=hud)
    state = AgentState()
    icon = _start_tray(engine, state)
    log.info(
        "monitors %s, cursor on screen %d, preview %s, hud %s",
        engine._monitors, engine.monitor_index + 1,
        "on" if state.preview else "off",
        "on" if (hud is not None and state.hud) else "off",
    )

    capture = None
    window_visible = False
    window_pinned = False
    camera_problem_reported = False

    fps = 0.0
    last_frame_time: Optional[float] = None
    hands_module = mp.solutions.hands

    try:
        with hands_module.Hands(
            static_image_mode=False,
            max_num_hands=MAX_NUM_HANDS,
            model_complexity=MODEL_COMPLEXITY,
            min_detection_confidence=MIN_DETECTION_CONFIDENCE,
            min_tracking_confidence=MIN_TRACKING_CONFIDENCE,
        ) as hands:
            while not state.stop.is_set():
                # ── camera: open, and reopen if it disappears at runtime ──
                if capture is None:
                    try:
                        capture = _open_capture(CAMERA_INDEX)
                    except (RuntimeError, cv2.error) as exc:
                        log.error("camera unavailable: %s", exc)
                        if not camera_problem_reported:
                            _notify(icon, "No webcam found - retrying every few seconds.")
                            camera_problem_reported = True
                        if state.stop.wait(CAMERA_RETRY_SECONDS):
                            break
                        continue
                    if camera_problem_reported:
                        _notify(icon, "Camera reconnected.")
                        camera_problem_reported = False
                    log.info("camera %d open", CAMERA_INDEX)

                ok, frame = capture.read()
                if not ok or frame is None:
                    log.warning("camera stream lost, reconnecting")
                    capture.release()
                    capture = None
                    engine.process([], time.monotonic())  # reset state
                    if state.stop.wait(1.0):
                        break
                    continue

                # ── track one frame ───────────────────────────────────────
                if (frame.shape[1], frame.shape[0]) != (FRAME_WIDTH, FRAME_HEIGHT):
                    frame = cv2.resize(frame, (FRAME_WIDTH, FRAME_HEIGHT))
                if MIRROR_CAMERA:
                    frame = cv2.flip(frame, 1)

                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                rgb.flags.writeable = False
                results = hands.process(rgb)

                hand_landmarks = list(results.multi_hand_landmarks or [])
                hand_objects = [
                    Hand.from_landmarks(hl.landmark) for hl in hand_landmarks[:MAX_NUM_HANDS]
                ]

                now = time.monotonic()
                if last_frame_time is not None:
                    fps = 0.9 * fps + 0.1 * (1.0 / max(now - last_frame_time, 1e-6))
                last_frame_time = now

                engine.process(hand_objects, now)

                # ── floating gesture HUD (persistent states; pulses come from the engine) ──
                if hud is not None:
                    try:
                        hud.set_enabled(state.hud)
                        hud_kind, hud_action = _hud_state(engine)
                        hud.set_state(hud_kind, hud_action)
                    except Exception:
                        log.debug("hud update failed", exc_info=True)

                # ── preview, toggled from the tray (never from the tray thread) ──
                if state.preview != window_visible:
                    window_visible = state.preview
                    if window_visible:
                        log.info("preview shown")
                    else:
                        _close_preview()
                        window_pinned = False
                        log.info("preview hidden")

                if window_visible:
                    _draw_preview(frame, engine, hand_landmarks, fps)
                    cv2.imshow(PREVIEW_WINDOW_NAME, frame)
                    if not window_pinned:
                        _pin_window_on_top()
                        window_pinned = True

                key = cv2.waitKey(1) & 0xFF
                if key in (ord("q"), 27):
                    log.info("quit from preview window")
                    break
                if window_visible and _window_closed():
                    # closing the preview only hides it; tracking continues in the tray
                    state.preview = False
                    _refresh_tray(icon, engine, state)
    except KeyboardInterrupt:
        log.info("interrupted")
    except Exception:
        # Started with pythonw there is no console, so a traceback would vanish.
        log.exception("fatal error, stopping")
        _notify(icon, "指·标 stopped after an error - see finger_cursor.log")
        return 1
    finally:
        engine.shutdown()
        if hud is not None:
            try:
                hud.close()
            except Exception:
                pass
        if capture is not None:
            capture.release()
        try:
            cv2.destroyAllWindows()
            cv2.waitKey(1)  # let the backend actually remove the window before we exit
        except cv2.error:
            pass
        icon.stop()
        log.info("stopped")

    return 0


if __name__ == "__main__":
    sys.exit(main())
