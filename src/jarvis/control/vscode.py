"""The VS Code window in front, through a small extension (vscode_extension/, installed only by `jarvis vscode`), because VS
Code does not show its text to other programs. One JSON line over a named pipe that only this Windows user can write to. The
extension knows a fixed list of things to do and answers with what it saw afterwards."""
from __future__ import annotations

import ctypes
import json
import logging
import msvcrt
import os
import threading
import time
from collections.abc import Callable
from ctypes import wintypes

from ..skills.hands import exe_of
from . import keys
from .turns import Turns

log = logging.getLogger("desk.vscode")
PIPES = "\\\\.\\pipe\\"
PREFIX = "jarvis-vscode-"
EXE = "code.exe"
F19 = 0x82                     # package.json: VS Code passes it to the extension and says where the cursor is
PROBE_S = 0.4                 # a window whose extension hangs must not hold up the one in front
ANSWER_S = 5.0                # a rename in a big project; everything else answers in a few ms


def pipes() -> list[str]:
    """One per open VS Code window."""
    return [PIPES + p for p in os.listdir(PIPES) if p.startswith(PREFIX)]


def connect(pipe: str):
    """The open pipe, once it is sure that VS Code itself is at the other end: any program can make a pipe of this name.
    The flags keep that end from acting in your name."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                              wintypes.DWORD, wintypes.HANDLE]
    k.CreateFileW.restype = wintypes.HANDLE
    h = k.CreateFileW(pipe, 0xC0000000, 0, None, 3, 0x00100000 | 0x00010000, None)     # SQOS_PRESENT | IDENTIFICATION
    if h is None or h == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    f = open(msvcrt.open_osfhandle(h, os.O_BINARY), "r+b", buffering=0)               # it closes the handle too
    pid = wintypes.DWORD()
    k.GetNamedPipeServerProcessId.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    if not k.GetNamedPipeServerProcessId(h, ctypes.byref(pid)) or exe_of(pid.value) != EXE:
        f.close()
        raise PermissionError("another program answers under this name")
    return f


def ask(pipe: str, message: dict, secs: float = ANSWER_S) -> dict | None:
    """The answer; "elsewhere" when that window is closing; None when it took the message and does not answer. Its own
    thread: a pipe read cannot be given a time limit."""
    box: dict = {}

    def run():
        try:
            f = connect(pipe)
        except OSError:                                    # nothing was sent
            box["out"] = {"state": "elsewhere"}
            return
        try:
            with f:
                f.write(json.dumps(message).encode() + b"\n")
                got = b""
                while not got.endswith(b"\n") and (piece := f.read(65536)):
                    got += piece
            box["out"] = json.loads(got)
        except (OSError, ValueError) as e:
            log.info("vscode pipe: %s", type(e).__name__)
    t = threading.Thread(target=run, daemon=True, name="vscode")
    t.start()
    t.join(secs)
    return box.get("out")


class VSCode:
    def __init__(self, turns: Turns, pipes: Callable[[], list[str]] = pipes, ask: Callable = ask,
                 sleep=time.sleep, clock: Callable[[], float] = time.monotonic, press=keys.chord, hands_off=keys.hands_off):
        self.turns, self.pipes, self.ask, self.sleep, self.clock = turns, pipes, ask, sleep, clock
        self.press, self.hands_off = press, hands_off
        self.unsure = False                                # the last F19 got no answer: it may still arrive
        self.busy = ""                                     # the window something was sent to and not yet answered
        turns.on_stop.append(self.stop)

    def stop(self) -> None:
        """What VS Code is still working out (a rename in a big project) must not happen any more."""
        if pipe := self.busy:
            threading.Thread(target=self.ask, args=(pipe, {"do": "stop"}, PROBE_S), daemon=True, name="vscode-stop").start()

    @staticmethod
    def is_front(w: dict) -> bool:
        return w["exe"].lower() == EXE

    def _front(self) -> tuple[str, dict]:
        """(pipe, {state: here, ...}) of the window that has the focus, else ("", why). It gets it a moment after Windows
        says so."""
        end, hung = self.clock() + 0.6, False
        while True:
            found = self.pipes()
            if not found:
                return "", {"state": "no", "text": "To work in VS Code I need my extension there. Run "
                                                   "\u201cjarvis vscode\u201d in a terminal, then restart VS Code."}
            for pipe in found:
                out = self.turns.issue(self.ask, pipe, {"do": "here"}, PROBE_S)
                hung = hung or out is None
                if out is not None and out.get("state") == "here":
                    return pipe, out
                if out is not None and out.get("state") == "no":
                    return "", {"state": "no", "text": "VS Code still runs an older version of my extension. Press "
                                                       "Ctrl+Shift+P and choose \u201cDeveloper: Reload Window\u201d."}
            if self.clock() > end:
                return "", {"state": "no", "text": "VS Code is busy and does not answer, so I did nothing." if hung else
                            "VS Code doesn't have the keyboard, so I did nothing."}
            self.sleep(0.05)

    def cursor(self) -> str:
        """file, other (a search box, a chat, a list), or why it is neither: in a terminal VS Code passes no key on. Only
        VS Code knows this, and it tells no extension. But it does choose by it which key binding applies, so we
        press one."""
        pipe, here = self._front()
        if not pipe:
            return here["text"]
        if not self.hands_off():
            return "A Ctrl, Shift, Alt or Windows key is down, so I did nothing."
        for again in (True, False) if self.unsure else (False,):       # a late one would answer for the wrong place
            self.turns.issue(self.press, F19)
            after = here.get("seen", 0) + (self.unsure and not again)
            out = self.turns.issue(self.ask, pipe, {"do": "typing", "after": after}, 1.0)
        self.unsure = out is None or out.get("state") != "done"
        return "The cursor is in a terminal, so I did nothing." if self.unsure else str(out.get("text"))

    def not_typing(self) -> str:
        """"" while the cursor is in a file, or why "delete that" is not about the file."""
        at = self.cursor()
        if at == "other":
            return "The cursor is not in the file, so I did nothing. Click in the text first."
        return "" if at == "file" else at

    def do(self, verb: str, **args) -> dict:
        """{state, text, ...} from the window that has the focus."""
        pipe, out = self._front()
        if not pipe:
            return out
        self.busy = pipe
        try:
            # a window that hangs now and wakes up later must not do it then
            late = int((time.time() + ANSWER_S) * 1000)
            out = self.turns.issue(self.ask, pipe, {"do": verb, "expires": late, **args}, ANSWER_S)
        finally:
            self.busy = ""
        if out is None:
            return {"state": "unconfirmed", "text": "VS Code has not answered. Check the window."}
        if out.get("state") == "elsewhere":
            return {"state": "no", "text": "VS Code lost the keyboard, so I did nothing."}
        return out
