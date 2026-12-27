"""What is on your screen, as text, when you ask: "explain this error", "summarize this page". Windows UI Automation (the
API screen readers use) gives the text of the window in front and what is selected. Read-only and never in the
background. Password boxes and password managers are never read, and obvious secrets are hidden before the text goes to
a model.

Order: each document's TextPattern (Chrome, Edge, VS Code, Word, terminals: 0.01 s for 20k characters), else the names
of the text controls in the window, walked with a node and time cap. Not GetVisibleRanges: on VS Code it took 27.5 s."""
from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable

log = logging.getLogger("desk.screen")
TEXT_MAX = 4000
SELECTION_MAX = 1500
WALK_NODES = 1500
WALK_S = 2.5
READ_S = 8.0                     # one window that never answers must not hold up the conversation
OBJECT = chr(0xFFFC)             # the "object" placeholder Chromium puts where images and icons are
ICONS = re.compile("[" + chr(0xE000) + "-" + chr(0xF8FF) + "]")   # private-use glyphs (VS Code's icon font)
TERMINALS = {"windowsterminal.exe", "cmd.exe", "powershell.exe", "pwsh.exe", "conhost.exe", "wezterm-gui.exe",
             "alacritty.exe", "mintty.exe"}
# Never read (the text would go to a third-party model): password managers and authenticator apps.
NEVER = re.compile(r"keepass|bitwarden|1password|lastpass|dashlane|nordpass|proton ?pass|enpass|roboform|"
                   r"\bkeeper ?(?:password|security|desktop)|keeperpasswordmanager|authenticator|authy", re.I)
# Obvious secrets are replaced before the text leaves this computer: private keys, common API
# key shapes, JWTs, and "password/secret/token/api key = value" pairs (a terminal printing env vars, a .env file).
SECRETS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"
    r"|\b(?:sk-(?:ant-|proj-)?[\w-]{20,}|AIza[\w-]{35}|AKIA[0-9A-Z]{16}|gh[pousr]_\w{30,}|github_pat_\w{40,}"
    r"|xox[abprs]-[\w-]{10,}|gsk_\w{20,}|nvapi-[\w-]{20,}|hf_\w{30,}|eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,})"
    r"|(?i:\b(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret)"
    r"\b[\"']?\s*[=:]\s*)[\"']?[^\s\"']{4,}")


def redact(text: str) -> tuple[str, int]:
    """(text with obvious secrets replaced, how many)."""
    n = 0

    def hide(m):
        nonlocal n
        n += 1
        pair = re.match(r"(?i)(.*?[=:]\s*[\"']?)", m.group(0))
        return (pair.group(1) if pair and not m.group(0).startswith("-----") else "") + "[hidden]"
    return SECRETS.sub(hide, text), n


TEXTY = {"TextControl", "EditControl", "DocumentControl", "ListItemControl", "DataItemControl", "HyperlinkControl",
         "HeaderItemControl", "TreeItemControl", "ButtonControl"}


def tidy(text: str) -> str:
    text = ICONS.sub(" ", text.replace("\r", "\n").replace(OBJECT, " "))
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def cut(text: str, limit: int, tail: bool) -> tuple[str, bool]:
    """(text, was_cut). A terminal keeps its end (the newest output, where the error is); anything else keeps its
    start and its end."""
    if len(text) <= limit:
        return text, False
    if tail:
        return "... " + text[-limit:].lstrip(), True
    head = limit * 5 // 8
    return text[:head].rstrip() + "\n...\n" + text[-(limit - head):].lstrip(), True


def secret(control) -> bool:
    try:
        return bool(control.IsPassword)
    except Exception:  # noqa: BLE001  a control that cannot say is treated as not a password box
        return False


def _documents(auto, window, clock: Callable[[], float], depth: int = 14):
    """Document/edit controls in the window, found by a walk capped by nodes and time."""
    start, n, found = clock(), 0, 0
    for c, _d in auto.WalkControl(window, maxDepth=depth):
        n += 1
        if n > WALK_NODES or clock() - start > WALK_S or found >= 6:
            return
        if c.ControlTypeName in ("DocumentControl", "EditControl") and not secret(c):
            found += 1
            yield c


