"""The orb (the mark from theme.py on a small disc) and the assistant's own cursor.

Both are frameless, always-on-top windows that never take focus. The orb can be dragged and clicked; the cursor lets
every click through. While a fullscreen app is up (games, calls, slides) the orb hides."""
from __future__ import annotations

import ctypes
import logging
import math
import sys
import threading
import time

from PySide6.QtCore import QObject, QPoint, QPointF, QRectF, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from . import theme as th

log = logging.getLogger("desk.body")

# state -> frames per second (what each state looks like: theme.draw_mark)
FPS = {"idle": 1, "listening": 24, "thinking": 24, "speaking": 24, "working": 24, "waiting": 1, "error": 1, "sleep": 1}
VOICE_STATE = {"listening": "listening", "command": "listening", "transcribing": "listening", "waiting": "thinking",
               "speaking": "speaking"}


def body_state(*, ok: bool, voice_phase: str, busy: bool, working: bool, card_waiting: bool,
               wake_on: bool) -> str:
    """What the orb shows. Live activity beats a waiting card; a waiting card beats idle."""
    if not ok:
        return "error"
    if voice_phase in VOICE_STATE:
        return VOICE_STATE[voice_phase]
    if working:
        return "working"
    if busy:
        return "thinking"
    if card_waiting:
        return "waiting"
    if not wake_on or voice_phase in ("off", "loading", "paused"):
        return "sleep"
    return "idle"


# SHQueryUserNotificationState: 2 busy (fullscreen app), 3 Direct3D fullscreen, 4 presentation mode
DND_STATES = {2, 3, 4}


def notification_state() -> int:
    """Windows' own "is a fullscreen app / presentation running" answer; 0 when unknown (not Windows)."""
    if sys.platform != "win32":
        return 0
    out = ctypes.c_int(0)
    try:
        fn = ctypes.windll.shell32.SHQueryUserNotificationState
        fn.argtypes, fn.restype = [ctypes.POINTER(ctypes.c_int)], ctypes.c_long
        if fn(ctypes.byref(out)) != 0:
            return 0
    except OSError:
        return 0
    return out.value


def do_not_disturb(state: int | None = None) -> bool:
    return (notification_state() if state is None else state) in DND_STATES


def glide_ms(dx: float, dy: float) -> int:
    """How long the agent cursor takes to glide: quick for short hops, never slow enough to drag a task."""
    return int(max(160, min(650, 140 + 0.45 * math.hypot(dx, dy))))


def ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


OVERLAY = Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus


class Orb(QWidget):
    """The body. Left-drag moves it (position remembered), a click opens the panel, right-click: menu."""
    SIZE = 64

    def __init__(self, prefs, on_click, menu_items=(), level_fn=lambda: 0.0, theme_fn=lambda: None, name="Jarvis"):
        super().__init__(None, OVERLAY)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setToolTip(f"{name}: click to open, drag to move")
        self.prefs, self.on_click, self.menu_items = prefs, on_click, list(menu_items)
        self.state, self.t0 = "idle", time.monotonic()
        self.level_fn, self.theme_fn = level_fn, theme_fn
        self._press, self._moved = None, False
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update)
        self.set_state("idle")
        self._place()

    def _place(self) -> None:
        pos = self.prefs.get("orb_pos") if self.prefs else None
        screen = QApplication.primaryScreen().availableGeometry()
        try:
            x, y = int(pos[0]), int(pos[1])
        except (TypeError, ValueError, IndexError, KeyError):
            x = y = None
        centre = QPoint(x + self.SIZE // 2, y + self.SIZE // 2) if x is not None else None
        if centre is not None and any(s.availableGeometry().contains(centre) for s in QApplication.screens()):
            self.move(x, y)                                 # still on a screen (monitors change)
        else:                                               # bottom right, above the panel's corner
            self.move(screen.right() - self.SIZE - 24, screen.bottom() - self.SIZE - 24)

    def set_state(self, state: str) -> None:
        if state not in FPS:
            state = "idle"
        if state != self.state or not self.timer.isActive():
            self.state = state
            self.timer.start(int(1000 / FPS[state]))
            self.update()

    # --- drawing -------------------------------------------------------------------------------
    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        th.draw_mark(p, QRectF(self.rect()).adjusted(2, 2, -2, -2), self.state, time.monotonic() - self.t0,
                     self.level_fn(), self.theme_fn() or th.DARK, ground=True)
        p.end()

    # --- mouse ---------------------------------------------------------------------------------
    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            self._press, self._moved = e.globalPosition().toPoint() - self.pos(), False
        elif e.button() == Qt.RightButton:
            self._press = None
            menu = QMenu(self)
            for label, fn in self.menu_items:
                menu.addAction(label, fn)
            menu.exec(e.globalPosition().toPoint())
            menu.deleteLater()

    def mouseMoveEvent(self, e) -> None:
        if self._press is not None and e.buttons() & Qt.LeftButton:
            target = e.globalPosition().toPoint() - self._press
            if (target - self.pos()).manhattanLength() > 3 or self._moved:
                self._moved = True
                self.move(target)

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.LeftButton and self._press is not None:
            if self._moved:
                if self.prefs:
                    self.prefs.set("orb_pos", [self.x(), self.y()])
            else:
                self.on_click()
            self._press = None


class Cursor(QWidget):
    """The assistant's own pointer: glides to a target with a caption before it acts, so you see exactly what is
    being clicked. Click-through; never takes focus. Positions are Qt logical screen coordinates."""
    W, H = 300, 64
    TIP = (6, 6)                                            # the arrow's tip inside the window

    def __init__(self):
        super().__init__(None, OVERLAY | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFixedSize(self.W, self.H)
        self.caption, self.ripple_at = "", 0.0
        self.src = self.dst = (0, 0)
        self.t_start, self.dur = 0.0, 1
        self.arrived = None                                 # threading.Event set when a glide ends
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.hide_timer = QTimer(self, singleShot=True)
        self.hide_timer.timeout.connect(self.hide)

    @Slot(int, int, str, object)
    def glide(self, x: int, y: int, caption: str = "", arrived: threading.Event | None = None) -> None:
        if self.arrived is not None:                        # a newer glide supersedes: never strand a worker
            self.arrived.set()
        if self.isVisible():
            here = (self.x() + self.TIP[0], self.y() + self.TIP[1])
        else:                                               # appear a short hop away, on the target's screen
            scr = QApplication.screenAt(QPoint(x, y)) or QApplication.primaryScreen()
            g = scr.availableGeometry()
            here = (max(g.left(), min(g.right(), x - 120)), max(g.top(), min(g.bottom(), y - 80)))
        self.src, self.dst, self.caption = here, (x, y), caption[:60]
        self.dur = glide_ms(x - here[0], y - here[1])
        self.t_start, self.arrived = time.monotonic(), arrived
        self.hide_timer.stop()
        self._put(*here)
        self.show()
        self.timer.start(16)

    @Slot()
    def click(self) -> None:
        self.ripple_at = time.monotonic()
        self.timer.start(16)

    @Slot()
    def done(self, after_ms: int = 1200) -> None:
        self.hide_timer.start(after_ms)

    def _put(self, x: float, y: float) -> None:
        self.move(int(x) - self.TIP[0], int(y) - self.TIP[1])

    def _tick(self) -> None:
        now = time.monotonic()
        k = ease_out_cubic((now - self.t_start) * 1000 / self.dur)
        self._put(self.src[0] + (self.dst[0] - self.src[0]) * k, self.src[1] + (self.dst[1] - self.src[1]) * k)
        rippling = now - self.ripple_at < 0.45
        if k >= 1 and self.arrived is not None:
            self.arrived.set()
            self.arrived = None
        if k >= 1 and not rippling:
            self.timer.stop()
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        tx, ty = self.TIP
        age = time.monotonic() - self.ripple_at
        if age < 0.45:                                      # click ripple
            ring = QColor(th.DARK.text)
            ring.setAlpha(int(255 * (1 - age / 0.45)))
            p.setPen(QPen(ring, 2))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(tx, ty), 4 + 22 * age / 0.45, 4 + 22 * age / 0.45)
        arrow = QPainterPath()
        for i, (ax, ay) in enumerate(((0, 0), (0, 20), (5, 15), (9, 24), (12, 23), (8, 14), (15, 14))):
            pt = QPointF(tx + ax, ty + ay)
            arrow.moveTo(pt) if i == 0 else arrow.lineTo(pt)
        arrow.closeSubpath()
        p.setPen(QPen(QColor(th.DARK.surface), 1.4))
        p.setBrush(QColor(th.DARK.text))
        p.drawPath(arrow)
        if self.caption:
            p.setFont(th.ui_font(12))
            w = min(self.W - 30, p.fontMetrics().horizontalAdvance(self.caption) + 16)
            bx, by = tx + 18, ty + 18
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(th.DARK.surface))
            p.drawRoundedRect(bx, by, w, 22, 8, 8)
            p.setPen(QColor(th.DARK.text))
            p.drawText(bx + 8, by + 15, p.fontMetrics().elidedText(self.caption, Qt.ElideRight, w - 14))
        p.end()


class Pointer(QObject):
    """Thread-safe handle on the Cursor: glide() blocks the worker until the cursor arrives, so the action happens
    where you saw the pointer go."""
    _glide = Signal(int, int, str, object)
    _click = Signal()
    _done = Signal()

    def __init__(self, cursor: Cursor):
        super().__init__()
        self.cursor = cursor
        self._glide.connect(cursor.glide, Qt.QueuedConnection)
        self._click.connect(cursor.click, Qt.QueuedConnection)
        self._done.connect(cursor.done, Qt.QueuedConnection)

    def glide(self, x: int, y: int, caption: str = "", timeout: float = 2.0) -> bool:
        ev = threading.Event()
        self._glide.emit(int(x), int(y), caption, ev)
        return ev.wait(timeout)

    def click(self) -> None:
        self._click.emit()

    def done(self) -> None:
        self._done.emit()


class Body:
    """Keeps the orb in step with the app (polls its state twice a second: cheap, and no signals
    through every thread) and applies do-not-disturb."""

    def __init__(self, orb: Orb, state_fn, *, visible_fn=lambda: True, dnd_fn=do_not_disturb):
        self.orb, self.state_fn, self.visible_fn, self.dnd_fn = orb, state_fn, visible_fn, dnd_fn
        self.dnd = False
        self.timer = QTimer(orb)                            # lives as long as the orb
        self.timer.timeout.connect(self.tick)

    def start(self) -> None:
        self.tick()
        self.timer.start(500)

    def tick(self) -> None:
        dnd = self.dnd_fn()
        if dnd != self.dnd:
            log.info("do-not-disturb %s (fullscreen app)", "on" if dnd else "off")
            self.dnd = dnd
        show = self.visible_fn() and not dnd
        if show != self.orb.isVisible():
            self.orb.setVisible(show)
            if not show:
                self.orb.timer.stop()
        if show:
            self.orb.set_state(self.state_fn())
