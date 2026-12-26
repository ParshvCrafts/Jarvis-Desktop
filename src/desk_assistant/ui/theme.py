"""One visual language for the panel, the orb, the tray icon and the agent cursor.

A quiet instrument: warm graphite, plain type, and one amber light that means exactly one thing, "you are
needed". Everything else (listening, thinking, speaking) is told by the SHAPE of the mark and by the signal
line, so it also reads without colour. Icons and the mark are drawn in code: sharp at any scale, no assets."""
from __future__ import annotations

import ctypes
import math
import sys
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QAbstractButton


@dataclass(frozen=True)
class Theme:
    name: str
    surface: str       # the panel
    raised: str        # what you said, the text box, code
    line: str          # hairlines and borders
    text: str
    muted: str         # secondary text (AA on surface and raised)
    accent: str        # amber: needs you. Never decoration
    on_accent: str
    danger: str
    signal: str        # the mark and the signal line at work


DARK = Theme("dark", surface="#1c1a18", raised="#292623", line="#3d3934", text="#ece8e1", muted="#aaa297",
             accent="#f0a63a", on_accent="#231703", danger="#f08a76", signal="#ece8e1")
LIGHT = Theme("light", surface="#f8f8f6", raised="#ebeae7", line="#cfcdc8", text="#23211e", muted="#625d55",
              accent="#e39a26", on_accent="#231703", danger="#b23a24", signal="#23211e")
MODES = ("dark", "light", "auto")


def resolve(mode: str | None) -> Theme:
    """"auto" follows Windows' light/dark setting; anything unknown is dark."""
    if mode == "auto":
        return LIGHT if QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Light else DARK
    return LIGHT if mode == "light" else DARK


def _family(*wanted: str) -> str:
    have = set(QFontDatabase.families())
    return next((f for f in wanted if f in have), wanted[-1])


def ui_font(px: int = 14, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    f = QFont(_family("Segoe UI Variable Text", "Segoe UI"))
    f.setPixelSize(px)
    f.setWeight(weight)
    return f


def mono_family() -> str:
    return _family("Cascadia Mono", "Consolas")


def motion_allowed() -> bool:
    """Windows' "Animation effects" switch (Settings > Accessibility > Visual effects)."""
    if sys.platform != "win32":
        return True
    on = ctypes.c_int(1)
    try:
        ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)   # SPI_GETCLIENTAREAANIMATION
    except OSError:
        return True
    return bool(on.value)


def native_frame(hwnd: int, theme: Theme) -> None:
    """Windows 11's own rounded corners, hairline and shadow on a frameless window; a no-op elsewhere."""
    if sys.platform != "win32":
        return
    try:
        dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute
        c = QColor(theme.line)
        for attr, value in ((33, 2), (34, c.red() | c.green() << 8 | c.blue() << 16)):   # corners: round; border
            v = ctypes.c_int(value)
            dwm(ctypes.c_void_p(hwnd), attr, ctypes.byref(v), ctypes.sizeof(v))
    except OSError:
        pass


# --- the mark ------------------------------------------------------------------------------------
STATES = ("idle", "listening", "thinking", "speaking", "working", "waiting", "error", "sleep")


