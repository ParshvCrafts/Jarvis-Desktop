"""What you see while controlling the computer by voice: a number on each control, and one strip that says what was
heard and what happened. Neither takes focus or clicks. Controls come in physical pixels, Qt
draws in logical ones: to_logical is the only place that converts."""
from __future__ import annotations

from PySide6.QtCore import QObject, QPoint, QRect, QRectF, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent, QColor, QFont, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import theme as th

FLAGS = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
         | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.WindowTransparentForInput)
POINT_S = 6
LABELS_S = 30                                              # numbers nobody uses go away
STAY_MS = {"busy": 20_000, "ask": 10_000, "no": 5000, "unconfirmed": 5000, "done": 2200, "help": 15_000}


def to_logical(x: float, y: float, screens: list[tuple]) -> tuple[int, float, float] | None:
    """(screen index, x, y inside that screen) of a physical point. screens: (left, top, width, height, ratio) as
    Qt has them: the corner in physical pixels, the size already divided by the ratio."""
    for i, (left, top, w, h, ratio) in enumerate(screens):
        if left <= x < left + w * ratio and top <= y < top + h * ratio:
            return i, (x - left) / ratio, (y - top) / ratio
    return None


def qt_screens() -> list[tuple]:
    return [(g.left(), g.top(), g.width(), g.height(), s.devicePixelRatio())
            for s in QGuiApplication.screens() for g in (s.geometry(),)]


class Overlay(QWidget):
    def __init__(self):
        super().__init__(None, FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)


class Labels(Overlay):
    """The numbers on one screen. Placed on a control's top left corner, so its text stays readable."""

    def __init__(self, theme_fn=lambda: th.DARK):
        super().__init__()
        self.theme_fn = theme_fn
        self.marks: list[tuple[int, float, float]] = []
        self.rings: list[QRectF] = []

    def paintEvent(self, _e) -> None:
        p, t = QPainter(self), self.theme_fn()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(th.ui_font(12, QFont.Weight.DemiBold))
        for r in self.rings:                               # a light line inside a dark one shows on any page
            for color, width in ((t.surface, 7), (t.accent, 3)):
                p.setPen(QPen(QColor(color), width))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(r.adjusted(-5, -5, 5, 5), 8, 8)
        fm = p.fontMetrics()
        for n, x, y in self.marks:
            w, h = fm.horizontalAdvance(str(n)) + 8, fm.height() + 1
            box = QRectF(min(max(0.0, x - 4), self.width() - w), min(max(0.0, y - 5), self.height() - h), w, h)
            p.setPen(QPen(QColor(t.line), 1))
            p.setBrush(QColor(t.surface))
            p.drawRoundedRect(box, 4, 4)
            p.setPen(QColor(t.text))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, str(n))
        p.end()


class Strip(Overlay):
    """One line (more for a list) at the bottom centre of the screen you are on. Amber means it needs you."""

    def __init__(self, theme_fn=lambda: th.DARK, level_fn=lambda: 0.0, name: str = "Jarvis"):
        super().__init__()
        self.setAccessibleName(f"{name} voice control")
        self.theme_fn, self.level_fn = theme_fn, level_fn
        self.state, self.text, self.t = "", "", 0.0
        self.hide_timer = QTimer(self, singleShot=True, timeout=self.hide)
        self.beat = QTimer(self, interval=40, timeout=self._beat)

    def _beat(self) -> None:
        self.t += 0.04
        self.update()

    def say(self, state: str, text: str, at: QPoint | None = None) -> None:
        self.state, self.text = state, text
        screen = (QGuiApplication.screenAt(at) if at is not None else None) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        fm = self._metrics()
        box = fm.boundingRect(QRect(0, 0, min(620, area.width() - 80), 2000), Qt.TextFlag.TextWordWrap, text)
        w, h = box.width() + 60, max(40, box.height() + 20)
        self.setGeometry(area.center().x() - w // 2, area.bottom() - h - 24, w, h)
        self.show()
        self.raise_()
        self.update()
        self.beat.start() if state in ("listening", "busy") and th.motion_allowed() else self.beat.stop()
        self.hide_timer.stop() if state == "listening" else self.hide_timer.start(STAY_MS.get(state, 4000))
        self.setAccessibleDescription(text)
        # for screen readers. Not Event.Alert: with that one Qt plays the Windows error sound each time
        QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(self, text))

    def _metrics(self):
        self.setFont(th.ui_font(14))
        return self.fontMetrics()

    def hideEvent(self, e) -> None:
        self.beat.stop()
        super().hideEvent(e)

    def paintEvent(self, _e) -> None:
        p, t = QPainter(self), self.theme_fn()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        needs_you = self.state == "ask"
        p.setPen(QPen(QColor(t.accent if needs_you else t.line), 1.5 if needs_you else 1))
        p.setBrush(QColor(t.surface))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 12, 12)
        mark = {"listening": "listening", "busy": "thinking", "ask": "waiting", "no": "error"}.get(self.state, "idle")
        th.draw_mark(p, QRectF(14, self.height() / 2 - 10, 20, 20), mark, self.t, self.level_fn(), t)
        p.setPen(QColor(t.text))
        p.setFont(th.ui_font(14))
        p.drawText(self.rect().adjusted(46, 8, -12, -8), Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap, self.text)
        p.end()


