"""Renders the demo clip and the social preview picture with the app's own panel, strip, numbers and rings, off screen.
What happens in it is scripted, and the budget window is only a stage.

    python scripts/capture_demo.py [folder for the MP4]        needs ffmpeg on PATH

docs/assets/demo.gif and docs/assets/social-preview.png are for the repository; demo.mp4 is for a post."""
from __future__ import annotations

import math
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from jarvis.ui import theme as th
from jarvis.ui.overlay import Labels, Strip
from jarvis.ui.panel import Panel

OUT = Path(__file__).resolve().parents[1] / "docs" / "assets"
W, H, DPR, FPS = 960, 540, 2, 12
GROUND, INK = QColor("#7d8894"), QColor("#14181c")
app = QApplication(sys.argv[:1])


class Prefs(dict):
    def set(self, key, value):
        self[key] = value


def hidden(w: QWidget) -> QWidget:
    """Laid out and painted as if shown, but never on the screen."""
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    w.show()
    return w


class Stage(QWidget):
    """A spreadsheet to talk to."""
    ROWS = (("Item", "March", "April", "May"), ("Rent", "900", "900", "900"), ("Food", "310", "285", "330"),
            ("Trains", "64", "71", "58"), ("Books", "42", "0", "25"), ("Phone", "18", "18", "18"))

    def __init__(self):
        super().__init__()
        self.setFixedSize(760, 384)
        self.setStyleSheet("Stage{background:#fff} QLabel{color:#23282d;font:14px 'Segoe UI'} QPushButton{"
                           "background:#f1f3f5;color:#23282d;border:1px solid #d5dade;border-radius:5px;"
                           "padding:6px 15px;font:14px 'Segoe UI'}")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        box, self.buttons = QVBoxLayout(self), {}
        box.setContentsMargins(22, 16, 22, 18)
        box.setSpacing(13)
        title = QLabel("Budget")
        title.setStyleSheet("font:600 15px 'Segoe UI'")
        box.addWidget(title)
        for names in (("File", "Home", "Insert", "Data", "View"), ("Zoom", "Gridlines", "Freeze Panes", "New Window")):
            line = QHBoxLayout()
            line.setSpacing(12)
            for n in names:
                self.buttons[n] = QPushButton(n)
                line.addWidget(self.buttons[n])
            line.addStretch()
            box.addLayout(line)
        grid = QGridLayout()
        for r, row in enumerate(self.ROWS):
            for c, text in enumerate(row):
                cell = QLabel(text)
                bold = "" if r else "font-weight:600"
                cell.setStyleSheet(f"padding:3px 10px;border-bottom:1px solid #e3e6e9;{bold}")
                cell.setMinimumHeight(33)
                grid.addWidget(cell, r, c)
        box.addLayout(grid)
        box.addStretch()
        self.view(False)

    def view(self, on: bool) -> None:
        for n in ("Zoom", "Gridlines", "Freeze Panes", "New Window"):
            keep = self.buttons[n].sizePolicy()
            keep.setRetainSizeWhenHidden(True)
            self.buttons[n].setSizePolicy(keep)
            self.buttons[n].setVisible(on)
        self.buttons["View"].setStyleSheet("background:#dbe7f3" if on else "")

    def at(self, name: str, origin: QPoint) -> QRect:
        b = self.buttons[name]
        return QRect(b.mapTo(self, QPoint(0, 0)) + origin, b.size())


