"""jarvis doctor: checks every part for real and says what to fix. Prints no keys and changes nothing."""
from __future__ import annotations

import threading
import time
from dataclasses import replace

from . import brand, config
from .core.llm import Client, LLMError


def main() -> int:
    bad = 0

    def line(ok: bool | None, what: str, detail: str = "") -> None:
        nonlocal bad
        bad += ok is False
        print(f"  {'ok  ' if ok else 'FAIL' if ok is False else '--  '} {what}{': ' + detail if detail else ''}")
    try:
        cfg = config.load()
    except config.ConfigError as e:
        line(False, "settings", str(e))
        return 1
    line(True, "settings", str(cfg.home / "config.toml"))
    for p in cfg.providers:
        t = time.monotonic()
        try:
            Client(replace(cfg, providers=(p,))).chat([{"role": "user", "content": "Say ok."}], max_tokens=200)
            line(True, f"provider {p.name}", f"{p.model} answered in {time.monotonic() - t:.1f} s")
        except LLMError as e:
            line(False, f"provider {p.name}", str(e))
    from .skills.browse import Browse
    from .skills.web import LookupFailed, Web
    try:
        hits = Web(cfg).search("open source voice assistant", 2)
        line(True, "web search", f"{cfg.tools.search}, {len(hits)} results")
    except LookupFailed as e:
        line(False, "web search", str(e))
    from .skills.browser import BrowserThread
    out = Browse(BrowserThread(), channel=cfg.tools.browser).probe()
    line(out["ok"], "browser", out.get("message") or out.get("error", ""))
    keys(cfg, line)
    if cfg.voice.enabled:
        voice(cfg, line)
    else:
        line(None, "voice", "turned off in the settings")
    if cfg.mcp:
        mcp(cfg, line)
    print("\nEverything works." if not bad else f"\n{bad} thing(s) to fix.")
    return 1 if bad else 0


def keys(cfg: config.Config, line) -> None:
    from .win.hotkeys import Hotkeys, StopKey
    watcher = Hotkeys({}).watcher()
    watcher.start()
    ok = watcher.ready.wait(15)
    watcher.stop()
    line(ok, "keyboard shortcuts", "" if ok else "Windows did not allow watching the keyboard; the tray icon still works")
    if not cfg.control.enabled:
        line(None, "voice control", "turned off in the settings")
        return
    try:
        stop = StopKey(cfg.control.stop_key, lambda: None)
    except ValueError as e:
        line(False, "voice control", str(e))
        return
    free = stop.start()
    stop.close()
    key = cfg.control.stop_key
    line(True if free else None, "voice control", f"hold {cfg.control.key}; {key} stops everything" if free else
         f"{key} is in use: by {brand.APP} itself if it is running, else choose another stop_key")


def voice(cfg: config.Config, line) -> None:
    try:
        import sounddevice as sd

        from .voice import models, stt, tts
        models.use_cuda_wheels()
    except ImportError as e:
        line(False, "voice", f"{e.name} is missing: install with the voice extra (docs/install.md)")
        return
    for kind in ("input", "output"):
        try:
            line(True, "microphone" if kind == "input" else "speaker", sd.query_devices(kind=kind)["name"])
        except Exception as e:  # noqa: BLE001
            line(False, "microphone" if kind == "input" else "speaker", str(e)[:120])
    said = "The quick brown fox jumps over the lazy dog."
    try:
        engine = tts.make(cfg, cfg.home / "models")
        audio, rate = engine.create(said)
        line(True, "speech", engine.where)
    except Exception as e:  # noqa: BLE001
        line(False, "speech", str(e)[:200])
        return
    try:                                                     # recognition is checked on the speech just made
        import numpy as np
        ears = stt.make(cfg, cfg.home / "models")
        at_16k = np.interp(np.arange(0, len(audio), rate / 16000), np.arange(len(audio)), audio).astype(np.float32)
        t = time.monotonic()
        heard = ears.transcribe(at_16k)
        line("fox" in heard.lower() or cfg.voice.language != "en", "speech recognition",
             f"{ears.where}, {time.monotonic() - t:.1f} s, heard {heard!r}")
    except Exception as e:  # noqa: BLE001
        line(False, "speech recognition", str(e)[:200])


def mcp(cfg: config.Config, line) -> None:
    from .core.mcp import CONNECT_S, McpHub
    hub, done = McpHub(cfg.mcp), threading.Event()
    hub.start(lambda tool: None)
    end = time.monotonic() + CONNECT_S + 2
    while len(hub.status) < len(cfg.mcp) and time.monotonic() < end:
        done.wait(0.1)
    for s in cfg.mcp:
        status = hub.status.get(s.name, "no answer")
        line(status.endswith("tools"), f"mcp {s.name}", status)
    hub.stop()
