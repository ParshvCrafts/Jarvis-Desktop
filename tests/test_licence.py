from pathlib import Path


def test_the_licence_file_holds_the_mit_text():
    text = (Path(__file__).parents[1] / "LICENSE").read_text(encoding="utf-8")
    assert text.startswith("MIT License")
    assert "Permission is hereby granted" in text and 'THE SOFTWARE IS PROVIDED "AS IS"' in text
