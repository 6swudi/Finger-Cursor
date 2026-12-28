"""Dry-run verification for 指·标 v6 (no camera, no real mouse).

Covers: relative cursor on the CURRENT screen (one sweep = one screen),
re-anchor (no jump back), pinch clicks (thumb+middle = left, thumb+ring =
right, thumb pinching middle+ring = left hold, quick repeated pinches,
single-frame noise, cooldown), thumb+pinky freeze, old index/3-finger/2-finger
press gestures removed, thumb up / thumb down scroll (0.2s hold, 20 per burst base,
speed ramp from hand movement, hold when stopped, immediate stop, flip, noise), palm->fist media & pause, fist gate, two-palm
zoom, two-fist screen switch cycle, two-handed blocking.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import finger_cursor as gm

FACTOR = {"ext": 1.30, "mid": 1.0, "bent": 0.70}
CFG = {
    "index": (0.44, 0.30, gm.INDEX_PIP, gm.INDEX_TIP),
    "middle": (0.50, 0.32, gm.MIDDLE_PIP, gm.MIDDLE_TIP),
    "ring": (0.54, 0.30, gm.RING_PIP, gm.RING_TIP),
    "pinky": (0.58, 0.26, gm.PINKY_PIP, gm.PINKY_TIP),
}
THUMB = {
    "side": (0.32, 0.72),    # extended sideways, not vertical -> direction 0
    "fold": (0.40, 0.72),    # folded against the palm -> not extended
    "up": (0.42, 0.54),      # fist with thumb straight up
    "down": (0.42, 0.98),    # fist with thumb straight down
}
PINCH_POINT = (0.50, 0.68)


def make_hand(index="ext", middle="ext", ring="ext", pinky="ext",
              pinch=False, pinch_mid=False, pinch_ring=False, pinch_all=False,
              thumb="side", tip_dx=0.0, tip_dy=0.0, shift_x=0.0):
    """Synthetic 21-landmark hand.

    Finger states: 'ext' (straight), 'bent' (curled), 'mid' (halfway).
    thumb: 'side' / 'fold' / 'up' / 'down' (see THUMB).
    pinch=True: thumb tip + pinky tip together (freeze cursor).
    pinch_mid / pinch_ring / pinch_all: thumb tip + those finger tips together.
    tip_dx / tip_dy move the index fingertip (for cursor tests).
    """
    states = {"index": index, "middle": middle, "ring": ring, "pinky": pinky}
    pts = [(0.5 + shift_x, 0.9)] * 21
    for name, (ox, dp, pip, tip) in CFG.items():
        f = FACTOR[states[name]]
        x = ox + shift_x
        pts[pip] = (x, 0.9 - dp)
        tx, ty = x, 0.9 - dp * f
        if name == "index":
            tx += tip_dx
            ty += tip_dy
        pts[tip] = (tx, ty)
    pts[gm.MIDDLE_MCP] = (0.5 + shift_x, 0.72)
    pts[5] = (0.44 + shift_x, 0.72)    # index MCP
    pts[13] = (0.54 + shift_x, 0.72)   # ring MCP
    pts[17] = (0.58 + shift_x, 0.74)   # pinky MCP
    pts[gm.THUMB_MCP] = (0.42 + shift_x, 0.76)
    thx, thy = THUMB[thumb]
    pts[gm.THUMB_TIP] = (thx + shift_x, thy)

    targets = []
    if pinch:
        targets.append(gm.PINKY_TIP)
    if pinch_mid:
        targets.append(gm.MIDDLE_TIP)
    if pinch_ring:
        targets.append(gm.RING_TIP)
    if pinch_all:
        targets += [gm.MIDDLE_TIP, gm.RING_TIP]
    if targets:
        p = (PINCH_POINT[0] + shift_x, PINCH_POINT[1])
        for t in targets:
            pts[t] = p
        pts[gm.THUMB_TIP] = p
    return gm.Hand(pts)


def scaled_hand(hand, k, shift_x=0.0):
    """Same hand shape scaled by k around its wrist, optionally moved sideways."""
    wx, wy = hand.points[gm.WRIST]
    pts = [((x - wx) * k + wx + shift_x, (y - wy) * k + wy) for x, y in hand.points]
    return gm.Hand(pts)


def ring_near(hand, ratio=0.30):
    """Copy of hand with the ring tip placed `ratio` hand-units from the thumb tip
    (just inside the pinch threshold, like a stray ring finger during a click)."""
    pts = list(hand.points)
    tx, ty = pts[gm.THUMB_TIP]
    d = ratio * hand.hand_scale()
    pts[gm.RING_TIP] = (tx + d * 0.83, ty + d * 0.55)
    return gm.Hand(pts)


class FakeMouse:
    # Same layout as the real desk: primary (0,0,2560x1440),
    # upper-left (-3120,-1384,3120x2080), lower-left (-2560,696,2560x1600).
    MONITORS = [
        (0, 0, 2560, 1440),
        (-3120, -1384, 3120, 2080),
        (-2560, 696, 2560, 1600),
    ]

    def __init__(self, monitors=None):
        self.mon = list(monitors or self.MONITORS)
        self.x, self.y = 1000.0, 700.0
        self.t = 0.0
        self.calls = []

    def monitors(self):
        return list(self.mon)

    def virtual_rect(self):
        l = min(m[0] for m in self.mon)
        t = min(m[1] for m in self.mon)
        r = max(m[0] + m[2] for m in self.mon)
        b = max(m[1] + m[3] for m in self.mon)
        return (l, t, r - l, b - t)

    def position(self):
        return (int(round(self.x)), int(round(self.y)))

    def move_by(self, dx, dy):
        self.x += dx
        self.y += dy
        self.calls.append(("move", round(dx), round(dy), self.t))

    def move_to(self, x, y):
        self.x, self.y = float(x), float(y)
        self.calls.append(("warp", int(x), int(y), self.t))

    def left_click(self):
        self.calls.append(("left", self.t))

    def double_click(self):
        self.calls.append(("double", self.t))

    def left_down(self):
        self.calls.append(("ldown", self.t))

    def left_up(self):
        self.calls.append(("lup", self.t))

    def right_click(self):
        self.calls.append(("right", self.t))

    def scroll(self, clicks):
        self.calls.append(("scroll", int(clicks), self.t))

    def zoom(self, clicks):
        self.calls.append(("zoom", int(clicks), self.t))

    def media_play_pause(self):
        self.calls.append(("media", self.t))

    def task_view(self):
        self.calls.append(("taskview", self.t))

    def clear(self):
        self.calls.clear()

    def count(self, name):
        return sum(1 for c in self.calls if c[0] == name)

    def values(self, name):
        return [c[1] for c in self.calls if c[0] == name]

    def times(self, name):
        return [c[-1] for c in self.calls if c[0] == name]


class Sim:
    def __init__(self):
        self.mouse = FakeMouse()
        self.eng = gm.GestureEngine(self.mouse)
        self.t = 0.0

    def step(self, hands=None, frames=1, fps=30.0):
        g = self.eng.gesture
        for _ in range(frames):
            self.t += 1.0 / fps
            self.mouse.t = self.t
            cur = hands(self.t) if callable(hands) else hands
            if cur is None:
                cur = []
            elif isinstance(cur, gm.Hand):
                cur = [cur]
            else:
                cur = list(cur)
            g = self.eng.process(cur, self.t)
        return g


PALM = make_hand()
PINCH_OPEN = make_hand(pinch=True)                  # thumb + pinky = freeze
PINCH_LEFT = make_hand(pinch_mid=True)              # thumb + middle = left
PINCH_RIGHT = make_hand(pinch_ring=True)            # thumb + ring = right
PINCH_HOLD = make_hand(pinch_all=True)              # thumb + middle + ring = hold left
PINCH_STRAY_RING = ring_near(make_hand(pinch_mid=True), 0.30)  # ring merely nearby
PINCH_FREEZE_LEFT = make_hand(pinch=True, pinch_mid=True)
POINT = make_hand(index="ext", middle="bent", ring="bent", pinky="bent", thumb="fold")
FIST = make_hand(index="bent", middle="bent", ring="bent", pinky="bent", thumb="fold")
THUMB_UP = make_hand(index="bent", middle="bent", ring="bent", pinky="bent", thumb="up")
THUMB_DOWN = make_hand(index="bent", middle="bent", ring="bent", pinky="bent", thumb="down")
THREE_FINGERS = make_hand(index="bent", middle="bent", ring="bent", thumb="fold")
TWO_FINGER_BENT = make_hand(index="bent", middle="bent", thumb="fold")


def pair(left, right):
    return [make_hand(shift_x=-0.15, **left), make_hand(shift_x=0.15, **right)]


PAIR_FISTS = pair(
    dict(index="bent", middle="bent", ring="bent", pinky="bent", thumb="fold"),
    dict(index="bent", middle="bent", ring="bent", pinky="bent", thumb="fold"),
)

# I-love-you pose: middle + ring folded, thumb + index + pinky spread
TV_POSE = dict(index="ext", middle="bent", ring="bent", pinky="ext", thumb="side")


def main():
    ok_all = True

    def report(name, ok, detail=""):
        nonlocal ok_all
        ok_all = ok_all and ok
        print("%-28s %-4s %s" % (name, "OK" if ok else "FAIL", detail))

    # 1. relative move is scaled to the CURRENT screen (2560), not 5680
    s = Sim()
    s.step(PALM, 5)
    still0 = s.mouse.count("move")
    x0 = s.mouse.x
    for i in range(30):
        s.step(make_hand(tip_dx=0.01 * (i + 1)), 1)
    dx = s.mouse.x - x0
    expect = 0.5 * 2560 * gm.SENSITIVITY
    report("1 MOVE ONE SCREEN", still0 == 0 and 0.70 * expect < dx < 1.05 * expect
           and s.mouse.count("left") == 0,
           "anchor_moves=%d dx=%.0f expect~%.0f" % (still0, dx, expect))

    # 2. hand lost -> mouse takeover -> hand reappears elsewhere: no jump back
    sim = s
    sim.step(None, 3)
    sim.mouse.x, sim.mouse.y = 1200.0, 600.0
    x_take, y_take = sim.mouse.x, sim.mouse.y
    sim.mouse.clear()
    sim.step(make_hand(tip_dx=-0.06), 4)
    no_jump = (sim.mouse.x == x_take and sim.mouse.y == y_take
               and sim.mouse.count("move") == 0)
    for i in range(10):
        sim.step(make_hand(tip_dx=-0.06 + 0.003 * (i + 1)), 1)
    dx2 = sim.mouse.x - x_take
    report("2 RE-ANCHOR NO JUMP", no_jump and dx2 > 50,
           "no_jump=%s dx_after=%.0f" % (no_jump, dx2))

    # 3. thumb+pinky pinch toggles the cursor freeze: pinch once = frozen,
    #    pinch again = unfrozen; no clicks from the toggle
    s = Sim()
    g1 = s.step(PINCH_OPEN, 4)                 # pinch #1 -> freeze on
    s.mouse.clear()
    for i in range(10):
        s.step(make_hand(tip_dx=0.008 * (i + 1)), 1)
    frozen = s.mouse.count("move") == 0 and s.eng._frozen
    s.step(PALM, 3)
    s.step(PINCH_OPEN, 4)                      # pinch #2 -> freeze off
    s.mouse.clear()
    for i in range(10):
        s.step(make_hand(tip_dx=0.008 * (i + 1)), 1)
    resumed = s.mouse.count("move") > 0 and not s.eng._frozen
    report("3 PINCH-PINKY FREEZE TOGGLE", frozen and resumed
           and s.mouse.count("left") == 0 and s.mouse.count("right") == 0,
           "frozen=%s resumed_moves=%d clicks=%d gesture=%s"
           % (frozen, s.mouse.count("move"),
              s.mouse.count("left") + s.mouse.count("right"), g1))

    # 4. thumb+middle pinch -> one left click; holding does not repeat;
    #    release + pinch again -> second click; cursor does not move
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    x_before = s.mouse.x
    g1 = s.step(PINCH_LEFT, 10)
    first = s.mouse.count("left")
    s.step(PINCH_LEFT, 10)
    held = s.mouse.count("left")
    s.step(PALM, 3)
    s.step(PINCH_LEFT, 6)
    s.step(PALM, 8)                    # wait out the short single-click buffer
    twice = s.mouse.count("left")
    report("4 PINCH LEFT CLICK",
           first == 1 and held == 1 and twice == 2 and s.mouse.x == x_before
           and s.mouse.count("right") == 0 and s.mouse.count("ldown") == 0,
           "first=%d held=%d after_2nd=%d moves_dx=%.0f gesture=%s right=%d"
           % (first, held, twice, s.mouse.x - x_before, g1, s.mouse.count("right")))

    # 5. quick pinch - release - pinch = one real double click (both clicks sent
    #    back to back); a later pinch after the window is a separate single click
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    s.step(PINCH_LEFT, 2)              # pinch 1 (buffered)
    s.step(PALM, 2)                    # release
    s.step(PINCH_LEFT, 2)              # pinch 2 before the buffer flushed -> double
    s.step(PALM, 4)
    dbl = s.mouse.count("double")
    stray = s.mouse.count("left")
    s.step(PALM, 40)                   # wait past the double-click window
    s.step(PINCH_LEFT, 2)
    s.step(PALM, 10)
    later = s.mouse.count("left")
    report("5 RAPID PINCHES = DOUBLE CLICK",
           dbl == 1 and stray == 0 and later == 1,
           "double=%d stray_singles=%d later_single=%d" % (dbl, stray, later))

    # 6. thumb+ring pinch -> right click only; hold no repeat;
    #    re-pinch within cooldown (0.1s) is swallowed; later pinch works again
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    s.step(PINCH_RIGHT, 2)             # click 1
    s.step(PALM, 1)
    s.step(PINCH_RIGHT, 2)             # ~0.1s later < RIGHT_CLICK_COOLDOWN -> swallowed
    r_fast = s.mouse.count("right")
    s.step(PALM, 10)                   # > cooldown
    s.step(PINCH_RIGHT, 2)             # click 2
    s.step(PINCH_RIGHT, 10)            # held -> no repeat
    r_held = s.mouse.count("right")
    report("6 PINCH RING RIGHT",
           r_fast == 1 and r_held == 2 and s.mouse.count("left") == 0
           and s.mouse.count("ldown") == 0,
           "after_fast_retry=%d after_wait_and_hold=%d left=%d"
           % (r_fast, r_held, s.mouse.count("left")))

    # 7. thumb pinching middle+ring together = hold left button, release to let go;
    #    no click / right click from the hold; hand lost also releases
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    g_hold = s.step(PINCH_HOLD, 10)
    down1, up1 = s.mouse.count("ldown"), s.mouse.count("lup")
    clicks = s.mouse.count("left") + s.mouse.count("right")
    s.step(PALM, 3)
    up2 = s.mouse.count("lup")
    after_release_click = s.mouse.count("left") + s.mouse.count("right")
    s.step(PINCH_HOLD, 4)
    down2 = s.mouse.count("ldown")
    s.step(None, 2)                    # hand vanishes while holding -> must release
    up3 = s.mouse.count("lup")
    report("7 PINCH ALL = LEFT HOLD",
           down1 == 1 and up1 == 0 and clicks == 0 and up2 == 1
           and after_release_click == 0 and down2 == 2 and up3 == 2
           and g_hold == "LEFT HOLD",
           "down=%d up_while_held=%d clicks=%d up_after_release=%d down2=%d "
           "up_after_lost=%d gesture=%s"
           % (down1, up1, clicks, up2, down2, up3, g_hold))

    # 8. pinch noise: one-frame flashes never click or hold
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    for pose in (PINCH_LEFT, PINCH_RIGHT, PINCH_HOLD):
        s.step(pose, 1)
        s.step(PALM, 3)
    report("8 PINCH NOISE IGNORED",
           s.mouse.count("left") == 0 and s.mouse.count("right") == 0
           and s.mouse.count("ldown") == 0 and s.mouse.count("lup") == 0,
           "calls=%s" % [c[0] for c in s.mouse.calls[:6]])

    # 9. old index press / 3-finger press / 2-finger bend do nothing now
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    s.step(make_hand(index="bent"), 10)                     # old left press
    s.step(PALM, 2)
    s.step(THREE_FINGERS, 10)                               # old right press
    s.step(PALM, 2)
    s.step(TWO_FINGER_BENT, 15)                             # old 2-finger scroll
    s.step(PALM, 2)
    s.step(TWO_FINGER_BENT, 2)
    s.step(PALM, 1)
    s.step(TWO_FINGER_BENT, 15)
    report("9 OLD PRESS GESTURES GONE",
           s.mouse.count("left") == 0 and s.mouse.count("right") == 0
           and s.mouse.count("scroll") == 0 and s.mouse.count("media") == 0
           and s.mouse.count("ldown") == 0,
           "left=%d right=%d scroll=%d media=%d"
           % (s.mouse.count("left"), s.mouse.count("right"),
              s.mouse.count("scroll"), s.mouse.count("media")))

    # 10. thumb UP: nothing in first 0.17s, starts ~0.2s, 10 per 0.09s, positive
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    t_start = s.t + 1.0 / 30.0
    s.step(THUMB_UP, 6)
    early = s.mouse.count("scroll")
    g2 = s.step(THUMB_UP, 24)
    vals = s.mouse.values("scroll")
    times = s.mouse.times("scroll")
    latency = (times[0] - t_start) if times else -1
    gaps = [round(b - a, 3) for a, b in zip(times, times[1:])]
    side = (s.mouse.count("left") == 0 and s.mouse.count("right") == 0
            and s.mouse.count("media") == 0 and not s.eng.paused)
    report("10 THUMB UP SCROLL",
           early == 0 and len(vals) >= 8 and all(v == 20 for v in vals)
           and 0.17 <= latency <= 0.27 and all(0.07 <= g <= 0.12 for g in gaps)
           and side and "UP" in g2,
           "early=%d calls=%d first_at=%.3fs value=%s gap=%s"
           % (early, len(vals), latency, vals[:3], gaps[:3]))

    # 11. dropping the thumb stops on the very next frame (no trailing bursts)
    before_stop = s.mouse.count("scroll")
    s.step(PALM, 1)
    on_release = s.mouse.count("scroll")
    s.step(PALM, 12)
    after = s.mouse.count("scroll")
    report("11 THUMB STOP IMMEDIATE", on_release == before_stop and after == before_stop,
           "before=%d on_release=%d after_12_frames=%d" % (before_stop, on_release, after))

    # 12. thumb DOWN scrolls -10 per burst, starts ~0.2s, release stops
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    t_start = s.t + 1.0 / 30.0
    s.step(THUMB_DOWN, 6)
    early = s.mouse.count("scroll")
    g_down = s.step(THUMB_DOWN, 24)
    vals = s.mouse.values("scroll")
    times = s.mouse.times("scroll")
    latency = (times[0] - t_start) if times else -1
    before_stop = s.mouse.count("scroll")
    s.step(PALM, 1)
    s.step(PALM, 10)
    stopped = s.mouse.count("scroll") == before_stop
    report("12 THUMB DOWN SCROLL",
           early == 0 and len(vals) >= 8 and all(v == -20 for v in vals)
           and 0.17 <= latency <= 0.27 and stopped and "DOWN" in g_down,
           "early=%d calls=%d first_at=%.3fs stopped=%s value=%s"
           % (early, len(vals), latency, stopped, vals[:3]))

    # 13. direction flip restarts the 0.2s hold, never mixes signs
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    s.step(THUMB_UP, 20)
    before_flip = s.mouse.count("scroll")
    s.step(THUMB_DOWN, 4)
    middle = s.mouse.count("scroll")
    s.step(THUMB_DOWN, 14)
    after = s.mouse.values("scroll")[before_flip:]
    report("13 THUMB FLIP DIRECTION",
           before_flip >= 4 and middle == before_flip and len(after) >= 3
           and all(v == -20 for v in after),
           "up_bursts=%d during_flip_hold=%d down_bursts=%s"
           % (before_flip, middle - before_flip, after[:4]))

    # 14. noise: 1-frame flashes and short (<0.2s) thumb holds never scroll or click
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    for _ in range(5):
        s.step(THUMB_UP, 1)
        s.step(PALM, 2)
    s.step(THUMB_UP, 4)
    s.step(PALM, 4)
    s.step(THUMB_DOWN, 4)
    s.step(PALM, 4)
    report("14 THUMB NOISE IGNORED",
           s.mouse.count("scroll") == 0 and s.mouse.count("media") == 0
           and s.mouse.count("left") == 0 and s.mouse.count("right") == 0
           and s.mouse.count("ldown") == 0 and not s.eng.paused,
           "calls=%s" % [c[0] for c in s.mouse.calls[:6]])

    # 15. long thumb-up (>1s) only scrolls: never media / pause / click
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    s.step(THUMB_UP, 52)
    report("15 THUMB NO SIDE EFFECTS",
           s.mouse.count("scroll") >= 8 and s.mouse.count("media") == 0
           and s.mouse.count("left") == 0 and s.mouse.count("right") == 0
           and s.mouse.count("ldown") == 0 and not s.eng.paused,
           "scroll=%d media=%d paused=%s"
           % (s.mouse.count("scroll"), s.mouse.count("media"), s.eng.paused))

    # 16. hand disappears while scrolling -> stops immediately
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    s.step(THUMB_UP, 24)
    before_lost = s.mouse.count("scroll")
    s.step(None, 1)
    s.step(None, 10)
    report("16 THUMB HAND LOST STOPS", s.mouse.count("scroll") == before_lost
           and before_lost >= 4,
           "before=%d after_lost=%d" % (before_lost, s.mouse.count("scroll")))

    # 17. freeze (thumb+pinky toggle) and left pinch (thumb+middle) together:
    #     cursor stays frozen but the click still fires, no ring action
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    s.step(PINCH_FREEZE_LEFT, 8)
    report("17 FREEZE + LEFT PINCH",
           s.eng._frozen and s.mouse.count("left") == 1
           and s.mouse.count("right") == 0 and s.mouse.count("move") == 0,
           "frozen=%s left=%d right=%d moves=%d"
           % (s.eng._frozen, s.mouse.count("left"),
              s.mouse.count("right"), s.mouse.count("move")))

    # 18. open palm -> short fist (release 0.15-1s) -> media key only
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    s.step(FIST, 12)
    active = s.eng._fist_active
    s.step(PALM, 2)
    report("18 SHORT FIST MEDIA", active and s.mouse.count("media") == 1
           and s.mouse.count("left") == 0 and s.mouse.count("right") == 0
           and s.mouse.count("scroll") == 0 and s.mouse.count("ldown") == 0,
           "fist_active=%s media=%d" % (active, s.mouse.count("media")))

    # 19/20. open palm -> long fist ~1s pauses, then long fist resumes
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    s.step(FIST, 40)
    paused_now = s.eng.paused
    s.step(PALM, 3)
    ok1 = paused_now and s.eng.paused and s.mouse.count("media") == 0 and s.mouse.count("left") == 0
    s.step(PALM, 4)
    s.step(FIST, 40)
    resumed = not s.eng.paused
    s.step(PALM, 2)
    report("19 LONG FIST PAUSE/RESUME", ok1 and resumed and s.mouse.count("media") == 0,
           "paused=%s resumed=%s media=%d"
           % (paused_now, resumed, s.mouse.count("media")))

    # 20. fist that did NOT start from an open palm is ignored completely
    s = Sim()
    s.step(FIST, 12)
    s.step(PALM, 2)
    ignored = (s.mouse.count("media") == 0 and s.mouse.count("left") == 0
               and s.mouse.count("right") == 0 and s.mouse.count("ldown") == 0
               and not s.eng.paused)
    report("20 FIST GATE (NO PALM)", ignored,
           "media=%d left=%d right=%d paused=%s"
           % (s.mouse.count("media"), s.mouse.count("left"),
              s.mouse.count("right"), s.eng.paused))

    # 21. two fists: cycle primary -> upper-left -> lower-left -> primary,
    #     cursor parked at new screen centre, one switch per clench
    s = Sim()
    assert s.eng.monitor_index == 0, "cursor starts on the primary screen"
    s.step(PAIR_FISTS, 4)
    idx1, pos1 = s.eng.monitor_index, s.mouse.position()
    s.step(PAIR_FISTS, 15)
    extra = s.mouse.count("warp")
    s.step(None, 3)
    s.step(PAIR_FISTS, 4)
    idx2, pos2 = s.eng.monitor_index, s.mouse.position()
    s.step(PALM, 3)
    s.step(PAIR_FISTS, 4)
    idx3, pos3 = s.eng.monitor_index, s.mouse.position()
    report("21 TWO-FIST SCREEN CYCLE",
           idx1 == 1 and pos1 == (-1560, -344) and extra == 1
           and idx2 == 2 and pos2 == (-1280, 1496)
           and idx3 == 0 and pos3 == (1280, 720),
           "idx=%s pos=%s warps_during_hold=%d -> idx=%d pos=%s -> idx=%d pos=%s"
           % (idx1, pos1, extra, idx2, pos2, idx3, pos3))

    # 22. after switching screen, relative movement uses the NEW screen size
    s = Sim()
    s.step(PAIR_FISTS, 4)
    s.step(None, 3)
    s.step(PALM, 4)
    s.mouse.clear()
    x0, y0 = s.mouse.x, s.mouse.y
    for i in range(30):
        s.step(make_hand(tip_dx=0.01 * (i + 1)), 1)
    dx = s.mouse.x - x0
    expect = 0.5 * 3120 * gm.SENSITIVITY
    report("22 MOVE ON NEW SCREEN", 0.70 * expect < dx < 1.05 * expect,
           "dx=%.0f expect~%.0f (screen 3120 wide)" % (dx, expect))

    # 23. one fist + one open palm: no screen switch; the open palm (main hand)
    #     keeps working on its own
    s = Sim()
    s.mouse.clear()
    s.step([make_hand(shift_x=-0.15), FIST], 10)
    report("23 PALM+FIST NO SWITCH",
           s.mouse.count("warp") == 0 and s.eng.monitor_index == 0
           and s.mouse.count("media") == 0 and s.mouse.count("left") == 0
           and s.eng.gesture == "MOVE",
           "warps=%d gesture=%s media=%d"
           % (s.mouse.count("warp"), s.eng.gesture, s.mouse.count("media")))

    # 24. two open palms: steady spread zooms in step by step, squeeze zooms
    #     out, tracking jitter below ZOOM_STEP_RATIO never fires a notch
    s = Sim()
    pair_palm = [make_hand(shift_x=-0.20), make_hand(shift_x=0.20)]
    s.step(pair_palm, 4)
    in_zoom = s.eng._zoom_active
    s.mouse.clear()
    s.step([make_hand(shift_x=-0.207), make_hand(shift_x=0.207)], 3)   # ~3.5% jitter
    s.step([make_hand(shift_x=-0.20), make_hand(shift_x=0.20)], 2)
    zjitter = s.mouse.values("zoom")
    s.mouse.clear()
    for x in (0.24, 0.28, 0.32):
        s.step([make_hand(shift_x=-0.20), make_hand(shift_x=x)], 1)
    zin = s.mouse.values("zoom")
    s.mouse.clear()
    for x in (0.28, 0.24, 0.20):
        s.step([make_hand(shift_x=-0.20), make_hand(shift_x=x)], 1)
    zout = s.mouse.values("zoom")
    report("24 TWO-PALM ZOOM", in_zoom and zjitter == []
           and len(zin) == 3 and all(z == 1 for z in zin)
           and len(zout) == 3 and all(z == -1 for z in zout),
           "in=%s jitter=%s zoom_in=%s zoom_out=%s" % (in_zoom, zjitter, zin, zout))

    # 25. during zoom single hand is blocked; dropping to one hand exits after 0.3s
    s.mouse.clear()
    s.step([make_hand(shift_x=-0.20), FIST], 3)
    blocked = s.mouse.count("left") == 0 and s.mouse.count("media") == 0
    x_before = s.mouse.x
    s.step([make_hand(shift_x=-0.20)], 12)
    exited = not s.eng._zoom_active
    no_jump = abs(s.mouse.x - x_before) < 1 and s.mouse.count("left") == 0
    report("25 ZOOM BLOCKS / EXIT", blocked and exited and no_jump,
           "blocked=%s exited=%s no_jump=%s" % (blocked, exited, no_jump))

    # 26. two fists during zoom: zoom drops at once and screen switches
    s = Sim()
    s.step(pair_palm, 4)
    assert s.eng._zoom_active
    s.mouse.clear()
    s.step(PAIR_FISTS, 3)
    report("26 FISTS BREAK ZOOM+SWITCH",
           not s.eng._zoom_active and s.eng.monitor_index == 1
           and s.mouse.count("warp") == 1,
           "zoom=%s idx=%d warps=%d"
           % (s.eng._zoom_active, s.eng.monitor_index, s.mouse.count("warp")))


    # 27. moving the hand in the scroll direction ramps the speed up to 5x
    def shifted(hand, dy):
        return gm.Hand([(x, y + dy) for x, y in hand.points])

    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    fps = 30.0
    moved = 0.0
    for i in range(6 + int(1.5 * fps)):
        if i < 6:                       # thumb up pose held first (0.2s)
            s.step(THUMB_UP, 1)
        else:
            moved += 0.25 / fps         # 0.25 camera-units/sec upward
            s.step(shifted(THUMB_UP, -moved), 1)
    vals = s.mouse.values("scroll")
    times = s.mouse.times("scroll")
    ramp_ok = (
        len(vals) >= 12 and vals[0] == 20 and vals[-1] == 100
        and all(b >= a for a, b in zip(vals, vals[1:]))
        and any(20 < v < 100 for v in vals)
    )
    peak_t = next((t for v, t in zip(vals, times) if v == 100), -1)
    peak_delay = (peak_t - times[0]) if times else -1
    report("27 SCROLL SPEED RAMP",
           ramp_ok and 0.9 <= peak_delay <= 1.35
           and s.mouse.count("left") == 0 and s.mouse.count("right") == 0
           and s.mouse.count("media") == 0 and not s.eng.paused,
           "first=%d mid=%s last=%d ramp=%.2fs"
           % (vals[0], sorted(set(vals))[::max(1, len(set(vals)) // 5)], vals[-1], peak_delay))

    # 28. stopping the hand holds the current speed (no further acceleration)
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    moved = 0.0
    for i in range(6 + int(0.55 * fps)):   # scroll ~0.55s while moving up
        if i < 6:
            s.step(THUMB_UP, 1)
        else:
            moved += 0.25 / fps
            s.step(shifted(THUMB_UP, -moved), 1)
    frozen_hand = shifted(THUMB_UP, -moved)
    s.step(frozen_hand, 4)                 # let the smoothed velocity settle
    s.mouse.clear()
    g_hold = s.step(frozen_hand, 30)       # 1s completely still
    held_vals = s.mouse.values("scroll")
    held_speed_ok = (
        len(held_vals) >= 6 and len(set(held_vals)) == 1
        and 20 < held_vals[0] < 100 and all(v > 0 for v in held_vals)
    )
    report("28 STOPPED HOLDS SPEED",
           held_speed_ok and "UP" in g_hold,
           "held_values=%s unique=%s" % (held_vals[:4], sorted(set(held_vals))))

    # 29. moving against the scroll direction slows it back down
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    moved = 0.0
    for i in range(6 + int(1.3 * fps)):    # ramp up to max
        if i < 6:
            s.step(THUMB_UP, 1)
        else:
            moved += 0.25 / fps
            s.step(shifted(THUMB_UP, -moved), 1)
    top = s.mouse.values("scroll")[-1]
    for i in range(int(0.6 * fps)):        # now move the hand downward
        moved -= 0.25 / fps
        s.step(shifted(THUMB_UP, -moved), 1)
    down_vals = s.mouse.values("scroll")
    tail = down_vals[-4:]
    report("29 REVERSE SLOWS DOWN",
           top == 100 and all(v > 0 for v in tail) and tail[-1] < 100
           and all(b <= a for a, b in zip(down_vals[-8:], down_vals[-7:])),
           "top=%d after_reverse=%s" % (top, down_vals[-6:]))

    # 30. tiny drift below the movement threshold does not accelerate
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    moved = 0.0
    for i in range(6 + int(1.0 * fps)):
        if i < 6:
            s.step(THUMB_UP, 1)
        else:
            moved += 0.05 / fps            # slow drift, well below 0.10/s
            s.step(shifted(THUMB_UP, -moved), 1)
    drift_vals = s.mouse.values("scroll")
    report("30 SLOW DRIFT STAYS 1X",
           len(drift_vals) >= 6 and all(v == 20 for v in drift_vals),
           "values=%s" % sorted(set(drift_vals)))

    # 31. ramp is per-session: dropping the thumb resets to base speed
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    moved = 0.0
    for i in range(6 + int(1.3 * fps)):
        if i < 6:
            s.step(THUMB_UP, 1)
        else:
            moved += 0.25 / fps
            s.step(shifted(THUMB_UP, -moved), 1)
    s.step(PALM, 2)
    s.mouse.clear()
    s.step(THUMB_UP, 10)
    restart = s.mouse.values("scroll")
    report("31 RELEASE RESETS RAMP",
           len(restart) >= 2 and all(v == 20 for v in restart),
           "after_restart=%s" % restart[:4])

    # 32. hand held still with landmark jitter: deadzone keeps the cursor still;
    #     a slow deliberate drift still moves the cursor
    import random
    rnd = random.Random(7)
    s = Sim()
    s.step(PALM, 5)
    s.mouse.clear()
    base_x, base_y = s.mouse.x, s.mouse.y
    for _ in range(60):                       # 2s stationary, ±0.0012 camera jitter
        s.step(make_hand(tip_dx=rnd.uniform(-0.0012, 0.0012),
                         tip_dy=rnd.uniform(-0.0012, 0.0012)), 1)
    jitter_moves = s.mouse.count("move")
    jitter_px = abs(s.mouse.x - base_x) + abs(s.mouse.y - base_y)
    for i in range(15):                       # slow drift 0.002/frame ~0.06/s
        s.step(make_hand(tip_dx=0.002 * (i + 1)), 1)
    drift_dx = s.mouse.x - base_x
    report("32 STATIC JITTER DEADZONE",
           jitter_moves == 0 and jitter_px == 0 and drift_dx > 20,
           "jitter_moves=%d jitter_px=%.0f drift_dx=%.0f"
           % (jitter_moves, jitter_px, drift_dx))

    # 33. middle+ring folded, thumb+index+pinky open = Win+Tab once per pose
    s = Sim()
    s.step(PALM, 5)
    s.mouse.clear()
    s.step(make_hand(**TV_POSE), 10)
    tv1 = s.mouse.count("taskview")
    s.step(make_hand(**TV_POSE), 20)          # held longer -> must not repeat
    tv_held = s.mouse.count("taskview")
    s.step(PALM, 4)
    s.mouse.clear()
    s.step(make_hand(**TV_POSE), 6)           # release + pose again -> second trigger
    tv2 = s.mouse.count("taskview")
    tv_side = (s.mouse.count("left") == 0 and s.mouse.count("right") == 0
               and s.mouse.count("scroll") == 0 and s.mouse.count("media") == 0
               and s.mouse.count("move") == 0 and not s.eng.paused)
    report("33 TASK VIEW GESTURE",
           tv1 == 1 and tv_held == 1 and tv2 == 1 and tv_side,
           "first=%d held=%d again=%d side_effects=%s"
           % (tv1, tv_held, tv2, not tv_side))

    # 34. Task View guards: thumb folded is NOT the pose; 1-frame flicker ignored;
    #     moving the index while in the pose never moves the cursor
    s = Sim()
    s.step(PALM, 5)
    folded = make_hand(index="ext", middle="bent", ring="bent", pinky="ext", thumb="fold")
    s.step(folded, 10)
    folded_tv = s.mouse.count("taskview")

    s2 = Sim()
    s2.step(PALM, 5)
    s2.step(make_hand(**TV_POSE), 1)
    s2.step(PALM, 6)
    flicker_tv = s2.mouse.count("taskview")

    s3 = Sim()
    s3.step(PALM, 5)
    s3.step(make_hand(**TV_POSE), 4)
    s3.mouse.clear()
    for i in range(10):
        kw = dict(TV_POSE)
        kw["tip_dx"] = 0.006 * (i + 1)
        s3.step(make_hand(**kw), 1)
    pose_moves = s3.mouse.count("move")
    report("34 TASK VIEW GUARDS",
           folded_tv == 0 and flicker_tv == 0 and pose_moves == 0,
           "thumb_folded=%d flicker=%d pose_moves=%d"
           % (folded_tv, flicker_tv, pose_moves))

    # 35. pointing hand (only the index finger out) is no longer a movement pose:
    #     cursor only follows an open palm (index-only move removed 2026-12-29)
    s = Sim()
    s.step(PALM, 5)
    s.mouse.clear()
    x0 = s.mouse.x
    for i in range(15):
        s.step(make_hand(index="ext", middle="bent", ring="bent", pinky="bent",
                         thumb="fold", tip_dx=0.01 * (i + 1)), 1)
    g_point = s.eng.gesture
    report("35 POINT NOT A MOVE POSE",
           g_point != "MOVE" and s.mouse.x == x0
           and gm._hud_state(s.eng) != ("move", None),
           "gesture=%s dx=%.0f hud=%s"
           % (g_point, s.mouse.x - x0, gm._hud_state(s.eng)))

    # 36. pinch clicks are back to the original judgement (index position ignored):
    #     thumb+middle pinches whether the index is out or folded
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    s.step(make_hand(pinch_mid=True), 10)               # thumb+middle, index out
    out_click = s.mouse.count("left")
    s.step(PALM, 3)
    s.step(PINCH_LEFT, 6)                               # thumb+middle, index folded
    in_click = s.mouse.count("left")
    report("36 PINCH IGNORES INDEX",
           out_click == 1 and in_click == 2,
           "index_out=%d index_folded=%d" % (out_click, in_click))

    # 37. holding a fist shows the HUD card instead of nothing
    import hud_overlay as ho
    s = Sim()
    s.step(PALM, 5)
    s.step(FIST, 12)
    hud_fist = gm._hud_state(s.eng)
    info = ho.ACTIONS.get("fist_hold")
    report("37 FIST HUD STATE",
           s.eng.gesture == "FIST" and hud_fist == ("fist_hold", None)
           and bool(info) and info["icons"] == ["fist"],
           "gesture=%s hud=%s action=%s"
           % (s.eng.gesture, hud_fist, info and info["action"]))

    # 38. holding the left button (thumb+middle+ring) also drags: the cursor
    #     follows the index fingertip while the button stays down, no extra clicks
    s = Sim()
    s.step(PALM, 5)
    s.mouse.clear()
    x0 = s.mouse.x
    for i in range(20):
        s.step(make_hand(pinch_all=True, tip_dx=0.008 * (i + 1)), 1)
    g_drag = s.eng.gesture
    report("38 LEFT HOLD DRAGS",
           s.mouse.count("ldown") == 1 and s.mouse.count("lup") == 0
           and s.mouse.count("left") == 0 and s.mouse.x > x0 + 20
           and g_drag == "LEFT HOLD",
           "ldown=%d lup=%d left=%d dx=%.0f gesture=%s"
           % (s.mouse.count("ldown"), s.mouse.count("lup"),
              s.mouse.count("left"), s.mouse.x - x0, g_drag))

    # 39. a clenched fist whose folded thumb sits right on the middle/ring tips
    #     is still a fist, never LEFT HOLD (no button down, fist HUD card)
    s = Sim()
    s.step(PALM, 5)
    s.mouse.clear()
    g_fist = s.step(make_hand(index="bent", middle="bent", ring="bent",
                              pinky="bent", pinch_all=True), 14)
    report("39 FIST NOT LEFT HOLD",
           s.mouse.count("ldown") == 0 and s.mouse.count("left") == 0
           and g_fist == "FIST" and gm._hud_state(s.eng) == ("fist_hold", None),
           "ldown=%d left=%d gesture=%s hud=%s"
           % (s.mouse.count("ldown"), s.mouse.count("left"),
              g_fist, gm._hud_state(s.eng)))

    # 40. while frozen only cursor movement is blocked: clicks, left hold and
    #     scrolling still work, the HUD keeps the freeze card, pinch again resumes
    s = Sim()
    s.step(PALM, 5)
    s.step(PINCH_OPEN, 4)                       # freeze on
    s.mouse.clear()
    g_fr = s.step(make_hand(tip_dx=0.12), 6)    # open palm moving: no move
    frozen_moves = s.mouse.count("move")
    hud_fr = gm._hud_state(s.eng)
    s.step(PINCH_LEFT, 3)                       # left click still fires (buffered)
    s.step(PALM, 6)                             # wait out the short click buffer
    left_fr = s.mouse.count("left")
    for i in range(15):                         # left hold + drag: down, no move
        s.step(make_hand(pinch_all=True, tip_dx=0.01 * (i + 1)), 1)
    ldown_fr = s.mouse.count("ldown")
    hold_moves = s.mouse.count("move")
    s.step(PALM, 4)
    lup_fr = s.mouse.count("lup")
    thumb_up = make_hand(index="bent", middle="bent", ring="bent",
                         pinky="bent", thumb="up")
    s.step(thumb_up, 18)                        # thumb-up scroll still works
    scroll_fr = s.mouse.count("scroll")
    s.step(PALM, 4)
    s.step(PINCH_OPEN, 4)                       # pinch again -> unfrozen
    s.mouse.clear()
    for i in range(10):
        s.step(make_hand(tip_dx=0.01 * (i + 1)), 1)
    back_moves = s.mouse.count("move")
    report("40 FROZEN BLOCKS MOVE ONLY",
           frozen_moves == 0 and hud_fr == ("freeze", None) and left_fr == 1
           and ldown_fr == 1 and hold_moves == 0 and lup_fr == 1
           and scroll_fr > 0 and back_moves > 0 and not s.eng._frozen,
           "frozen_moves=%d hud=%s left=%d ldown=%d hold_moves=%d lup=%d "
           "scroll=%d back_moves=%d"
           % (frozen_moves, hud_fr, left_fr, ldown_fr, hold_moves, lup_fr,
              scroll_fr, back_moves))

    # 41. a much smaller (far / background) hand is ignored: the main hand keeps
    #     control and the small hand can never pair with it for zoom
    s = Sim()
    s.step(PALM, 5)
    s.mouse.clear()
    small = scaled_hand(PALM, 0.45, shift_x=0.28)
    for i in range(10):
        s.step([make_hand(tip_dx=0.01 * (i + 1)), small], 1)
    g_small = s.eng.gesture
    moved = s.mouse.count("move")
    s.step([small], 4)
    report("41 SMALL HAND IGNORED",
           g_small == "MOVE" and moved > 0 and s.mouse.count("zoom") == 0
           and s.mouse.count("left") == 0 and s.eng.gesture == "NO HAND",
           "gesture=%s moves=%d zoom=%d small_only=%s"
           % (g_small, moved, s.mouse.count("zoom"), s.eng.gesture))

    # 42. a similar-size second hand does not hijack control: the hand nearest
    #     the previous main palm stays in control even if listed first
    s = Sim()
    s.step(PALM, 5)
    s.mouse.clear()
    x0 = s.mouse.x
    other = make_hand(index="bent", middle="bent", ring="bent", pinky="bent",
                      thumb="fold", shift_x=0.30)
    for i in range(12):
        s.step([other, make_hand(tip_dx=0.01 * (i + 1))], 1)
    report("42 MAIN HAND STAYS IN CONTROL",
           s.eng.gesture == "MOVE" and s.mouse.x > x0 + 20,
           "gesture=%s dx=%.0f" % (s.eng.gesture, s.mouse.x - x0))

    # 43. once the main hand has been gone for a while, a stable remaining hand
    #     (even a smaller one) takes over; before that it is ignored
    s = Sim()
    s.step(PALM, 5)
    s.mouse.clear()
    x0 = s.mouse.x
    small = scaled_hand(PALM, 0.45, shift_x=0.2)
    s.step([small], 10)                         # < lost window: ignored
    ignored = s.mouse.count("move") == 0 and s.eng.gesture == "NO HAND"
    s.step(small, 20)                           # lost window passes, then takeover
    for i in range(12):                         # now it moves the cursor
        s.step(scaled_hand(make_hand(tip_dx=0.02 * (i + 1)), 0.45, shift_x=0.2), 1)
    report("43 HAND TAKEOVER AFTER GONE",
           ignored and s.mouse.count("move") > 0 and s.mouse.x > x0 + 10,
           "ignored=%s moves=%d dx=%.0f"
           % (ignored, s.mouse.count("move"), s.mouse.x - x0))

    # 44. two pinches inside the buffer window = one real double click, no stray single
    s = Sim()
    s.step(PALM, 4)
    s.mouse.clear()
    s.step(PINCH_LEFT, 2)
    s.step(PALM, 2)
    s.step(PINCH_LEFT, 2)
    s.step(PALM, 4)
    report("44 DOUBLE CLICK = BACK TO BACK",
           s.mouse.count("double") == 1 and s.mouse.count("left") == 0,
           "double=%d left=%d" % (s.mouse.count("double"), s.mouse.count("left")))

    # 45. second pinch after the first single click went out: second click is sent
    #     right away with a clean gap (still a valid OS double click)
    s = Sim()
    s.step(PALM, 5)
    s.mouse.clear()
    s.step(PINCH_LEFT, 3)
    s.step(PALM, 8)
    first = s.mouse.count("left")
    s.step(PINCH_LEFT, 3)
    s.step(PALM, 6)
    ts = s.mouse.times("left")
    gap = round(ts[1] - ts[0], 3) if len(ts) == 2 else -1
    report("45 DOUBLE CLICK SECOND PINCH",
           first == 1 and len(ts) == 2 and 0.05 <= gap <= 0.55,
           "first=%d clicks=%d gap=%s" % (first, len(ts), gap))

    # 46. a stray ring finger near the thumb during a thumb+middle pinch no longer
    #     turns the click into LEFT HOLD
    s = Sim()
    s.step(PALM, 5)
    s.mouse.clear()
    g_stray = s.step(PINCH_STRAY_RING, 10)
    s.step(PALM, 8)
    report("46 STRAY RING STAYS LEFT CLICK",
           s.mouse.count("ldown") == 0 and s.mouse.count("left") == 1
           and s.mouse.count("double") == 0 and s.mouse.count("right") == 0,
           "gesture=%s ldown=%d left=%d"
           % (g_stray, s.mouse.count("ldown"), s.mouse.count("left")))

    print("\nRESULT:", "ALL PASS" if ok_all else "SOME FAILED")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
