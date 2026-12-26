"""Renders the pictures in the README with the app's own widgets, off screen. The conversation is scripted.

    python scripts/capture_readme.py"""
from __future__ import annotations

import math
import sys
import time
from pathlib import Path

from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

from desk_assistant.ui import theme as th
from desk_assistant.ui.panel import Panel

OUT = Path(__file__).resolve().parents[1] / "docs" / "assets"
GROUND, GAP = QColor("#7d8894"), 28
app = QApplication(sys.argv[:1])


class Prefs(dict):
    def set(self, key, value):
        self[key] = value


def panel(theme: str, state: str, fill) -> QPixmap:
    p = Panel(lambda t: None, lambda: None, lambda: ("ready", "up"), on_talk=lambda: None, state_fn=lambda: state,
              prefs=Prefs(theme=theme, panel_size=[400, 480], panel_pos=[-3000, 100]),
              level_fn=lambda: 0.35 + 0.3 * math.sin(time.time() * 37) + 0.25 * math.sin(time.time() * 91))
    p.place = lambda: p.move(-3000, 100)
    fill(p)
    p.show()
    end = time.time() + 0.9
    while time.time() < end:
        app.processEvents()
    return p.grab()


def approval(p: Panel) -> None:
    p.add("You", "what's this error? open the docs", True)
    p.add("Assistant", "Two tests fail with `KeyError: 'user_id'`: the field was renamed. The last line of the log "
                       "links to the migration guide.")
    p.add_card({"card_id": "a" * 12, "text": "Open url\nurl: https://docs.example.com/migrate\n\nAsking "
                                             "because the conversation holds text from your screen, clipboard or accounts."})


def answer(p: Panel) -> None:
    p.add("You", "what's the weather, and remind me to stretch in 20 minutes", True)
    p.add("Assistant", "**19 degrees** and mostly clear, no rain expected.\n\nI'll remind you to stretch in 20 minutes.")
    p.add("You", "play some lofi", True)
    p.add("Assistant", "Playing lofi hip hop radio.")


def listening(p: Panel) -> None:
    p.add("You", "how do I list big files?")
    p.add("Assistant", "```powershell\nGet-ChildItem -Recurse |\n  Sort-Object Length -Descending |\n  Select -First 20\n"
                       "```\n"
                       "The largest come first.")


def row(shots: list[QPixmap], path: Path) -> None:
    d = shots[0].devicePixelRatio()
    gap = int(GAP * d)
    sheet = QPixmap(sum(s.width() for s in shots) + gap * (len(shots) + 1), shots[0].height() + 2 * gap)
    sheet.fill(GROUND)
    q, x = QPainter(sheet), gap
    for s in shots:
        s.setDevicePixelRatio(1)
        q.drawPixmap(x, gap, s)
        x += s.width() + gap
    q.end()
    sheet.save(str(path))
    print(path.name, sheet.width(), sheet.height())


def orb(path: Path) -> None:
    states = ("idle", "listening", "thinking", "working", "waiting", "error")
    img = QPixmap(len(states) * 150, 190)
    img.fill(QColor("#1b1a18"))
    q = QPainter(img)
    q.setRenderHint(QPainter.RenderHint.Antialiasing)
    for i, s in enumerate(states):
        th.draw_mark(q, QRectF(i * 150 + 35, 30, 80, 80), s, 0.4, 0.6, th.DARK, ground=True)
        q.setPen(QColor("#b9b3a8"))
        font = q.font()
        font.setPixelSize(17)
        q.setFont(font)
        q.drawText(QRectF(i * 150, 130, 150, 30), 0x84, s)
    q.end()
    img.save(str(path))


OUT.mkdir(parents=True, exist_ok=True)
row([panel("dark", "waiting", approval), panel("light", "idle", answer), panel("dark", "listening", listening)],
    OUT / "panel.png")
orb(OUT / "orb.png")
