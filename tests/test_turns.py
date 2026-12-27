import threading

import pytest

from jarvis.control.turns import Stopped, Turns


def test_stop_kills_work_that_was_already_queued_and_never_waits_for_it():
    g, done, entered, release = Turns(), [], threading.Event(), threading.Event()

    def work():
        with g.running(g.begin()):
            g.issue(lambda: (entered.set(), release.wait(5), done.append(1)))   # inside Windows when Stop comes
            try:
                g.issue(done.append, 2)
            except Stopped:
                done.append("stopped")
    t = threading.Thread(target=work)
    t.start()
    assert entered.wait(5)
    g.stop()                                                       # returns while the first effect still blocks
    assert t.is_alive() and done == []
    release.set()
    t.join(5)
    assert done == [1, "stopped"]


def test_a_new_command_replaces_the_old_one():
    g = Turns()
    old = g.begin()
    new = g.begin()
    assert not old.live and new.live
    with g.running(old), pytest.raises(Stopped):
        g.issue(lambda: None)
    g.stop()
    assert not new.live


def test_a_stop_pressed_while_the_words_were_still_being_worked_out_counts():
    g = Turns()
    before = g.stops
    g.stop()
    assert not g.begin(stops=before).live and g.begin(stops=g.stops).live


def test_taking_over_ends_the_command_with_the_reason():
    g = Turns()
    turn = g.begin()
    g.take_over()
    assert not turn.live
    with g.running(turn), pytest.raises(Stopped, match="took over"):
        g.check()
    g.take_over()                                                  # nothing running: harmless
    assert g.begin().live


def test_turns_belong_to_threads():
    g, hits = Turns(), []
    turn = g.begin()
    with g.running(turn):
        turn.why = "gone"
        with pytest.raises(Stopped):
            g.check()
        t = threading.Thread(target=lambda: g.issue(hits.append, "other thread"))   # no turn there: not checked
        t.start()
        t.join()
    g.guarded(hits.append)("outside")
    assert hits == ["other thread", "outside"]


def test_one_failing_stop_listener_does_not_keep_the_others_running():
    g, hits = Turns(), []
    g.on_stop += [lambda: 1 / 0, lambda: hits.append(1)]
    g.stop()
    assert hits == [1]
