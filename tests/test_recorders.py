import os
import sys
import threading

import pytest

from jarvis.voice import recorders
from jarvis.voice.recorders import QuietWhile

EXES = {1: "dictate.exe", 2: "zoom.exe", 3: "pythonw.exe"}


def test_only_the_apps_you_named_make_it_go_quiet():
    w = QuietWhile(["Dictate"], EXES.get)
    for pids, busy in (({2, 3}, False), ({1, 3}, True), (set(), False)):
        w.tick(lambda pids=pids: pids)
        assert w.busy is busy


def test_without_a_name_nothing_is_watched():
    w = QuietWhile([], EXES.get, recorders=lambda: 1 / 0)
    before = threading.active_count()
    w.start()
    assert threading.active_count() == before and not w.busy


def test_when_windows_cannot_say_it_keeps_listening_and_recovers(monkeypatch):
    monkeypatch.setattr(recorders, "POLL_S", 0.001)
    looks = []

    def look():
        looks.append(1)
        if len(looks) == 1:
            return lambda: {1}
        raise OSError("audio service restarting")
    w = QuietWhile(["dictate.exe"], EXES.get, look)
    waits, real = [], w.stopping.wait

    def wait(s):
        waits.append(s)
        if len(waits) == 3:                                # after one good look, the device goes away
            w.tick = lambda now: (_ for _ in ()).throw(OSError("device gone"))
        return len(waits) > 5 or real(0.001)
    w.stopping.wait = wait
    t = threading.Thread(target=w.run)
    t.start()
    t.join(5)
    assert not t.is_alive() and not w.busy and not w.works
    assert waits[1] == 0.001 and waits[-1] == 5.0          # backs off instead of hammering a broken service


@pytest.mark.skipif(sys.platform != "win32" or bool(os.environ.get("CI")), reason="needs a Windows audio service")
def test_a_real_look_at_windows_sees_this_process_record_nothing():
    box = {}

    def look():                                            # COM on its own thread, as in the app
        box["pids"] = recorders.recorders()()
    t = threading.Thread(target=look)
    t.start()
    t.join(10)
    assert isinstance(box["pids"], set) and os.getpid() not in box["pids"]
