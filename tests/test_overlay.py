from jarvis.ui.overlay import to_logical

MIXED = [(0, 0, 1707, 1067, 1.5), (-1920, 0, 1920, 1080, 1.0), (2560, -200, 1280, 720, 2.0)]


def test_physical_points_land_on_the_right_screen_at_any_scale():
    assert to_logical(150, 300, MIXED) == (0, 100, 200)
    assert to_logical(-1600, 10, MIXED) == (1, 320, 10)              # left of the main screen
    assert to_logical(2562, -198, MIXED) == (2, 1, 1)                # above it, at 200%
    assert to_logical(2559, 1599, MIXED)[0] == 0
    assert to_logical(-3000, 0, MIXED) is None


def test_labels_and_strip_show_without_taking_focus_and_go_with_the_window():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from jarvis.ui import overlay
    fg, gone = [7], []
    s = overlay.Screen(lambda: fg[0], on_gone=lambda: gone.append(1), ours=lambda h: h == 99)
    left, top, w, h, r = overlay.qt_screens()[0]
    s.labels([(1, (left + 10, top + 10, left + 60, top + 30)), (2, (left - 90000, 0, left - 89000, 9))], 7)
    s.say("ask", "Press it?")
    for _ in range(5):
        app.processEvents()
    assert len(s.sheets) == 1 and [m[0] for m in s.sheets[0].marks] == [1]      # 2 is on no screen
    from jarvis.win.winutil import foreground  # Qt calls every tool window of an active app active
    assert s.strip.isVisible() and foreground() not in (int(s.strip.winId()), int(s.sheets[0].winId()))
    s._watch()
    fg[0] = 99                                             # Jarvis's own panel: you type the number there
    s._watch()
    assert s.sheets and not gone
    fg[0] = 8
    s._watch()
    assert not s.sheets and gone == [1]
    s.strip.hide()


def test_a_ring_stays_over_an_open_menu_of_the_same_app_and_numbers_do_not():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])  # noqa: F841
    from jarvis.ui import overlay
    fg = [7]
    s = overlay.Screen(lambda: fg[0], same_app=lambda a, b: {a, b} == {7, 8})
    for show, stays in ((lambda: s._on_point([(10, 10, 50, 30)], 7), True), (lambda: s._on_labels([(1, (10, 10, 50, 30))], 7), False)):
        fg[0] = 7
        show()
        fg[0] = 8
        s._watch()
        assert bool(s.sheets) == stays
    s._on_point([(10, 10, 50, 30)], 7)
    fg[0] = 9
    s._watch()
    assert not s.sheets


def test_the_strip_never_plays_a_windows_sound():
    """In a process of its own, where Windows' PlaySound is replaced: nothing can be heard, every request is counted."""
    import subprocess
    import sys
    code = r"""
import ctypes, struct
from ctypes import wintypes as W
k, m, calls = ctypes.WinDLL("kernel32"), ctypes.WinDLL("winmm"), []
k.GetProcAddress.restype, k.GetProcAddress.argtypes = ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_char_p]
k.VirtualProtect.argtypes = [ctypes.c_void_p, ctypes.c_size_t, W.DWORD, ctypes.POINTER(W.DWORD)]
fake = ctypes.WINFUNCTYPE(W.BOOL, ctypes.c_void_p, ctypes.c_void_p, W.DWORD)(lambda *a: calls.append(1) or 1)
at = k.GetProcAddress(m._handle, b"PlaySoundW")
assert k.VirtualProtect(at, 16, 0x40, ctypes.byref(W.DWORD()))
ctypes.memmove(at, b"\x48\xb8" + struct.pack("<Q", ctypes.cast(fake, ctypes.c_void_p).value) + b"\xff\xe0", 12)
m.PlaySoundW(None, None, 0)
from PySide6.QtWidgets import QApplication
from jarvis.ui.overlay import Strip
app, s = QApplication([]), None
s = Strip()
s.setWindowOpacity(0.0)
for state in ("listening", "busy", "ask", "no", "done"):
    s.say(state, "x")
    app.processEvents()
print("sounds", len(calls) - 1)
"""
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "sounds 0", out.stdout + out.stderr[-500:]
