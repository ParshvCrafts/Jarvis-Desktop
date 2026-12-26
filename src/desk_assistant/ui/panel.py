"""The conversation panel: a small always-on-top window above the taskbar.

It never steals focus unless you click into it or summon it, and hides itself after a quiet spell unless
pinned. Drag the top row to move it, drag any edge to resize; Esc hides it. Size and place are remembered.

Each turn is its own widget: what you said sits right in a raised block, a reply is plain text on the panel, an
approval is a block with real buttons. Real buttons are also the safety property: replies can quote web pages,
and no text in a reply can turn into something that approves an action."""
from __future__ import annotations

import logging
import time
from collections import deque

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QGuiApplication,
    QPainter,
    QPalette,
    QPen,
    QPolygonF,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFormat,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ..win.winutil import force_foreground
from . import theme as th

log = logging.getLogger("desk.ui")
HIDE_AFTER_MS = 15000
MIN_W, MIN_H = 320, 260
DEFAULT_SIZE = (400, 480)
KEEP_TURNS = 60            # a waiting card is kept however old it is
EDGE = 6                   # px of border that resizes
SUGGESTIONS = ("What's the weather today?", "Play some lofi", "Set a timer for 25 minutes")
STATE_TEXT = {"idle": "Ready", "listening": "Listening", "thinking": "Thinking", "speaking": "Speaking",
              "working": "Working on your screen", "waiting": "Needs you", "error": "Offline", "sleep": "Resting"}


def style(t: th.Theme) -> str:
    return f"""
QWidget#panel {{ background: {t.surface}; }}
QWidget#thread, QScrollArea {{ background: transparent; border: none; }}
QLabel {{ color: {t.text}; background: transparent; }}
QLabel#detail, QLabel#notice, QLabel#cardhint, QLabel#outcome, QLabel#hint {{ color: {t.muted}; }}
QFrame#said, QFrame#composer {{ background: {t.raised}; border-radius: 10px; }}
QFrame#composer {{ border: 1px solid {t.line}; }}
QFrame#composer[focused="true"] {{ border: 1px solid {t.muted}; }}
QFrame#card {{ background: {t.surface}; border: 1px solid {t.accent}; border-radius: 10px; }}
QFrame#card[settled="true"] {{ border: 1px solid {t.line}; }}
QPlainTextEdit, QTextBrowser {{ background: transparent; border: none; color: {t.text};
    selection-background-color: {t.accent}; selection-color: {t.on_accent}; }}
QPushButton {{ border-radius: 8px; padding: 0 16px; min-height: 32px; }}
QPushButton#approve {{ background: {t.accent}; color: {t.on_accent}; border: 1px solid {t.accent}; }}
QPushButton#approve:hover {{ background: {QColor(t.accent).lighter(110).name()}; }}
QPushButton#approve:pressed {{ background: {QColor(t.accent).darker(108).name()}; }}
QPushButton#deny {{ background: transparent; color: {t.text}; border: 1px solid {t.line}; }}
QPushButton#deny:hover {{ background: {t.raised}; }}
QPushButton#approve:focus, QPushButton#deny:focus {{ border: 2px solid {t.text}; }}
QPushButton#suggestion {{ background: transparent; color: {t.muted}; border: none; border-radius: 0; text-align: left;
    padding: 0; min-height: 38px; border-top: 1px solid {t.line}; }}
QPushButton#suggestion:hover, QPushButton#suggestion:focus {{ color: {t.text}; border-top: 1px solid {t.muted}; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {t.line}; border-radius: 3px; min-height: 28px; margin-right: 2px; }}
QScrollBar::handle:vertical:hover {{ background: {t.muted}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; height: 0; }}
"""


class Mark(QWidget):
    """The small live mark in the top row."""

    def __init__(self, panel: Panel):
        super().__init__()
        self.panel = panel
        self.setFixedSize(20, 20)

    def paintEvent(self, _e):
        p = QPainter(self)
        th.draw_mark(p, QRectF(self.rect()).adjusted(1, 1, -1, -1), self.panel.state, time.monotonic(),
                     self.panel.levels[-1] if self.panel.levels else 0.0, self.panel.theme)
        p.end()