def read_window(auto, window, terminal: bool = False, clock: Callable[[], float] = time.time) -> dict:
    """{text, selection, source, cut} for one top-level UIA window."""
    texts, selection = [], []
    for doc in _documents(auto, window, clock):
        try:
            tp = doc.GetPattern(auto.PatternId.TextPattern)
        except Exception:  # noqa: BLE001
            tp = None
        if not tp:
            continue
        try:
            for r in tp.GetSelection() or []:
                s = r.GetText(SELECTION_MAX + 1) or ""
                if s.strip():
                    selection.append(s)
            texts.append(tp.DocumentRange.GetText(60000) or "")
        except Exception:  # noqa: BLE001  one document failing leaves the others
            log.debug("text pattern read failed", exc_info=True)
    source = "document"
    if not any(tidy(t) for t in texts):
        source, texts, seen, start, n = "controls", [], set(), clock(), 0
        for c, _d in auto.WalkControl(window, maxDepth=40):
            n += 1
            if n > WALK_NODES or clock() - start > WALK_S:
                break
            if c.ControlTypeName in TEXTY and not secret(c):
                name = (c.Name or "").strip()
                if name and name not in seen:
                    seen.add(name)
                    texts.append(name)
    body, hidden = redact(tidy("\n".join(texts)))
    picked, hidden_sel = redact(tidy("\n".join(selection)))
    text, was_cut = cut(body, TEXT_MAX, tail=terminal)
    sel, _ = cut(picked, SELECTION_MAX, tail=False)
    return {"text": text, "selection": sel, "source": source, "cut": was_cut, "hidden": hidden + hidden_sel}


# --- the clipboard, on request only ("explain what I copied") ---------------------------------------------------
# Never watched: read once when you ask. A password manager marks what it copies (Windows' own formats below); a
# lone password-like token is refused too, and secrets in longer text are hidden like the screen's.
CLIP_MAX = 4000
CLIP_BYTES = 2_000_000           # a huge copy is refused before it is read
CLIP_S = 5.0                     # GetClipboardData can wait on a hung app that "renders" its copy late
PRIVATE_FORMATS = ("ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore")
NO_HISTORY = "CanIncludeInClipboardHistory"        # a DWORD 0 here: "keep this out of clipboard history"


def password_like(text: str) -> bool:
    """One token that reads like a password or a key: mixed character kinds, or a long hex/base64 string."""
    t = text.strip()
    if not re.fullmatch(r"\S{8,512}", t) or re.match(r"(?i)https?://|www\.", t):
        return False
    kinds = sum(bool(re.search(c, t)) for c in (r"[a-z]", r"[A-Z]", r"[0-9]", r"[^A-Za-z0-9]"))
    return kinds >= 3 or (kinds >= 2 and bool(re.fullmatch(r"[A-Za-z0-9+/=_-]{16,}", t))) or \
        (kinds == 2 and len(t) <= 24 and bool(re.search(r"[0-9]", t)))    # hunter2hunter


def read_clipboard() -> tuple[str | None, bool]:
    """(the clipboard's text or None, marked private). Win32 directly: Qt's clipboard is the UI thread's."""
    import ctypes
    from ctypes import wintypes
    u32, k32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    u32.OpenClipboard.argtypes, u32.OpenClipboard.restype = [wintypes.HWND], wintypes.BOOL
    u32.GetClipboardData.argtypes, u32.GetClipboardData.restype = [wintypes.UINT], wintypes.HANDLE
    u32.RegisterClipboardFormatW.argtypes, u32.RegisterClipboardFormatW.restype = [wintypes.LPCWSTR], wintypes.UINT
    u32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    k32.GlobalLock.argtypes, k32.GlobalLock.restype = [wintypes.HGLOBAL], ctypes.c_void_p
    k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    for _ in range(10):                            # another app may hold it for a moment
        if u32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise OSError("the clipboard is busy")
    try:
        if any(u32.IsClipboardFormatAvailable(u32.RegisterClipboardFormatW(f)) for f in PRIVATE_FORMATS):
            return None, True
        fmt = u32.RegisterClipboardFormatW(NO_HISTORY)
        if u32.IsClipboardFormatAvailable(fmt) and (h := u32.GetClipboardData(fmt)):
            ptr = k32.GlobalLock(h)
            try:
                if ptr and ctypes.c_uint32.from_address(ptr).value == 0:
                    return None, True
            finally:
                k32.GlobalUnlock(h)
        h = u32.GetClipboardData(13)               # CF_UNICODETEXT
        if not h:
            return None, False
        k32.GlobalSize.argtypes, k32.GlobalSize.restype = [wintypes.HGLOBAL], ctypes.c_size_t
        if k32.GlobalSize(h) > CLIP_BYTES:
            raise ValueError("the copied text is too big to read")
        ptr = k32.GlobalLock(h)
        try:
            return (ctypes.wstring_at(ptr) if ptr else None), False
        finally:
            k32.GlobalUnlock(h)
    finally:
        u32.CloseClipboard()