def draw_mark(p: QPainter, box: QRectF, state: str, t: float, level: float, theme: Theme, ground: bool = False) -> None:
    """A ring and a core. idle: both at rest. listening/speaking: the core follows the real sound level.
    thinking/working: an arc travels the ring. waiting: solid amber. error: a broken ring. sleep: ring only.
    ground=True adds a dark disc behind it, so it reads on any wallpaper."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    mid, r = box.center(), min(box.width(), box.height()) / 2
    if ground:
        disc = QColor(theme.surface)
        disc.setAlpha(238)
        p.setPen(QPen(QColor(theme.line), max(1.0, r * 0.03)))
        p.setBrush(disc)
        p.drawEllipse(mid, r - 1, r - 1)
        r *= 0.62
    stroke = max(1.4, r * 0.15)
    ring = r - stroke / 2
    arc = QRectF(mid.x() - ring, mid.y() - ring, 2 * ring, 2 * ring)
    colour = QColor({"waiting": theme.accent, "error": theme.danger}.get(state, theme.signal))
    faint = QColor(colour)
    faint.setAlpha(70)

    def pen(c: QColor) -> QPen:
        q = QPen(c, stroke)
        q.setCapStyle(Qt.PenCapStyle.RoundCap)
        return q
    p.setBrush(Qt.BrushStyle.NoBrush)
    core = 0.0
    if state in ("thinking", "working"):
        p.setPen(pen(faint))
        p.drawEllipse(mid, ring, ring)
        p.setPen(pen(colour))
        turn = 0.9 if state == "thinking" else 1.4
        for k in range(1 if state == "thinking" else 2):
            p.drawArc(arc, int((90 - 360 * turn * t - 180 * k) % 360 * 16), -80 * 16)
        core = 0.22
    elif state == "error":
        p.setPen(pen(colour))
        p.drawArc(arc, 60 * 16, 240 * 16)
    elif state == "sleep":
        p.setPen(pen(faint))
        p.drawEllipse(mid, ring, ring)
    else:
        p.setPen(pen(colour))
        p.drawEllipse(mid, ring, ring)
        core = {"idle": 0.26, "waiting": 0.46}.get(state, 0.24 + 0.34 * max(0.0, min(1.0, level)))
    if core:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(colour)
        p.drawEllipse(mid, r * core, r * core)
    p.restore()


def mark_icon(theme: Theme = DARK) -> QIcon:
    """The tray icon: the mark at rest on its disc (readable on light and dark taskbars), at every tray size."""
    icon = QIcon()
    for size in (16, 20, 24, 32, 48, 64):
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        draw_mark(p, QRectF(0, 0, size, size), "idle", 0.0, 0.0, theme, ground=True)
        p.end()
        icon.addPixmap(pm)
    return icon


# --- icons: one 20-unit grid, one stroke weight --------------------------------------------------
def _pin(path: QPainterPath) -> None:
    for a, b in (((7, 3.5), (13, 3.5)), ((8, 3.5), (8, 8.5)), ((12, 3.5), (12, 8.5)), ((8, 8.5), (5.5, 11.5)),
                 ((12, 8.5), (14.5, 11.5)), ((5.5, 11.5), (14.5, 11.5)), ((10, 11.5), (10, 16.5))):
        path.moveTo(*a)
        path.lineTo(*b)


def _close(path: QPainterPath) -> None:
    for a, b in (((5.5, 5.5), (14.5, 14.5)), ((14.5, 5.5), (5.5, 14.5))):
        path.moveTo(*a)
        path.lineTo(*b)


def _mic(path: QPainterPath) -> None:
    path.addRoundedRect(QRectF(7.5, 3, 5, 8.5), 2.5, 2.5)
    path.moveTo(5, 9.5)
    path.arcTo(QRectF(5, 4.5, 10, 10), 180, 180)
    path.moveTo(10, 14.5)
    path.lineTo(10, 17)


def _send(path: QPainterPath) -> None:
    path.moveTo(10, 16)
    path.lineTo(10, 4.5)
    path.moveTo(5.5, 9)
    path.lineTo(10, 4.5)
    path.lineTo(14.5, 9)


def _stop(path: QPainterPath) -> None:
    path.addRoundedRect(QRectF(6, 6, 8, 8), 1.5, 1.5)


GLYPHS = {"pin": _pin, "close": _close, "mic": _mic, "send": _send, "stop": _stop}


class IconButton(QAbstractButton):
    """A drawn icon with real hover, press, checked, disabled and keyboard-focus states."""

    def __init__(self, glyph: str, name: str, theme: Theme, size: int = 30, solid: bool = False):
        super().__init__()
        self.glyph, self.theme, self.solid = glyph, theme, solid
        self.setFixedSize(QSize(size, size))
        self.setAccessibleName(name)
        self.setToolTip(name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def enterEvent(self, e):
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _e):
        t, p = self.theme, QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        solid = self.solid and self.isEnabled()
        if solid or (self.isEnabled() and (self.underMouse() or self.isDown() or self.isChecked())):
            fill = QColor(t.text if solid else t.raised)
            if solid and (self.underMouse() or self.isDown()):
                fill.setAlpha(200 if self.isDown() else 225)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(box, 8, 8)
        if self.hasFocus():
            p.setPen(QPen(QColor(t.text), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(box, 8, 8)
        lit = self.underMouse() or self.isChecked()
        ink = QColor(t.surface if solid else t.text if lit and self.isEnabled() else t.muted)
        if not self.isEnabled():
            ink.setAlpha(110)
        path = QPainterPath()
        GLYPHS[self.glyph](path)
        scale = 20 / 20 if self.width() >= 28 else 0.8
        p.translate(QPointF(self.width() / 2 - 10 * scale, self.height() / 2 - 10 * scale))
        p.scale(scale, scale)
        pen = QPen(ink, 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(ink if self.glyph == "stop" or (self.glyph == "pin" and self.isChecked()) else Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.end()


def signal_points(state: str, t: float, levels: list[float], width: float) -> list[float]:
    """Heights (-1..1) of the signal line, one per 2 px. listening/speaking: the recent real sound levels, newest in
    the middle and running outwards; thinking: one slow pulse travels along it; anything else: flat."""
    n = max(2, int(width // 2))
    if state in ("listening", "speaking") and levels:
        half = n / 2
        out = []
        for i in range(n):
            far = abs(i - half) / half
            back = far * (len(levels) - 1)
            k = int(back)
            a, b = levels[-1 - k], levels[-1 - min(len(levels) - 1, k + 1)]
            lv = a + (b - a) * (back - k)
            out.append(math.sin(abs(i - half) * 0.55 - t * 14) * lv * (1 - far) ** 0.7)
        return out
    if state in ("thinking", "working"):
        at = (t * 0.55) % 1.3 - 0.15
        return [math.exp(-((i / n - at) / 0.045) ** 2) * 0.55 for i in range(n)]
    return [0.0] * n
