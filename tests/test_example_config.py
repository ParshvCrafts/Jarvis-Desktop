"""The documented example must load, and the settings page must list every setting there is."""
from dataclasses import fields
from pathlib import Path

import pytest

from desk_assistant import config

ROOT = Path(__file__).resolve().parents[1]


def test_the_example_loads_with_its_commented_part_too(tmp_path):
    text = (ROOT / "config.example.toml").read_text(encoding="utf-8")
    full = text.replace("# [mcp", "[mcp").replace("# command", "command").replace("# args", "args") \
               .replace("# auto_approve", "auto_approve")
    for version, servers in ((text, 0), (full, 1)):
        (tmp_path / "config.toml").write_text(version, encoding="utf-8")
        assert len(config.load(tmp_path).mcp) == servers


@pytest.mark.parametrize("cls", [config.Provider, config.Assistant, config.VoiceCfg, config.ToolsCfg, config.McpServer])
def test_every_setting_is_documented(cls):
    page = (ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")
    missing = [f.name for f in fields(cls) if f"`{f.name}`" not in page and not (cls is config.McpServer and f.name == "name")]
    assert missing == []
