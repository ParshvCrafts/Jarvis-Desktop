import tomllib

import pytest

from desk_assistant.config import ConfigError, load, parse, read_env

ONE = '[[providers]]\nname="a"\nbase_url="http://x/v1"\nmodel="m"\n'


def cfg(text, tmp_path):
    return parse(tomllib.loads(text), tmp_path)


def test_defaults_work_with_only_a_provider(tmp_path):
    c = cfg(ONE, tmp_path)
    assert c.assistant.name == "Jarvis" and c.voice.wake_model == "hey_jarvis" and c.providers[0].tools


@pytest.mark.parametrize("text,said", [
    ("", "desk-assistant setup"),
    (ONE + "[voice]\nwake_wrod=true\n", "wake_wrod"),
    (ONE + "[voice]\nspeed='fast'\n", "speed"),
    (ONE + "[voice]\ntts='siri'\n", "one of auto"),
    (ONE + "[tools]\ndisabled=[1]\n", "list of strings"),
    (ONE + "[vioce]\n", "vioce"),
    ('[[providers]]\nname="a"\nbase_url="x"\nmodel="m"\n', "http"),
    ('[[providers]]\nname="a"\nbase_url="http://x"\n', "model"),
    (ONE + 'api_key_env="gsk_abcdef"\n', "holds a key"),
    (ONE + "[mcp.files]\n", "either command or url"),
])
def test_mistakes_are_named(text, said, tmp_path):
    with pytest.raises(ConfigError, match=said):
        cfg(text, tmp_path)


def test_load_reads_env_file_and_survives_a_notepad_bom(tmp_path, monkeypatch):
    (tmp_path / "config.toml").write_text(ONE + 'api_key_env="K_ONE"\n', encoding="utf-8-sig")
    (tmp_path / ".env").write_text('# c\nexport K_ONE="abc"\nK_TWO = d e \n', encoding="utf-8-sig")
    monkeypatch.delenv("K_ONE", raising=False)
    c = load(tmp_path)
    assert c.secret("K_ONE") == "abc" and c.secret("K_TWO") == "d e" and c.secret("") == ""
    assert "abc" not in repr(c)


def test_no_env_file_is_fine(tmp_path):
    assert read_env(tmp_path / ".env") == {}
