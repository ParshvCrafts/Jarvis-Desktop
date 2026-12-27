"""Setup writes a file the app can read back, and never loses a line of an existing .env."""
import io
import sys

import numpy as np

from jarvis import autostart, config, setup
from jarvis.voice.audio import from_wav, to_wav


def test_save_key_replaces_only_its_own_line(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# mine\nA_KEY=1\nexport B_KEY = old\nB_KEY_2=keep\n", encoding="utf-8")
    setup.save_key(env, "B_KEY", "new")
    assert env.read_text(encoding="utf-8").splitlines() == ["# mine", "A_KEY=1", "B_KEY_2=keep", "B_KEY=new"]
    assert config.read_env(env)["B_KEY"] == "new"


def test_the_written_settings_load_back(tmp_path):
    p = config.Provider("groq", "https://api.groq.com/openai/v1", 'odd "name"', "GROQ_API_KEY")
    local = config.Provider("ollama", "http://localhost:11434/v1", "qwen3:8b", timeout=120)
    text = setup.to_toml([p, local], config.Assistant(home="São Paulo", units="imperial"),
                         config.VoiceCfg(enabled=False, tts="windows"), config.ControlCfg(key="Pause"))
    (tmp_path / "config.toml").write_text(text, encoding="utf-8")
    (tmp_path / ".env").write_text("GROQ_API_KEY=x\n", encoding="utf-8")
    cfg = config.load(tmp_path)
    assert cfg.providers == (p, local) and cfg.assistant.home == "São Paulo" and cfg.assistant.units == "imperial"
    assert cfg.voice.enabled is False and cfg.voice.tts == "windows"
    assert cfg.control == config.ControlCfg(key="Pause")
    assert "GROQ_API_KEY" in text and "=x" not in text                     # the name, never the key


def test_the_whole_wizard_against_a_working_provider(tmp_path, monkeypatch, model):
    from conftest import tool_call
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(setup, "models_at", lambda url, key: ["m1"])
    model.script = [[tool_call("get_time", "{}")]]
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(
        ["5", model.url, "mine", "n", "", "n", "Oslo", "n", "n", "n"]) + "\n"))
    assert setup.main() == 0
    cfg = config.load(tmp_path)
    assert (cfg.providers[0].name, cfg.providers[0].model) == ("mine", "m1") and cfg.assistant.home == "Oslo"
    assert cfg.voice.enabled is False and cfg.control.enabled is False


def test_autostart_runs_the_supervisor_without_a_console():
    assert autostart.command().endswith('" -m jarvis supervise') and autostart.command().startswith('"')


def test_wav_round_trip():
    tone = (np.sin(np.arange(1600) / 5) * 0.5).astype(np.float32)
    back, rate = from_wav(to_wav(tone))
    assert rate == 16000 and len(back) == 1600 and np.abs(back - tone).max() < 1e-3


def test_the_command_key_is_kept_only_when_it_was_seen_or_you_insist(monkeypatch):
    for seen, answers, want in ((True, ["y", "3"], "Copilot"), (False, ["y", "4", "y"], "Insert"),
                                (False, ["y", "4", "n", "1", "y"], "RightCtrl")):
        monkeypatch.setattr(setup, "seen", lambda key, seen=seen: seen)
        monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(answers) + "\n"))
        assert setup.pick_control() == config.ControlCfg(key=want)
    monkeypatch.setattr(sys, "stdin", io.StringIO("n\n"))
    assert setup.pick_control().enabled is False


def test_every_key_setup_offers_is_a_setting_and_a_key():
    from jarvis.win.hotkeys import HOLD_KEYS
    assert {k for _, k in setup.KEYS} == set(config.CHOICES["control", "key"]) == set(HOLD_KEYS)