class SignalLine(QWidget):
    """The rule above the text box is the instrument: flat at rest, the real sound level while you or the assistant talk."""

    def __init__(self, panel: Panel):
        super().__init__()
        self.panel = panel
        self.setFixedHeight(22)

    def paintEvent(self, _e):
        p, t = QPainter(self), self.panel.theme
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        ys = th.signal_points(self.panel.state, time.monotonic(), list(self.panel.levels), self.width())
        live = any(abs(y) > 0.02 for y in ys)
        mid, amp = self.height() / 2, self.height() / 2 - 2
        step = self.width() / (len(ys) - 1)
        colour = t.accent if self.panel.state == "waiting" else t.signal if live else t.line
        p.setPen(QPen(QColor(colour), 1.4 if live else 1))
        p.drawPolyline(QPolygonF([QPointF(i * step, mid - y * amp) for i, y in enumerate(ys)]))
        p.end()


class Header(QWidget):
    """The top row; dragging it moves the panel (Windows' own move, so snapping works)."""

    def __init__(self, panel: Panel):
        super().__init__()
        self.panel = panel

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and (w := self.panel.windowHandle()):
            w.startSystemMove()


class Reply(QTextBrowser):
    """One reply: Markdown shown formatted, as tall as its text. Raw HTML in it is shown as text, never obeyed,
    and nothing it names is loaded: replies can quote web pages."""

    def __init__(self, theme: th.Theme):
        super().__init__()
        self.theme, self.source = theme, ""
        self.setOpenLinks(False)
        self.anchorClicked.connect(self._open)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.document().setDocumentMargin(0)
        self.document().setIndentWidth(18)
        self.setFont(th.ui_font())

    def loadResource(self, kind, url):
        return None

    def _open(self, url: QUrl) -> None:
        if url.scheme() in ("http", "https"):
            QDesktopServices.openUrl(url)

    def show_markdown(self, text: str) -> None:
        self.source = text
        f = QTextDocument.MarkdownFeature
        self.document().setMarkdown(text, QTextDocument.MarkdownFeature(f.MarkdownDialectGitHub.value
                                                                        | f.MarkdownNoHTML.value))
        self._typeset()
        self.fit()

    def _typeset(self) -> None:
        """Even rhythm: Qt's Markdown gives headings web-page sizes and code no background."""
        cur, block = QTextCursor(self.document()), self.document().begin()
        cur.beginEditBlock()
        first = True
        while block.isValid():
            old, bf = block.blockFormat(), QTextBlockFormat()
            code = any(old.hasProperty(x) for x in (QTextFormat.Property.BlockCodeFence,
                                                    QTextFormat.Property.BlockCodeLanguage))
            listed = block.textList() is not None
            bf.setLineHeight(100 if code else 138, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
            bf.setTopMargin(0 if first or code else 3 if listed else 8)
            bf.setBottomMargin(0)
            if code:
                bf.setBackground(QColor(self.theme.raised))
            cur.setPosition(block.position())
            cur.mergeBlockFormat(bf)
            if old.headingLevel():
                cf = QTextCharFormat()
                cf.setProperty(QTextFormat.Property.FontSizeAdjustment, 0)
                cf.setFontWeight(QFont.Weight.DemiBold)
                cur.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
                cur.mergeCharFormat(cf)
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                if frag.isValid() and frag.charFormat().isAnchor():      # Markdown bakes in the system link blue
                    cur.setPosition(frag.position())
                    cur.setPosition(frag.position() + frag.length(), QTextCursor.MoveMode.KeepAnchor)
                    cf = QTextCharFormat()
                    cf.setForeground(QColor(self.theme.text))
                    cf.setFontUnderline(True)
                    cur.mergeCharFormat(cf)
                if frag.isValid() and (code or frag.charFormat().fontFixedPitch()):
                    cur.setPosition(frag.position())
                    cur.setPosition(frag.position() + frag.length(), QTextCursor.MoveMode.KeepAnchor)
                    cf = QTextCharFormat()
                    cf.setFontFamilies([th.mono_family()])
                    cf.setProperty(QTextFormat.Property.FontPixelSize, 13)
                    if not code:
                        cf.setBackground(QColor(self.theme.raised))
                    cur.mergeCharFormat(cf)
                it += 1
            first = False
            block = block.next()
        cur.endEditBlock()

    def fit(self) -> None:
        self.document().setTextWidth(max(80, self.viewport().width()))
        self.setFixedHeight(int(self.document().size().height()) + 2)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if e.size().width() != e.oldSize().width():
            self.fit()

    def wheelEvent(self, e):
        e.ignore()                                         # the thread scrolls, not one reply


def _label(text: str, name: str = "", px: int = 14, weight=QFont.Weight.Normal) -> QLabel:
    lab = QLabel(text)
    lab.setTextFormat(Qt.TextFormat.PlainText)             # never HTML: card text and transcripts are data
    lab.setWordWrap(True)
    lab.setObjectName(name)
    lab.setFont(th.ui_font(px, weight))
    return lab


class Said(QWidget):
    """What you typed or said: right side, as wide as its text, at most 84 % of the row."""

    def __init__(self, text: str, spoken: bool):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch(1)
        self.box = QFrame()
        self.box.setObjectName("said")
        inner = QHBoxLayout(self.box)
        inner.setContentsMargins(12, 7, 12, 8)
        self.label = _label(text)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        inner.addWidget(self.label)
        self.setAccessibleName("You said" if spoken else "You typed")
        row.addWidget(self.box)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        fm, limit = self.label.fontMetrics(), int(self.width() * 0.84) - 24
        want = max((fm.horizontalAdvance(line) for line in self.label.text().split("\n")), default=0) + 4
        self.label.setFixedWidth(max(20, min(want, limit)))


class Card(QFrame):
    """An action that waits for you: what will happen, Approve, Deny. Settled, it shrinks to its outcome."""

    def __init__(self, text: str, on_decide):
        super().__init__()
        self.setObjectName("card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 14)
        lay.setSpacing(6)
        self.title = _label("Approval needed", weight=QFont.Weight.DemiBold)
        self.body = _label(text)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.actions = QWidget()
        row = QHBoxLayout(self.actions)
        row.setContentsMargins(0, 6, 0, 0)
        row.setSpacing(8)
        self.approve, self.deny = QPushButton("Approve"), QPushButton("Deny")
        for b, name in ((self.approve, "approve"), (self.deny, "deny")):
            b.setObjectName(name)
            b.setFont(th.ui_font(14, QFont.Weight.DemiBold if name == "approve" else QFont.Weight.Normal))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, d=name: on_decide(d))
            row.addWidget(b)
        row.addWidget(_label("or say it", "cardhint", 13))
        row.addStretch(1)
        self.outcome = _label("", "outcome", 13)
        self.outcome.hide()
        for w in (self.title, self.body, self.actions, self.outcome):
            lay.addWidget(w)

    def set_state(self, state: str) -> None:
        waiting = state == "waiting"
        for b in (self.approve, self.deny):
            b.setEnabled(waiting)
        self.actions.setVisible(waiting)
        self.outcome.setVisible(not waiting)
        self.outcome.setText("Sending your answer…" if state == "sending" else state[:1].upper() + state[1:])
        self.title.setVisible(waiting)
        self.setProperty("settled", not waiting)
        self.style().unpolish(self)
        self.style().polish(self)


class Composer(QPlainTextEdit):
    """The text box: Enter sends, Shift+Enter starts a new line, grows to five lines."""
    submitted = Signal()

    def __init__(self):
        super().__init__()
        self.setFont(th.ui_font())
        self.setTabChangesFocus(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.document().setDocumentMargin(0)
        self.setViewportMargins(0, 6, 0, 0)
        self.textChanged.connect(self._grow)
        self._grow()

    def _grow(self) -> None:
        line = self.fontMetrics().lineSpacing()
        rows = max(1, min(5, int(self.document().size().height())))   # QPlainTextEdit counts laid-out lines
        self.setFixedHeight(rows * line + 13)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._grow()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not e.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.submitted.emit()
        else:
            super().keyPressEvent(e)

    def insertFromMimeData(self, source):
        self.insertPlainText(source.text())


class Welcome(QWidget):
    """Before the first turn: how to start, and three things to try."""

    def __init__(self, on_pick, hint: str):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(_label("What can I do for you?", px=18, weight=QFont.Weight.DemiBold))
        lay.addWidget(_label(hint, "hint", 13))
        lay.addSpacing(14)
        for s in SUGGESTIONS:
            b = QPushButton(s)
            b.setObjectName("suggestion")
            b.setFont(th.ui_font())
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, s=s: on_pick(s))
            lay.addWidget(b)


class Panel(QWidget):
    def __init__(self, on_send, on_stop, status_text, prefs=None, on_card=lambda card_id, decision: None,
                 on_talk=None, state_fn=None, level_fn=None,
                 hint: str = "Press Ctrl+Alt+Space to talk, or type below.", name: str = "Jarvis"):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setObjectName("panel")
        self.name = name
        self.setWindowTitle(name)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.on_send, self.on_stop, self.status_text, self.prefs = on_send, on_stop, status_text, prefs
        self.on_card, self.on_talk, self.hint = on_card, on_talk, hint
        self.state_fn, self.level_fn = state_fn, level_fn
        self.state = "idle"
        self.levels: deque[float] = deque(maxlen=24)
        self.turns: list[tuple[str, str]] = []             # (speaker, text); ("Card", card id)
        self.rows: list[QWidget] = []                      # the widget of each turn, same order
        self.cards: dict[str, dict] = {}                   # card id -> card (text, state)
        self.last_used = 0.0                               # when you last typed, spoke or opened the panel
        self.follow = True                                 # stick to the newest line unless you scrolled up
        self.theme = th.resolve(prefs.get("theme", "dark") if prefs is not None else "dark")
        self._build()
        self.setMinimumSize(MIN_W, MIN_H)
        w, h = (prefs.get("panel_size") if prefs is not None else None) or DEFAULT_SIZE
        self.resize(max(MIN_W, int(w)), max(MIN_H, int(h)))
        self.hide_timer = QTimer(self, singleShot=True, timeout=self._maybe_hide)
        self.save_timer = QTimer(self, singleShot=True, timeout=self.remember)
        self.render_timer = QTimer(self, singleShot=True, timeout=self._render_last)
        self.status_timer = QTimer(self, interval=1000, timeout=self._refresh_status)
        self.status_timer.start()
        self.frame_timer = QTimer(self, interval=33, timeout=self._frame)
        self._refresh_status()

    def _build(self) -> None:
        t = self.theme
        self.setStyleSheet(style(t))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(EDGE, EDGE, EDGE, EDGE)
        lay.setSpacing(0)
        self.header = Header(self)
        self.header.setFixedHeight(38)
        head = QHBoxLayout(self.header)
        head.setContentsMargins(10, 0, 2, 0)
        head.setSpacing(2)
        self.mark = Mark(self)
        self.status = _label("", "status", 13, QFont.Weight.DemiBold)
        self.detail = _label("", "detail", 13)
        for lab in (self.status, self.detail):
            lab.setWordWrap(False)
        self.detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.pin_btn = th.IconButton("pin", "Keep the panel open", t)
        self.pin_btn.setCheckable(True)
        self.pin_btn.setChecked(bool(self.prefs is not None and self.prefs.get("panel_pinned", False)))
        self.pin_btn.toggled.connect(self._pin)
        self.close_btn = th.IconButton("close", f"Hide (Esc). {self.name} keeps running", t)
        self.close_btn.clicked.connect(self.hide)
        head.addWidget(self.mark)
        head.addSpacing(8)
        head.addWidget(self.status)
        head.addSpacing(6)
        head.addWidget(self.detail, 1)
        head.addWidget(self.pin_btn)
        head.addWidget(self.close_btn)
        lay.addWidget(self.header)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        self.thread_box = QWidget()
        self.thread_box.setObjectName("thread")
        self.thread_lay = QVBoxLayout(self.thread_box)
        self.thread_lay.setContentsMargins(12, 8, 10, 8)
        self.thread_lay.setSpacing(14)
        self.welcome = Welcome(self._pick, self.hint)
        self.thread_lay.addWidget(self.welcome)
        self.thread_lay.addStretch(1)
        self.scroll.setWidget(self.thread_box)
        bar = self.scroll.verticalScrollBar()
        bar.rangeChanged.connect(lambda _lo, hi: bar.setValue(hi) if self.follow else None)
        bar.valueChanged.connect(self._scrolled)
        lay.addWidget(self.scroll, 1)

        foot = QVBoxLayout()
        foot.setContentsMargins(10, 0, 10, 8)
        foot.setSpacing(2)
        self.signal = SignalLine(self)
        foot.addWidget(self.signal)
        self.composer = QFrame()
        self.composer.setObjectName("composer")
        row = QHBoxLayout(self.composer)
        row.setContentsMargins(12, 4, 5, 4)
        row.setSpacing(2)
        self.input = Composer()
        self.input.setPlaceholderText(f"Ask {self.name}")
        self.input.setAccessibleName(f"Message {self.name}")
        pal = self.input.palette()
        pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(t.muted))
        self.input.setPalette(pal)
        self.input.submitted.connect(self._send)
        self.input.textChanged.connect(self._sendable)
        self.input.installEventFilter(self)
        self.mic_btn = th.IconButton("mic", "Talk (Ctrl+Alt+Space)", t)
        self.mic_btn.clicked.connect(lambda: self.on_talk and self.on_talk())
        self.mic_btn.setVisible(self.on_talk is not None)
        self.send_btn = th.IconButton("send", "Send (Enter)", t, solid=True)
        self.send_btn.setEnabled(False)
        self.send_btn.clicked.connect(self._send)
        self.stop_btn = th.IconButton("stop", "Stop", t, solid=True)
        self.stop_btn.setEnabled(False)
        self.stop_btn.hide()
        self.stop_btn.clicked.connect(lambda: self.on_stop())
        row.addWidget(self.input, 1, Qt.AlignmentFlag.AlignVCenter)
        for b in (self.mic_btn, self.send_btn, self.stop_btn):
            row.addWidget(b, 0, Qt.AlignmentFlag.AlignBottom)
        foot.addWidget(self.composer)
        lay.addLayout(foot)

    def set_theme(self, mode: str) -> None:
        """Rebuild in another theme; the conversation stays."""
        if self.prefs is not None:
            self.prefs.set("theme", mode)
        self.theme = th.resolve(mode)
        turns, busy, draft = self.turns, self.stop_btn.isEnabled(), self.input.toPlainText()
        spoken = [getattr(r, "spoken", False) for r in self.rows]
        old = self.layout()
        holder = QWidget()                                 # takes the old layout and its widgets down with it
        for w in (self.header, self.scroll, self.signal, self.composer):
            w.setParent(holder)
        holder.setLayout(old)
        holder.deleteLater()
        self.turns, self.rows = [], []
        self._build()
        for (who, text), was_spoken in zip(turns, spoken, strict=True):
            self._append(who, text, was_spoken)
        self.input.setPlainText(draft)
        self.busy(busy)
        self._refresh_status()
        if self.isVisible():
            th.native_frame(int(self.winId()), self.theme)

    # --- placement / visibility -------------------------------------------------------------
    def place(self) -> None:
        """Where you last left it, if that is still on a screen; else above the taskbar, bottom right."""
        saved = self.prefs.get("panel_pos") if self.prefs is not None else None
        if saved:
            spot = QRect(int(saved[0]), int(saved[1]), self.width(), self.height())
            if any(sc.availableGeometry().intersects(spot.adjusted(40, 40, -40, -40))
                   for sc in QGuiApplication.screens()):
                self.move(spot.topLeft())
                return
        area = QGuiApplication.primaryScreen().availableGeometry()       # excludes the taskbar
        self.move(QPoint(area.right() - self.width() - 16, area.bottom() - self.height() - 16))

    def remember(self) -> None:
        if self.prefs is not None:
            self.prefs.set("panel_pos", [self.x(), self.y()])
            self.prefs.set("panel_size", [self.width(), self.height()])

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.isVisible():
            self.save_timer.start(400)                     # once the drag settles, not on every pixel

    def moveEvent(self, e):
        super().moveEvent(e)
        if self.isVisible() and self.underMouse():         # dragged by hand; place() moves it without the mouse
            self.save_timer.start(400)

    def _edges(self, pos: QPoint) -> Qt.Edge:
        e = Qt.Edge(0)
        if pos.x() < EDGE:
            e |= Qt.Edge.LeftEdge
        if pos.x() >= self.width() - EDGE:
            e |= Qt.Edge.RightEdge
        if pos.y() < EDGE:
            e |= Qt.Edge.TopEdge
        if pos.y() >= self.height() - EDGE:
            e |= Qt.Edge.BottomEdge
        return e

    def mouseMoveEvent(self, e):
        edge = self._edges(e.position().toPoint())
        side = bool(edge & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge))
        level = bool(edge & (Qt.Edge.TopEdge | Qt.Edge.BottomEdge))
        falling = edge in (Qt.Edge.LeftEdge | Qt.Edge.TopEdge, Qt.Edge.RightEdge | Qt.Edge.BottomEdge)
        self.setCursor(Qt.CursorShape.SizeFDiagCursor if side and level and falling else
                       Qt.CursorShape.SizeBDiagCursor if side and level else
                       Qt.CursorShape.SizeHorCursor if side else
                       Qt.CursorShape.SizeVerCursor if level else Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, e):
        edge = self._edges(e.position().toPoint())
        if e.button() == Qt.MouseButton.LeftButton and edge and (w := self.windowHandle()):
            w.startSystemResize(edge)

    def leaveEvent(self, e):
        self.unsetCursor()
        super().leaveEvent(e)

    def showEvent(self, e):
        super().showEvent(e)
        th.native_frame(int(self.winId()), self.theme)
        self.frame_timer.start()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.frame_timer.stop()                            # nothing animates while hidden

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(e)

    def eventFilter(self, obj, e):
        if obj is self.input:
            if e.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
                self.composer.setProperty("focused", e.type() == QEvent.Type.FocusIn)
                self.composer.style().unpolish(self.composer)
                self.composer.style().polish(self.composer)
            elif e.type() == QEvent.Type.KeyPress and e.key() == Qt.Key.Key_Escape:
                self.hide()
                return True
        return super().eventFilter(obj, e)

    def _pin(self, on: bool) -> None:
        if self.prefs is not None:
            self.prefs.set("panel_pinned", bool(on))
        if not on:
            self.hide_timer.start(HIDE_AFTER_MS)

    def pop(self, focus: bool = False) -> None:
        """Show above the taskbar. focus=True (hotkey, tray click) makes it the active window so you can type at
        once; otherwise it appears without taking the focus."""
        appearing = not self.isVisible()
        self.place()
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, not focus)
        if appearing and th.motion_allowed():
            self.setWindowOpacity(0.0)
            self.fade = QPropertyAnimation(self, b"windowOpacity", self)
            self.fade.setDuration(110)
            self.fade.setEndValue(1.0)
            self.fade.setEasingCurve(QEasingCurve.Type.OutCubic)
            self.show()
            self.fade.start()
        else:
            self.show()
        self.raise_()
        if focus:
            force_foreground(int(self.winId()))
            self.activateWindow()
            self.input.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        self.hide_timer.start(HIDE_AFTER_MS)

    @Slot(str)
    def summon(self, _why: str = "") -> None:
        """Hotkey target (connected across threads: Qt queues it onto the UI thread)."""
        self.last_used = time.time()
        self.pop(focus=True)
        log.info("panel shown (%s), has keyboard: %s", _why or "summon", self.isActiveWindow())

    @Slot(str)
    def voice_phase(self, phase: str) -> None:
        """Voice threads report here (queued). Listening shows the panel without taking the keyboard: you may be
        typing elsewhere."""
        if phase == "listening" and not self.isVisible():
            self.pop(focus=False)
        self.hide_timer.start(HIDE_AFTER_MS)
        self._refresh_status()

    def _maybe_hide(self) -> None:
        if self.pin_btn.isChecked() or self.underMouse() or self.input.hasFocus() or self.stop_btn.isEnabled():
            self.hide_timer.start(HIDE_AFTER_MS)
        else:
            self.hide()

    def _refresh_status(self) -> None:
        """The state in one word, plus the app's own detail only when something is unusual."""
        text, link = self.status_text()
        if self.state_fn:
            self.state = self.state_fn()
        else:
            self.state = "error" if link != "up" else "thinking" if self.stop_btn.isEnabled() else "idle"
        if link != "up":
            self.status.setText(text[:1].upper() + text[1:])
            self.detail.setText("")
        else:
            self.status.setText(STATE_TEXT[self.state])
            detail = text.split(" · ", 1)[1] if " · " in text else ""
            self.detail.setText(detail)
            self.detail.setToolTip(detail)
        self.mark.update()
        self.signal.update()

    def _frame(self) -> None:
        """~30 fps, only while something is happening; a still panel does not repaint."""
        if self.state in ("listening", "speaking"):
            self.levels.append(max(0.0, min(1.0, self.level_fn() if self.level_fn else 0.0)))
        elif self.levels:
            self.levels.clear()
            self.signal.update()
        if self.state in ("listening", "speaking", "thinking", "working") and th.motion_allowed():
            self.mark.update()
            self.signal.update()

    # --- conversation ------------------------------------------------------------------------
    def _scrolled(self, value: int) -> None:
        self.follow = value >= self.scroll.verticalScrollBar().maximum() - 4

    def _pick(self, text: str) -> None:
        self.on_send(text)

    def _sendable(self) -> None:
        self.send_btn.setEnabled(bool(self.input.toPlainText().strip()))
        self._swap()

    def _swap(self) -> None:
        """One button slot: Stop while you wait, Send as soon as you type something new."""
        stop = self.stop_btn.isEnabled() and not self.send_btn.isEnabled()
        self.stop_btn.setVisible(stop)
        self.send_btn.setVisible(not stop)

    def _send(self) -> None:
        text = self.input.toPlainText().strip()
        if text:
            self.input.clear()
            self.on_send(text)

    def transcript(self) -> str:
        """Everything the thread shows, as plain text."""
        out = []
        for (_who, text), row in zip(self.turns, self.rows, strict=True):
            if isinstance(row, Reply):
                out.append(row.toPlainText())
            elif isinstance(row, Card):
                shown = [row.body.text()]
                shown += ["Approval needed", "Approve", "Deny"] if not row.actions.isHidden() else [row.outcome.text()]
                out += shown
            else:
                out.append(text)
        return "\n".join(out)

    def _append(self, who: str, text: str, spoken: bool = False) -> None:
        self.welcome.hide()
        if who == "Card":
            row = Card(self.cards[text]["text"], lambda d, tid=text: self._decide(tid, d))
            row.set_state(self.cards[text]["state"])
        elif who == "Assistant":
            row = Reply(self.theme)
            row.show_markdown(text)
        elif who == "Notice":
            row = _label(text, "notice", 13)
        else:
            row = Said(text, spoken)
        row.spoken = spoken
        self.thread_lay.insertWidget(self.thread_lay.count() - 1, row)
        self.turns.append((who, text))
        self.rows.append(row)
        self._trim()

    def _trim(self) -> None:
        """Keeps the last KEEP_TURNS, and any card still waiting for you."""
        i = 0
        while len(self.turns) > KEEP_TURNS and i < len(self.turns):
            who, text = self.turns[i]
            if who == "Card" and self.cards.get(text, {}).get("state") in ("waiting", "sending"):
                i += 1
                continue
            self.turns.pop(i)
            row = self.rows.pop(i)
            row.hide()
            row.deleteLater()

    def add(self, speaker: str, text: str, spoken: bool = False) -> None:
        if speaker == "You":
            self.follow = True                             # your own message always comes into view
        self._append(speaker, text, spoken)

    def stream(self, piece: str) -> None:
        if not self.turns or self.turns[-1][0] != "Assistant":
            self._append("Assistant", piece)
        else:
            self.turns[-1] = ("Assistant", self.turns[-1][1] + piece)
            if not self.render_timer.isActive():           # at most ~20 repaints a second, however fast it streams
                self.render_timer.start(50)
        self.hide_timer.start(HIDE_AFTER_MS)

    def _render_last(self) -> None:
        """Repaints the reply still growing (it may no longer be the last row: a card can land under it)."""
        for (who, text), row in zip(reversed(self.turns), reversed(self.rows), strict=True):
            if who == "Assistant":
                if row.source != text:
                    row.show_markdown(text)
                return

    def busy(self, on: bool) -> None:
        self.stop_btn.setEnabled(on)
        self._swap()
        if not on:
            self._render_last()
            self.hide_timer.start(HIDE_AFTER_MS)
        self._refresh_status()

    def add_card(self, card: dict) -> None:
        self.cards[card["card_id"]] = {**card, "state": "waiting"}
        self.follow = True
        self._append("Card", card["card_id"])

    def card_state(self, card_id: str, state: str) -> None:
        if card_id in self.cards:
            self.cards[card_id]["state"] = state
            for turn, row in zip(self.turns, self.rows, strict=True):
                if turn == ("Card", card_id):
                    row.set_state(state)

    def _decide(self, card_id: str, decision: str) -> None:
        if self.cards.get(card_id, {}).get("state") == "waiting":     # a second click does nothing
            self.card_state(card_id, "sending")
            self.on_card(card_id, decision)