class Screen(QObject):
    """Handle for the worker threads: every call is queued onto the UI thread. seen() is what is on the screen now."""
    _say = Signal(str, str, object)
    _labels = Signal(list, int)
    _point = Signal(list, int)
    _hide = Signal()

    def __init__(self, foreground, theme_fn=lambda: th.DARK, level_fn=lambda: 0.0, on_gone=lambda: None,
                 ours=lambda hwnd: False, same_app=lambda a, b: a == b, name: str = "Jarvis"):
        super().__init__()
        self.foreground, self.theme_fn, self.on_gone = foreground, theme_fn, on_gone
        self.ours, self.same_app = ours, same_app
        self.strip = Strip(theme_fn, level_fn, name)
        self.sheets: list[Labels] = []
        self.hwnd, self.ticks, self.stay_s = 0, 0, LABELS_S
        self.watch = QTimer(self, interval=200, timeout=self._watch)
        self._say.connect(self._on_say, Qt.ConnectionType.QueuedConnection)
        self._labels.connect(self._on_labels, Qt.ConnectionType.QueuedConnection)
        self._point.connect(self._on_point, Qt.ConnectionType.QueuedConnection)
        self._hide.connect(self._on_hide, Qt.ConnectionType.QueuedConnection)

    def say(self, state: str, text: str, window: tuple | None = None) -> None:
        self._say.emit(state, text, window)

    def labels(self, marks: list[tuple[int, tuple]], hwnd: int) -> None:
        """marks: (number, physical rect)."""
        self._labels.emit(marks, hwnd)

    def point(self, rects: list[tuple], hwnd: int) -> None:
        """A ring around each of these places (physical rects)."""
        self._point.emit(rects, hwnd)

    def hide_labels(self) -> None:
        self._hide.emit()

    @Slot(str, str, object)
    def _on_say(self, state: str, text: str, window) -> None:
        at = None
        if window is not None:
            hit = to_logical((window[0] + window[2]) / 2, (window[1] + window[3]) / 2, screens := qt_screens())
            if hit is not None:
                i, x, y = hit
                at = QPoint(int(screens[i][0] + x), int(screens[i][1] + y))
        self.strip.say(state, text, at)

    @Slot(list, int)
    def _on_labels(self, marks: list, hwnd: int) -> None:
        self._sheets([(n, r) for n, r in marks], hwnd, LABELS_S)

    @Slot(list, int)
    def _on_point(self, rects: list, hwnd: int) -> None:
        self._sheets([(0, r) for r in rects], hwnd, POINT_S)

    def _sheets(self, marks: list, hwnd: int, secs: float) -> None:
        """One see-through window per screen. Number 0 is a ring."""
        self._clear()
        screens = qt_screens()
        per: dict[int, list] = {}
        for n, r in marks:
            if (hit := to_logical((r[0] + r[2]) / 2, (r[1] + r[3]) / 2, screens)) is None:
                continue
            i, _, _ = hit
            left, top, _, _, ratio = screens[i]
            per.setdefault(i, []).append((n, *((v - o) / ratio for v, o in zip(r, (left, top, left, top), strict=True))))
        for i, found in per.items():
            sheet = Labels(self.theme_fn)
            sheet.marks = [(n, x, y) for n, x, y, _, _ in found if n]
            sheet.rings = [QRectF(x, y, x2 - x, y2 - y) for n, x, y, x2, y2 in found if not n]
            sheet.setGeometry(*(int(v) for v in screens[i][:4]))
            sheet.show()
            self.sheets.append(sheet)
        self.hwnd, self.ticks, self.stay_s = hwnd, 0, secs
        if self.sheets:
            self.watch.start()

    def _clear(self) -> None:
        self.watch.stop()
        for s in self.sheets:
            s.hide()
            s.deleteLater()
        self.sheets = []

    @Slot()
    def _on_hide(self) -> None:
        self._clear()

    def _watch(self) -> None:
        """The numbers belong to one window: gone when you leave it, or after a while. A ring may be on an open menu."""
        self.ticks += 1
        fg = self.foreground()                             # the assistant's panel is not leaving: you type "> 5" there
        numbers = any(sheet.marks for sheet in self.sheets)
        here = fg == self.hwnd or self.ours(fg) or not numbers and self.same_app(fg, self.hwnd)
        if not here or self.ticks * 0.2 > self.stay_s:
            self._clear()
            if numbers:                                    # a ring only points: nothing hangs on it
                self.on_gone()
