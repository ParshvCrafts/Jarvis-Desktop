"""The documented example must load, and the settings page must list every setting there is."""
import re
from dataclasses import fields
from pathlib import Path

import pytest

from jarvis import config

ROOT = Path(__file__).resolve().parents[1]


def test_the_example_loads_with_its_commented_part_too(tmp_path):
    text = (ROOT / "config.example.toml").read_text(encoding="utf-8")
    full = text.replace("# [mcp", "[mcp").replace("# command", "command").replace("# args", "args") \
               .replace("# auto_approve", "auto_approve")
    for version, servers in ((text, 0), (full, 1)):
        (tmp_path / "config.toml").write_text(version, encoding="utf-8")
        assert len(config.load(tmp_path).mcp) == servers


@pytest.mark.parametrize("cls", [config.Provider, config.Assistant, config.VoiceCfg, config.ControlCfg, config.ToolsCfg, config.McpServer])
def test_every_setting_is_documented(cls):
    page = (ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")
    missing = [f.name for f in fields(cls) if f"`{f.name}`" not in page and not (cls is config.McpServer and f.name == "name")]
    assert missing == []


def test_every_phrase_on_the_voice_control_page_is_a_command():
    from jarvis.control.intents import Miss, parse_all
    page = (ROOT / "docs" / "voice-control.md").read_text(encoding="utf-8")
    said = [p for row in re.findall(r"^\| (\".*?) \|", page, re.M) for p in re.findall(r'"([^"]+)"', row)]
    assert len(said) > 20 and [p for p in said if isinstance(parse_all(p), Miss)] == []
