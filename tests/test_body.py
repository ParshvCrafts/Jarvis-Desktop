import os
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from desk_assistant.ui import body

app = QApplication.instance() or QApplication([])
KEEP = []          # Qt widgets must not be garbage-collected mid-suite with live timers


@pytest.fixture(autouse=True)
def park_widgets():
    yield
    for w in KEEP:
        for t in (getattr(w, "timer", None), getattr(w, "hide_timer", None)):
            if t is not None:
                t.stop()
        if hasattr(w, "hide"):
            w.hide()


def state(**kw):
    base = dict(ok=True, voice_phase="ready", busy=False, working=False, card_waiting=False, wake_on=True)
    return body.body_state(**{**base, **kw})


def test_orb_state_priorities():
    assert state() == "idle"
    assert state(ok=False, voice_phase="speaking") == "error"          # a broken set-up beats everything
    assert state(voice_phase="transcribing", busy=True) == "listening"      # live voice beats a typed turn
    assert state(voice_phase="waiting") == "thinking" and state(voice_phase="speaking") == "speaking"
    assert state(working=True, busy=True) == "working"
    assert state(busy=True, card_waiting=True) == "thinking"
    assert state(card_waiting=True, wake_on=False) == "waiting"            # a waiting card shows even asleep
    assert state(wake_on=False) == "sleep" and state(voice_phase="off") == "sleep"


def test_every_state_is_drawn_differently_and_rest_is_cheap():
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage, QPainter

    from desk_assistant.ui import theme as th
    seen = {}
    for s in th.STATES:
        assert s in body.FPS
        img = QImage(64, 64, QImage.Format.Format_ARGB32)
        img.fill(0)
        p = QPainter(img)
        th.draw_mark(p, QRectF(0, 0, 64, 64), s, 0.1, 0.8, th.DARK, ground=True)
        p.end()
        seen[s] = bytes(img.constBits())
    assert len(set(seen.values())) == len(th.STATES) - 1                    # listening = speaking at one level
    assert body.FPS["idle"] == body.FPS["sleep"] == 1 and max(body.FPS.values()) <= 24


def test_do_not_disturb_only_for_fullscreen_states():
    assert [body.do_not_disturb(s) for s in (1, 2, 3, 4, 5, 6, 7)] == [False, True, True, True, False, False, False]


def test_glide_is_quick_and_bounded():
    assert body.glide_ms(0, 0) == 160 and body.glide_ms(5000, 5000) == 650
    assert 160 < body.glide_ms(300, 400) < 650
    assert body.ease_out_cubic(0) == 0 and body.ease_out_cubic(1) == 1 and body.ease_out_cubic(2) == 1
    assert body.ease_out_cubic(0.5) > 0.5                                   # fast start, gentle landing


def keep(w):
    KEEP.append(w)
    return w


class Prefs(dict):
    def set(self, k, v):
        self[k] = v


@pytest.mark.parametrize("s", list(body.FPS))
def test_orb_paints_every_state(s):
    orb = keep(body.Orb(Prefs(), on_click=lambda: None))
    orb.set_state(s)
    assert orb.state == s and not orb.grab().isNull()
    assert orb.timer.interval() == int(1000 / body.FPS[s])


def test_body_hides_in_do_not_disturb_and_when_switched_off():
    orb = keep(body.Orb(Prefs(), on_click=lambda: None))
    flags = {"dnd": False, "show": True}
    b = body.Body(orb, lambda: "speaking", visible_fn=lambda: flags["show"], dnd_fn=lambda: flags["dnd"])
    keep(b)
    b.tick()
    assert orb.isVisible() and orb.state == "speaking"
    flags["dnd"] = True
    b.tick()
    assert not orb.isVisible() and not orb.timer.isActive()
    flags.update(dnd=False, show=False)
    b.tick()
    assert not orb.isVisible()


def test_cursor_glides_to_the_target_and_signals_arrival():
    c = keep(body.Cursor())
    ev = threading.Event()
    c.glide(400, 300, "Play button", ev)
    c.t_start -= 1.0                                                        # pretend the glide time passed
    c._tick()
    assert ev.is_set() and (c.x() + c.TIP[0], c.y() + c.TIP[1]) == (400, 300)
    assert not c.grab().isNull()
    assert c.testAttribute(body.Qt.WA_ShowWithoutActivating)
    assert c.windowFlags() & body.Qt.WindowTransparentForInput


def test_a_newer_glide_never_strands_the_worker_waiting_on_the_old_one():
    c = keep(body.Cursor())
    first, second = threading.Event(), threading.Event()
    c.glide(100, 100, "a", first)
    c.glide(500, 400, "b", second)
    assert first.is_set() and not second.is_set()


def test_a_bad_saved_orb_position_falls_back_to_the_corner():
    for pos in (["x", 3], [99999, 99999], None, [1.5]):
        orb = keep(body.Orb(Prefs(orb_pos=pos), on_click=lambda: None))
        assert orb.geometry().intersects(QApplication.primaryScreen().availableGeometry())
