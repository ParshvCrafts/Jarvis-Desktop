import io
import subprocess
import sys
import threading

import pytest

from jarvis.win import keywatch
from jarvis.win.keywatch import Watcher


class Child:
    def __init__(self, out): self.stdout, self.stdin = io.BytesIO(out), io.BytesIO()
    def wait(self): return 0


def test_events_arrive_in_order_and_a_dead_watcher_is_replaced():
    got, waits = [], []
    children = [Child(b"ready\ndh 165 0\nuh 165 0\n"), Child(b"di 67 0\n")]
    w = Watcher([67, 165], lambda vk, down, injected, age: got.append((vk, down, injected)), lambda: got.append("lost"), lambda: got.append("gone"),
                spawn=lambda *a: children.pop(0), sleep=waits.append, ticks=lambda: 0)
    w.TRIES = 2
    w._run()
    assert got == [(165, True, False), (165, False, False), "lost", (67, True, True), "lost", "gone"] and waits == [1]


def test_a_failing_callback_does_not_end_the_keys():
    got = []

    def key(vk, down, injected, age):
        got.append(vk)
        raise ValueError
    w = Watcher([1, 2], key, spawn=lambda *a: Child(b"dh 1 0\ndh 2 0\n"), sleep=lambda s: None, ticks=lambda: 0)
    w.TRIES = 1
    w._run()
    assert got == [1, 2]


def test_a_start_that_fails_is_tried_again_and_a_healthy_run_forgives():
    now, starts = [0.0], []

    class Long(Child):
        def wait(self): now[0] += 700; return 0

    def spawn(*_):
        starts.append(1)
        if len(starts) == 1:
            raise OSError
        return Long(b"") if len(starts) < 9 else Child(b"")
    Watcher([1], lambda *a: None, spawn=spawn, sleep=lambda s: None, clock=lambda: now[0])._run()
    assert len(starts) > 9


def test_a_key_says_how_old_it_is_across_the_clock_going_round():
    got, now = [], [5000]
    w = Watcher([65], lambda vk, down, injected, age: got.append(age), ticks=lambda: now[0])
    w._event(b"dh 65 2000\n"), w._event(b"dh 65 5010\n")
    now[0] = 500
    w._event(b"dh 65 4294966796\n")
    assert got == [3.0, 0.0, 1.0]


def test_the_small_process_loads_nothing_heavy():
    out = subprocess.run([sys.executable, "-c", "import sys, jarvis.win.keywatch\n"
                          "print([m for m in ('numpy','PySide6','comtypes','httpx','onnxruntime') if m in sys.modules])"],
                         capture_output=True, text=True)
    assert out.stdout.strip() == "[]"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
@pytest.mark.parametrize("how", ["stop", "the app dies"])
def test_the_real_process_starts_and_ends_with_the_app(how):
    """The real keyboard hook. Asks for a key that no keyboard has, so nothing you type reaches it."""
    lost = threading.Event()
    w = Watcher([0xE8], lambda *a: None, lost.set)
    if how == "stop":
        w.start()
        assert w.ready.wait(20)
        w.stop()
        assert w.child.wait(10) == 0 and not lost.is_set()
    else:
        app = subprocess.Popen([sys.executable, "-c", "import time\nfrom jarvis.win.keywatch import Watcher\n"
                                "w = Watcher([0xE8], print)\nw.start()\nw.ready.wait(20)\nprint(w.child.pid, flush=True)\ntime.sleep(60)"],
                               stdout=subprocess.PIPE, text=True)
        pid = int(app.stdout.readline())
        import psutil
        family = [psutil.Process(pid), *psutil.Process(pid).children(recursive=True)]
        app.kill()
        assert psutil.wait_procs(family, timeout=10)[1] == []


def test_a_bad_start_is_told_to_the_user():
    gone = []
    w = Watcher([1], lambda *a: None, on_gone=lambda: gone.append(1), spawn=lambda *a: Child(b""), sleep=lambda s: None)
    w._run()
    assert gone == [1] and not w.ready.is_set() and keywatch.READY == b"ready"