class Screen:
    def __init__(self, hands, auto=None, clip: Callable[[], tuple[str | None, bool]] = read_clipboard):
        self.clip, self.clip_busy = clip, threading.Event()
        self.hands, self._auto = hands, auto                   # hands: the window list
        self.busy = threading.Event()                          # one read at a time: a hung app holds only one

    @property
    def auto(self):
        if self._auto is None:
            import uiautomation
            self._auto = uiautomation
        return self._auto

    def _read(self, hwnd: int, terminal: bool) -> dict | None:
        """read_window on its own thread (UIA calls into the other app and can block): None after READ_S."""
        box: dict = {}
        auto = self.auto
        if self.busy.is_set():                                 # the last read is still stuck in that app
            return None
        self.busy.set()

        def run():
            try:
                with auto.UIAutomationInitializerInThread():
                    box["got"] = read_window(auto, auto.ControlFromHandle(hwnd), terminal)
            except Exception as e:  # noqa: BLE001
                box["error"] = e
            finally:
                self.busy.clear()
        t = threading.Thread(target=run, daemon=True, name="screen-read")
        t.start()
        t.join(READ_S)
        if "error" in box:
            raise box["error"]
        return box.get("got")

    def screen_text(self, p: dict) -> dict:
        """The window in front as text."""
        try:
            return self._screen_text()
        except Exception as e:  # noqa: BLE001  e.g. uiautomation missing: a plain refusal, never a crash
            log.exception("screen text failed")
            return {"ok": False, "error": f"could not read the screen: {type(e).__name__}"}

    def _screen_text(self) -> dict:
        from .hands import clean
        _, top = self.hands.front_window()
        if top is None:
            return {"ok": True, "verified": False, "message": "no app window is open"}
        head = {"ok": True, "app": top["exe"], "window": clean(top["title"], 150)}
        if NEVER.search(top["exe"]) or NEVER.search(top["title"]):
            return {**head, "verified": False, "message": "not read: that looks like a password manager"}
        t = time.time()
        got = self._read(top["hwnd"], top["exe"].lower() in TERMINALS)
        if got is None:
            log.warning("screen text: %s did not answer in %.0fs", top["exe"], READ_S)
            return {**head, "verified": False, "message": "that window did not answer in time"}
        log.info("screen text: %s, %d chars, selection %d, %s, %d hidden, %.1fs", top["exe"], len(got["text"]),
                 len(got["selection"]), got["source"], got["hidden"], time.time() - t)
        if not got["text"] and not got["selection"]:
            return {**head, "verified": False,
                    "message": "that window shares no readable text (an image, a game or a custom-drawn app)"}
        return {**head, "verified": True, "selection": got["selection"], "text": got["text"],
                "message": "text from the screen" + (", cut" if got["cut"] else "")}

    def clipboard_text(self, p: dict) -> dict:
        box: dict = {}

        def run():
            try:
                box["got"] = self.clip()
            except Exception as e:  # noqa: BLE001
                box["error"] = e
        if self.clip_busy.is_set():                  # the last read is still stuck in a hung app
            return {"ok": False, "error": "the clipboard is busy (another app holds it)"}
        self.clip_busy.set()

        def guarded():
            try:
                run()
            finally:
                self.clip_busy.clear()
        t = threading.Thread(target=guarded, daemon=True, name="clipboard")
        t.start()
        t.join(CLIP_S)
        if t.is_alive():
            log.warning("clipboard read did not finish in %.0fs", CLIP_S)
            return {"ok": False, "error": "the app that copied it is not answering"}
        if "error" in box:
            log.warning("clipboard read failed: %s", box["error"])
            return {"ok": False, "error": f"could not read the clipboard: {box['error']}"[:200]}
        text, private = box["got"]
        if private:
            return {"ok": True, "verified": False, "message": "not read: a password manager marked it private"}
        text = tidy(text or "")
        if not text:
            return {"ok": True, "verified": False, "message": "the clipboard holds no text (an image or nothing)"}
        if password_like(text):
            return {"ok": True, "verified": False, "message": "not read: it looks like a password"}
        text, hidden = redact(text)
        text, was_cut = cut(text, CLIP_MAX, tail=False)
        log.info("clipboard text: %d chars, %d hidden", len(text), hidden)
        return {"ok": True, "verified": True, "text": text,
                "message": "the copied text" + (", cut" if was_cut else "")}
