"""The whole app, wired as it is in real life, except the microphone, the hotkeys and a real model."""
import os
import time

import pytest

pytest.importorskip("PySide6")
from conftest import tool_call
from PySide6.QtWidgets import QApplication

from jarvis import app as desk
from jarvis.config import Assistant, Config, ControlCfg, Provider, ToolsCfg, VoiceCfg

qt = QApplication.instance() or QApplication([])


def test_a_typed_request_goes_through_the_model_the_gate_and_a_tool(model, tmp_path):
    model.script = [[tool_call("timer", '{"action": "set", "kind": "timer", "seconds": 240, "label": "tea"}')],
                    [{"content": "Tea in **4 minutes**."}]]
    cfg = Config(tmp_path, (Provider("fake", model.url, "m"),), assistant=Assistant(name="Friday"),
                 voice=VoiceCfg(enabled=False))
    app = desk.App(qt, cfg)
    try:
        assert app.status() == ("ready", "up") and app.state() == "idle"
        app.convo.send("tea please, four minutes")
        end = time.time() + 5
        while app.panel.stop_btn.isEnabled() and time.time() < end:
            qt.processEvents()
            time.sleep(0.005)
        assert "Tea in 4 minutes." in app.panel.transcript()
        assert [(i["label"], i["seconds"]) for i in app.timers.pending()] == [("tea", 240)]
        assert '"tool": "timer"' in (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
        assert "Friday" in model.seen[0]["body"]["messages"][0]["content"]
        app.new_conversation()
    finally:
        app.panel.hide()
        app.orb.hide()
        app.voice.close()


# not the real stop key, because this may run next to the real app; one per test process, because they run side by side
COMBO = f"ctrl+alt+shift+f{13 + int(os.environ.get('PYTEST_XDIST_WORKER', 'gw0')[2:]) % 8}"


def wait(until, secs=5):
    end = time.time() + secs
    while not until() and time.time() < end:
        qt.processEvents()
        time.sleep(0.005)
    return until()


@pytest.fixture
def make(tmp_path, monkeypatch):
    """The app without a keyboard hook and without the window list of this computer."""
    from jarvis.control.windows import Windows
    from jarvis.win import hotkeys
    monkeypatch.setattr(Windows, "list", lambda self: [])
    monkeypatch.setattr(Windows, "target", lambda self: None)
    watched, apps = [], []

    class Watch:
        def __init__(self, wanted, on_key, *a, **k):
            self.wanted, self.on_key = set(wanted), on_key
            watched.append(self)

        def start(self): pass
        def stop(self): self.wanted = set()

    real = hotkeys.Hotkeys.watcher
    monkeypatch.setattr(hotkeys.Hotkeys, "watcher", lambda self, *a, **k: real(self, *a, **{**k, "make": Watch}))

    def build(url="http://127.0.0.1:9/v1", **kw):
        control = ControlCfg(**{"key": "F15", "stop_key": COMBO, **kw.pop("control", {})})
        cfg = Config(tmp_path, (Provider("fake", url, "m"),), voice=VoiceCfg(enabled=False), control=control, **kw)
        app = desk.App(qt, cfg)
        apps.append(app)
        return app
    build.watched = watched
    yield build
    for app in apps:
        if app.control is not None:
            app.control.stop()
        app.panel.hide()
        app.orb.hide()
        app.voice.close()


def test_switched_off_in_the_settings_nothing_of_voice_control_exists(make):
    app = make(control={"enabled": False})
    assert app.control is None and app.turns is None
    app.watch_keys()
    assert 0x7E not in make.watched[-1].wanted
    app.stop_turn()


def test_the_tray_switch_frees_the_stop_key_and_a_taken_one_keeps_it_off(make):
    from jarvis.win.hotkeys import StopKey
    app = make()
    app.set_control(True)
    assert app.control.on and not StopKey(COMBO, lambda: None).start()
    app.set_control(False)
    other = StopKey(COMBO, lambda: None)
    assert not app.control.on and other.start()
    try:
        app.set_control(True)
        assert not app.control.on and "another program uses" in app.panel.transcript()
        assert not app.tray.toggles["Voice control"].isChecked() and app.prefs.get("voice_control") is True
    finally:
        other.close()


def test_typing_ends_a_command_even_without_a_microphone(make):
    from jarvis.win.keywatch import OTHER
    app = make()
    app.set_control(True)
    turn = app.turns.begin()
    assert 0x1B in make.watched[-1].wanted
    make.watched[-1].on_key(OTHER, True, False, 0.0)
    assert not turn.live


def test_a_typed_command_never_reaches_the_model_on_or_off(make, model):
    off = make(model.url, control={"enabled": False})
    off.typed("> scroll down")
    assert "off in the settings" in off.panel.transcript()
    app = make(model.url)
    app.typed("> scroll down")
    assert "Voice control is off" in app.panel.transcript()
    app.set_control(True)
    app.typed("> tell Ann the house is sold")
    assert wait(lambda: app.control.screen.strip.state == "no")
    assert not model.seen


def test_the_stop_key_ends_a_turn_of_the_model_too(make, model):
    model.script = [[{"content": "one "}]]
    app = make(model.url)
    app.set_control(True)
    app.convo.send("count")
    turn = app.convo.turn
    app.turns.stop()
    assert wait(lambda: app.convo.turn != turn or not app.panel.stop_btn.isEnabled())


@pytest.mark.parametrize("decision, sent", [("approve", True), ("deny", False)])
def test_labels_go_out_only_after_a_card_that_names_them_and_the_address(make, decision, sent):
    import threading
    app = make("https://models.example.com/v1")
    cards = []
    app.gate.show = lambda card: (cards.append(card.text), card.settle(decision))
    assert app.control._may_send("Notepad", ["File", "Word wrap"], threading.Event()) is sent
    assert all(x in cards[0] for x in ("Notepad", "File", "Word wrap", "models.example.com"))
    assert "models.example.com" in cards[0].splitlines()[-1]     # a long card shows its end: the address is there too


def test_never_ask_and_disabled_work_for_labels_too(make):
    import threading
    for tools, sent in ((ToolsCfg(never_ask=("window_labels",)), True), (ToolsCfg(disabled=("window_labels",)), False)):
        app = make(tools=tools)
        app.gate.show = lambda card: pytest.fail("asked")
        assert app.control._may_send("Notepad", ["File"], threading.Event()) is sent


def test_a_misspelt_tool_name_is_told(make):
    app = make(tools=ToolsCfg(always_ask=("open_ap", "files__read"), disabled=("browse", "window_labels")))
    assert app.unknown_tools() == ["open_ap"]
