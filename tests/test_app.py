"""The whole app, wired as it is in real life, except the microphone, the hotkeys and a real model."""
import time

import pytest

pytest.importorskip("PySide6")
from conftest import tool_call
from PySide6.QtWidgets import QApplication

from desk_assistant import app as desk
from desk_assistant.config import Assistant, Config, Provider, VoiceCfg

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