stage, strip, sheet = hidden(Stage()), Strip(level_fn=lambda: 0.35 + 0.3 * math.sin(time.time() * 37)), Labels()
strip.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
sheet.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
sheet.setFixedSize(W, H)
at = QPoint((W - stage.width()) // 2, 22)


def panel() -> Panel:
    p = Panel(lambda t: None, lambda: None, lambda: ("ready", "up"), on_talk=lambda: None, state_fn=lambda: p_state[0],
              prefs=Prefs(theme="dark", panel_size=[440, 440], panel_pos=[-3000, 100]), level_fn=lambda: 0.4)
    p.place = lambda: p.move(-3000, 100)
    p.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    p.show()
    return p


p_state = ["idle"]
frames = Path(tempfile.mkdtemp())
count = 0


def settle(secs: float) -> None:
    end = time.time() + secs
    while time.time() < end:
        app.processEvents()
        time.sleep(0.002)


def canvas(w: int = W, h: int = H) -> QPixmap:
    pic = QPixmap(w * DPR, h * DPR)
    pic.setDevicePixelRatio(DPR)
    pic.fill(GROUND)
    return pic


def put(q: QPainter, w: QWidget, x: int, y: int) -> None:
    q.save()
    q.translate(x, y)
    w.render(q, QPoint(0, 0))
    q.restore()


def words(q: QPainter, text: str) -> None:
    """What you say, as a subtitle."""
    q.setFont(th.ui_font(17))
    w = q.fontMetrics().horizontalAdvance(text) + 36
    box = QRectF((W - w) / 2, H - 46, w, 34)
    q.setPen(Qt.PenStyle.NoPen)
    q.setBrush(INK)
    q.drawRoundedRect(box, 6, 6)
    q.setPen(QColor("#ffffff"))
    q.drawText(box, Qt.AlignmentFlag.AlignCenter, text)


def shoot(secs: float, said: str = "", state: str = "", text: str = "", marks=(), rings=(),
          talk: Panel | None = None) -> None:
    global count
    if state:
        strip.say(state, text)
    sheet.marks = [(n, r.x(), r.y()) for n, r in marks]
    sheet.rings = [QRectF(r) for r in rings]
    for _ in range(round(secs * FPS)):
        settle(1 / FPS)
        pic = canvas()
        q = QPainter(pic)
        q.setRenderHint(QPainter.RenderHint.Antialiasing)
        if talk is None:
            put(q, stage, at.x(), at.y())
            put(q, sheet, 0, 0)
            if state:
                put(q, strip, (W - strip.width()) // 2, H - 58 - strip.height())
        else:
            put(q, talk, (W - talk.width()) // 2, 24)
        if said:
            words(q, said)
        q.end()
        pic.save(str(frames / f"{count:04}.png"))
        count += 1


def numbered(*names: str) -> list:
    return [(i, stage.at(n, at)) for i, n in enumerate(names, 1)]


def story() -> None:
    top, more = ("File", "Home", "Insert", "Data", "View"), ("Zoom", "Gridlines", "Freeze Panes", "New Window")
    shoot(0.6)
    shoot(1.1, "\u201cShow numbers\u201d", "listening", "Listening")
    shoot(1.3, "", "done", "Hold Right Ctrl and say a number", numbered(*top))
    shoot(0.9, "\u201cFive\u201d", "listening", "Listening", numbered(*top))
    stage.view(True)
    shoot(1.1, "", "done", "Selected the tab \u201cView\u201d")
    stage.view(False)
    shoot(1.4, "\u201cShow me how to freeze the top row\u201d", "listening", "Listening")
    shoot(1.5, "", "ask", "1 of 2  Click the View tab", rings=[stage.at("View", at)])
    stage.view(True)
    shoot(1.7, "", "ask", "2 of 2  Click Freeze Panes", rings=[stage.at(more[2], at)])
    p_state[0] = "listening"
    p = panel()
    settle(1.2)
    shoot(1.2, "\u201cHey Jarvis, what\u2019s this error? Open the docs.\u201d", talk=p)
    p.add("You", "what's this error? open the docs", True)
    p_state[0] = "thinking"
    shoot(0.7, talk=p)
    p.add("Assistant", "Two tests fail with `KeyError: 'user_id'`: the field was renamed. The last line of the log links to "
                       "the migration guide.")
    p_state[0] = "waiting"
    p.add_card({"card_id": "a" * 12, "text": "Open url\nurl: https://docs.example.com/migrate\n\nAsking because the "
                                             "conversation holds text from your screen, clipboard or accounts."})
    shoot(3.2, talk=p)
    p.hide()


def social() -> None:
    p_state[0] = "waiting"
    p = panel()
    p.add("You", "what's this error? open the docs", True)
    p.add("Assistant", "Two tests fail with `KeyError: 'user_id'`: the field was renamed.")
    p.add_card({"card_id": "a" * 12, "text": "Open url\nurl: https://docs.example.com/migrate\n\nAsking because the "
                                             "conversation holds text from your screen, clipboard or accounts."})
    settle(1.5)
    pic = QPixmap(1280, 640)
    pic.fill(QColor("#1b1a18"))
    q = QPainter(pic)
    q.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
    th.draw_mark(q, QRectF(84, 120, 72, 72), "listening", 0.4, 0.6, th.DARK, ground=True)
    for y, size, color, text in ((286, 78, "#f4efe6", "Jarvis"), (352, 31, "#d9d2c6", "A voice assistant for Windows"),
                                 (394, 31, "#d9d2c6", "that asks before anything risky."),
                                 (470, 23, "#a39c90", "Local speech. Any model, or Ollama."),
                                 (504, 23, "#a39c90", "Open source.")):
        q.setFont(th.ui_font(size))
        q.setPen(QColor(color))
        q.drawText(84, y, text)
    q.translate(690, 58)
    q.scale(1.18, 1.18)
    p.render(q, QPoint(0, 0))
    q.end()
    pic.save(str(OUT / "social-preview.png"))
    p.hide()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    social()
    story()
    clip = ["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(FPS), "-i", str(frames / "%04d.png")]
    subprocess.run([*clip, "-vf", "scale=720:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=96[p];"
                    "[b][p]paletteuse=dither=none", str(OUT / "demo.gif")], check=True)
    if len(sys.argv) > 1:
        subprocess.run([*clip, "-r", "24", "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                        str(Path(sys.argv[1]) / "demo.mp4")], check=True)
    print(f"{count} frames, {count / FPS:.1f} s, GIF {(OUT / 'demo.gif').stat().st_size / 1e6:.1f} MB")


main()
