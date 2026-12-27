"""Puts the parts together and runs them. Threads: Qt owns the UI; each turn, the ears, speech, the browser, MCP servers,
timers and the hotkeys have their own. They reach the UI only through conversation.Bus."""
from __future__ import annotations

import faulthandler
import logging
import os
import sys
import threading
import time
from logging.handlers import RotatingFileHandler

from . import autostart, brand, config

log = logging.getLogger("desk.app")
VOICE_TEXT = {"listening": "listening", "command": "listening for a command",
              "transcribing": "hearing you", "waiting": "thinking", "speaking": "speaking"}


def start_logging(home) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=[
        RotatingFileHandler(home / "app.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")])
    logging.getLogger("faster_whisper").setLevel(logging.WARNING)      # a line for every call
    logging.getLogger("httpx").setLevel(logging.WARNING)     # it logs whole URLs, search words included
    crash_log = open(home / "crash.log", "a", encoding="utf-8")   # noqa: SIM115  open for the life of the process
    crash_log.write(f"--- start {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    crash_log.flush()
    faulthandler.enable(file=crash_log, all_threads=True)    # a native crash leaves no Python log: keep its stack


def main() -> int:
    from PySide6.QtCore import QLockFile, QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox
    home = config.home_dir()
    home.mkdir(parents=True, exist_ok=True)
    start_logging(home)
    app = QApplication(sys.argv)
    app.setApplicationName(brand.APP)
    app.setQuitOnLastWindowClosed(False)
    lock = QLockFile(str(home / "app.lock"))
    if not lock.tryLock(100):
        log.info("already running; this copy exits")
        return 0
    try:                                                     # there may be no console: every failure gets a dialog
        running = App(app, config.load(home))
    except Exception as e:  # noqa: BLE001
        log.exception("start-up failed")
        QMessageBox.critical(None, brand.APP, f"{brand.APP} could not start.\n\n{e}\n\nLog: {home / 'app.log'}")
        return 1
    running.start()
    if not running.prefs.get("tray_promoted", False):        # once: hiding it again later sticks

        def promote():
            from .ui.tray import promote_tray_icon
            if promote_tray_icon(running.panel.name):
                running.prefs.set("tray_promoted", True)
        QTimer.singleShot(4000, promote)                     # Windows writes the icon's entry after it first shows
    return app.exec()


class App:
    def __init__(self, qt, cfg: config.Config):
        from .core.agent import Agent
        from .core.gate import Gate
        from .core.llm import Client
        from .core.mcp import McpHub
        from .skills import browser, registry, timers
        from .skills.browse import Browse
        from .skills.fastpath import Quiet, media_command
        from .skills.hands import Hands, exe_of, press, user32
        from .skills.reflexes import Reflexes
        from .skills.screen import Screen
        from .skills.web import Web
        from .ui import body, theme
        from .ui.conversation import Bus, Conversation
        from .ui.panel import Panel
        from .ui.tray import Tray
        from .voice.recorders import QuietWhile
        from .voice.session import Voice
        from .win import hotkeys, winutil
        self.qt, self.cfg, home = qt, cfg, cfg.home
        name, self.prefs, self.bus = cfg.assistant.name, config.Prefs(home / "prefs.json"), Bus()
        prefs = self.prefs
        if prefs.get("theme") is None:
            prefs.set("theme", cfg.assistant.theme)
        self.fullscreen = False

        # what it can do
        self.pointer = body.Pointer(body.Cursor())
        self.turns = None
        if cfg.control.enabled:                              # what it does by itself must stop at the stop key too
            from .control.turns import Turns
            t = self.turns = Turns()
            self.hands = Hands(home, start=t.guarded(os.startfile), keys=t.guarded(press),
                               front=t.guarded(winutil.bring_forward), sleep=lambda s: (time.sleep(s), t.check()))
        else:
            self.hands = Hands(home)
        self.hands.pointer, self.hands.dpr = self.pointer, qt.primaryScreen().devicePixelRatio()
        self.surfer = Browse(browser.BrowserThread(pointer=self.pointer), channel=cfg.tools.browser)
        self.web = Web(cfg)
        self.timers = timers.Timers(home / "timers.json",
                                    on_ring=lambda item, late: self.bus.alarm.emit(timers.ring_text(item, late)))
        self.reflex = Reflexes(self.timers, self.hands, home, user32=user32, name=cfg.voice.wake_name,
                               weather=self.web.home_line if cfg.assistant.home else None)

        # who decides
        self.client = Client(cfg)
        tools = registry.build(self.client, self.hands, self.reflex, Screen(self.hands), self.web, self.surfer)
        self.tool_names = {t.name for t in tools}
        self.gate = Gate(tools,
                         audit=home / "audit.jsonl", disabled=cfg.tools.disabled, always_ask=cfg.tools.always_ask,
                         never_ask=cfg.tools.never_ask, timeout=cfg.tools.approval_timeout,
                         show=self.bus.card.emit, closed=self.bus.closed.emit)
        self.agent = Agent(cfg, self.client, self.gate)
        self.mcp = McpHub(cfg.mcp) if cfg.mcp else None

        # what you see and hear
        wake_on = cfg.voice.enabled and cfg.voice.wake_word
        self.quiet = QuietWhile(cfg.voice.quiet_while if cfg.voice.enabled else (), exe_of)
        self.voice = Voice(cfg, home / "models", send=self.heard, yielding=lambda: self.quiet.busy,
                           on_phase=self.bus.voice.emit,
                           wake_enabled=lambda: prefs.get("wake_word", wake_on), strict=lambda: self.fullscreen)
        if not cfg.voice.enabled:
            self.voice.phase = "off"
        talk_key, open_key = ("+".join(p.capitalize() for p in k.split("+"))
                              for k in (cfg.assistant.talk_hotkey, cfg.assistant.open_hotkey))
        phrase = cfg.voice.wake_name.capitalize() if os.path.sep in cfg.voice.wake_model or "." in cfg.voice.wake_model \
            else cfg.voice.wake_model.replace("_", " ").title()
        say = [f"say “{phrase}”"] if wake_on else []
        hold = [f"press {talk_key} to talk"] if cfg.voice.enabled else []
        hint = ", ".join(say + hold + ["or type below" if say or hold else "type below"])
        self.panel = Panel(on_send=self.typed, on_stop=self.stop_turn,
                           status_text=lambda: ("starting", "up"), prefs=prefs,
                           on_talk=self.voice.talk_key if cfg.voice.enabled else None,
                           level_fn=self.voice.level, hint=hint[:1].upper() + hint[1:] + ".", name=name)
        self.control, self.stops = None, 0                   # stops: the count of Stops when you last said something
        if self.turns is not None:
            from .control.service import Service
            self.control = Service(cfg, self.turns, self.hands, self.voice, self.client, self.gate,
                                   theme_fn=lambda: self.panel.theme or theme.DARK)
            self.turns.on_stop += [self.voice.stop, self.surfer.halt, self.bus.stopped.emit]

        def fast(text: str) -> str | None:
            if self.control is not None:
                if self.stops != self.turns.stops:           # Stop, after you said it
                    return Quiet("Stopped")
                if media_command(text) is None and (done := self.control.asked(text, self.stops)) is not None:
                    return done
            return self.reflex.fast(text)
        self.convo = Conversation(self.panel, self.agent.ask, speak=self.voice if cfg.voice.enabled else None,
                                  fast=fast, bus=self.bus)
        self.bus.voice.connect(self.panel.voice_phase)
        self.bus.summon.connect(self.panel.summon)
        self.panel.status_text, self.panel.state_fn = self.status, self.state   # they need the conversation
        self.orb = body.Orb(prefs, on_click=lambda: self.panel.pop(focus=True), name=name, level_fn=self.voice.level,
                            theme_fn=lambda: self.panel.theme or theme.DARK, menu_items=(
            (f"Open {name}", lambda: self.panel.pop(focus=True)), (f"Talk ({talk_key})", self.voice.talk_key),
            ("Hide (the tray menu brings it back)", lambda: self.tray.toggles["Show the orb"].setChecked(False))))
        self.body = body.Body(self.orb, self.state, visible_fn=self._orb_wanted, dnd_fn=self._fullscreen_now)
        toggles = [("Show the orb", prefs.get("show_orb", True), lambda on: prefs.set("show_orb", bool(on))),
                   ("Start with Windows", autostart.enabled(), autostart.set_enabled)]
        if wake_on:
            toggles.insert(0, (f"Listen for “{phrase}”", prefs.get("wake_word", True),
                               lambda on: prefs.set("wake_word", bool(on))))
        if self.control is not None:
            toggles.insert(1 if wake_on else 0, ("Voice control", prefs.get("voice_control", True), self.set_control))
        self.tray = Tray(self.panel, self.quit, open_key, toggles, (
            ("New conversation", self.new_conversation), ("Open the settings folder", lambda: os.startfile(home))))
        self.combos = {hotkeys.parse(cfg.assistant.open_hotkey): lambda: self.bus.summon.emit("hotkey"),
                       hotkeys.parse(cfg.assistant.talk_hotkey): self.voice.talk_key}
        if self.control is not None:
            hotkeys.parse(cfg.control.stop_key)              # a mistake in it is said now, not when you need it
        self.keys = None

    def unknown_tools(self) -> list[str]:
        """Names in the lists of [tools] that match nothing: a typo there would protect nothing. The names of MCP tools are
        not known yet."""
        t = self.cfg.tools
        known = self.tool_names | {"window_labels"}
        return sorted({n for n in (*t.disabled, *t.always_ask, *t.never_ask) if n not in known and "__" not in n})

    def start(self) -> None:
        self.tray.show()
        if wrong := self.unknown_tools():
            self.panel.add("Notice", f"There is no tool called {', '.join(wrong)}. Check [tools] in the settings: "
                                     "this has no effect.")
        self.body.start()
        if self.control is not None and self.prefs.get("voice_control", True):
            self.start_control()
        self.watch_keys()
        self.quiet.start()
        self.timers.start()
        if self.mcp:
            self.mcp.start(self.gate.add)
        if self.cfg.voice.enabled:
            self.voice.load()
            from .win import governor, system
            gov = self.governor = governor.Governor(self.voice, lambda: system.gpu() if self.voice.uses_gpu else None,
                                                    fullscreen=lambda: self.fullscreen)
            self.voice.room_now = gov.room_now
            gov.start()
        self.panel.pop()

    def watch_keys(self) -> None:
        """Start the key watcher for what is on now; the one before it ends."""
        from .win.hotkeys import Hotkeys
        if self.keys is not None:
            self.keys.stop()
        keys, name = Hotkeys(self.combos), self.panel.name

        def gone() -> None:
            self.bus.notice.emit(f"The shortcuts stopped working. Quit and start {name} again to fix it.")
        self.keys = self.control.watcher(keys, gone) if self.control is not None else keys.watcher(gone)
        self.keys.start()

    def set_control(self, on: bool) -> None:
        """The switch in the tray menu."""
        self.prefs.set("voice_control", bool(on))
        if on:
            self.start_control()
        else:
            self.control.stop()
        self.watch_keys()

    def start_control(self) -> None:
        """On, or a reason and a switch that shows it is off. Your choice is kept for the next start."""
        if why := self.control.start():
            self.panel.add("Notice", why)
            item = self.tray.toggles["Voice control"]
            item.blockSignals(True)
            item.setChecked(False)
            item.blockSignals(False)

    # --- state ---------------------------------------------------------------------------------------------
    def status(self) -> tuple[str, str]:
        """(text, "up" or not) for the panel's top row; the part after the dot shows only when it matters."""
        phase = self.voice.phase
        if phase in VOICE_TEXT:
            return VOICE_TEXT[phase], "up"
        extra = {"loading": " · voice loading", "paused": " · voice paused: the GPU is busy",
                 "off": f" · {self.voice.why_off}" if self.voice.why_off else ""}.get(phase, "")
        if self.convo.trouble and not self.panel.stop_btn.isEnabled():
            return "the model is not answering", "down"
        return "ready" + extra, "up"

    def state(self) -> str:
        from .ui.body import body_state
        off = not self.cfg.voice.enabled                     # chosen, so it is not "resting"
        return body_state(ok=not self.convo.trouble, voice_phase="ready" if off else self.voice.phase,
                          busy=self.panel.stop_btn.isEnabled(), working=bool(self.surfer.session),
                          card_waiting=self.convo.pending_card() is not None,
                          wake_on=off or not self.cfg.voice.wake_word or self.prefs.get("wake_word", True))

    def _fullscreen_now(self) -> bool:
        from .ui.body import do_not_disturb
        self.fullscreen = do_not_disturb()
        return self.fullscreen

    def _orb_wanted(self) -> bool:
        """An open panel over the orb shows the same state: the orb steps aside."""
        covered = self.panel.isVisible() and self.panel.frameGeometry().intersects(self.orb.frameGeometry())
        return self.prefs.get("show_orb", True) and not covered

    # --- your words ----------------------------------------------------------------------------------------
    def heard(self, text: str) -> None:
        """On the voice thread, as soon as the words are known: a Stop from now on is about them."""
        self.stops = self.turns.stops if self.turns else 0
        self.bus.heard.emit(text)

    def typed(self, text: str) -> None:
        """"> switch to Notepad" is a command for this computer and never reaches the model."""
        if text.startswith(">"):
            self.panel.add("You", text)
            if self.control is None:
                self.panel.add("Notice", "Voice control is off in the settings.")
            elif self.control.on:
                self.control.control.typed(text[1:].strip())
            else:
                self.panel.add("Notice", "Voice control is off. The tray menu turns it on.")
            return
        self.stops = self.turns.stops if self.turns else 0
        self.convo.send(text)

    # --- actions --------------------------------------------------------------------------------------------
    def stop_turn(self) -> None:
        if self.turns is not None:
            self.turns.stop()                                # its listeners stop the voice and the browser
        else:
            self.voice.stop()
            self.surfer.halt()
        self.convo.stop()

    def new_conversation(self) -> None:
        self.stop_turn()
        threading.Thread(target=self.agent.reset, daemon=True, name="reset").start()     # it waits for the old turn
        self.panel.add("Notice", "New conversation: what came before is forgotten")
        self.panel.pop(focus=True)

    def quit(self) -> None:
        self.stop_turn()
        if self.control is not None:
            self.control.stop()
        self.quiet.stop()
        if self.keys is not None:
            self.keys.stop()
        self.voice.close()
        if self.mcp:
            self.mcp.stop()
        self.qt.quit()
