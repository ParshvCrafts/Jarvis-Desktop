"""Opening apps and links, playing music, media keys. Each action checks its own parameters, acts, then looks for evidence
that it worked: a window that appeared, a page title, a media session that is playing. The result says only what was seen.

Apps come from Windows' Start list (desktop and Store apps) minus shells and installers, plus your own in apps.json
({"name": "path or command", "deny": ["name", ...]})."""
from __future__ import annotations

import asyncio
import ctypes
import difflib
import html
import json
import logging
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path

log = logging.getLogger("desk.hands")

APP_NAME = re.compile(r"^(?=.*[A-Za-z0-9])[\w .+&'()-]{1,40}$")
NOT_APPS = re.compile(r"uninstall|setup|install|readme|help|manual|documentation|license|release notes|"
                      r"command prompt|powershell|terminal|\bcmd\b|regedit|registry|debug|repair|recovery|"
                      r"safe mode|bash|wsl|python \d|console|prompt|shell|ubuntu|debian|kali|linux|msys|"
                      r"sandbox|subsystem|git gui|cygwin|mingw|developer command", re.I)
# what a name launches: never a shell, script host or terminal, whatever the Start entry is called
SHELL_TARGET = re.compile(r"(^|[\\/!._ -])(cmd|powershell|pwsh|wt|windowsterminal|wsl|bash|sh|mshta|wscript|cscript|"
                          r"conhost|ubuntu\w*|debian\w*|kali\w*|msys\w*|mintty|git-bash|regedit|python\w*|"
                          r"windowssandbox)(\.exe)?($|[\\/!._ -])", re.I)
ALIASES = {"vs code": "Visual Studio Code", "vscode": "Visual Studio Code", "code": "Visual Studio Code",
           "chrome": "Google Chrome", "edge": "Microsoft Edge", "explorer": "File Explorer", "files": "File Explorer",
           "word": "Word", "excel": "Excel", "powerpoint": "PowerPoint", "outlook": "Outlook", "teams": "Microsoft Teams"}
BUILTIN = {"file explorer": "explorer.exe", "explorer": "explorer.exe", "settings": "ms-settings:",
           "calculator": "calc.exe", "notepad": "notepad.exe", "paint": "mspaint.exe",
           "snipping tool": "ms-screenclip:"}                  # (task manager needs admin: a UAC prompt)
YOUTUBE = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}
TRANSIENT = re.compile(r"^(untitled|new tab|loading|about:blank)\b", re.I)    # titles before a page has loaded
BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "arc.exe"}
MEDIA_KEYS = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1, "mute": 0xAD, "volume_down": 0xAE,
              "volume_up": 0xAF, "stop": 0xB2}
PLAYING, PAUSED = 4, 5                                       # GlobalSystemMediaTransportControlsSessionPlaybackStatus
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"


# --- pure helpers (tested) ----------------------------------------------------------------------------------
def blocked(name: str, target: str) -> bool:
    return bool(NOT_APPS.search(name) or SHELL_TARGET.search(target))


def clean(text: str, n: int = 100) -> str:
    """Web text going into a receipt: no control characters, short (it is data, not instructions)."""
    return " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", text or "").split())[:n]


def norm(name: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9+ ]", " ", name.lower()).split())


def match_app(name: str, apps: dict[str, str]) -> tuple[str | None, list[str]]:
    """Best installed app for what was said, or (None, close suggestions). Nickname, exact, then 'starts with',
    then all words contained, then a close spelling."""
    want = norm(name)
    names = {norm(k): k for k in apps}
    if (alias := norm(ALIASES.get(want, ""))) in names:
        return names[alias], []
    if want in names:
        return names[want], []
    starts = sorted((n for n in names if n.startswith(want + " ") or n.split(" ")[0] == want), key=len)
    if starts:
        return names[starts[0]], []
    words = set(want.split())
    contains = sorted((n for n in names if words <= set(n.split())), key=len)
    if contains:
        return names[contains[0]], []
    close = difflib.get_close_matches(want, list(names), n=3, cutoff=0.75)
    if close:
        return names[close[0]], []
    return None, [names[n] for n in difflib.get_close_matches(want, list(names), n=3, cutoff=0.4)]


def safe_url(url: str) -> str | None:
    """http(s) only, no credentials in the URL, sane length. Everything else is refused."""
    if not isinstance(url, str) or len(url) > 2000 or any(c in url for c in "\r\n\t "):
        return None
    try:
        u = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        return None
    return url


def youtube_first(page: str) -> tuple[str, str] | None:
    """(video id, title) of the first real video in a YouTube results page (shorts and ads are other
    renderers and are skipped)."""
    for m in re.finditer(r'"videoRenderer":\{"videoId":"([\w-]{11})"', page):
        tail = page[m.end():m.end() + 4000]
        t = re.search(r'"title":\{"runs":\[\{"text":"((?:[^"\\]|\\.)*)"', tail)
        try:
            title = json.loads(f'"{t.group(1)}"') if t else ""
        except ValueError:
            title = ""
        return m.group(1), clean(title)
    return None


def words(text: str) -> set[str]:
    return {w for w in norm(text).split() if len(w) > 2}


def same_media(a: str, b: str) -> bool:
    """Does a media session title look like the video we opened? (Chrome may shorten or decorate titles)"""
    wa, wb = words(a), words(b)
    return bool(wa and wb) and len(wa & wb) >= max(1, round(0.6 * min(len(wa), len(wb))))


# --- Windows plumbing ---------------------------------------------------------------------------------------
user32 = ctypes.windll.user32 if os.name == "nt" else None
kernel32 = ctypes.windll.kernel32 if os.name == "nt" else None


if kernel32 is not None:
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD)]
POWERSHELL = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / r"System32\WindowsPowerShell\v1.0\powershell.exe")


def exe_of(pid: int) -> str:
    return Path(exe_path(pid)).name.lower()


def exe_path(pid: int) -> str:
    h = kernel32.OpenProcess(0x1000, False, pid)                # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf, size = ctypes.create_unicode_buffer(520), wintypes.DWORD(520)
        ok = kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        return buf.value if ok else ""
    finally:
        kernel32.CloseHandle(h)


def windows() -> list[dict]:
    """Visible, titled top-level windows (minimized ones too, flagged "min"): hwnd, title, exe, rect."""
    out = []
    PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                pid, rect = wintypes.DWORD(), wintypes.RECT()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                out.append({"hwnd": int(hwnd), "pid": pid.value, "title": buf.value, "exe": exe_of(pid.value),
                            "rect": (rect.left, rect.top, rect.right, rect.bottom), "min": bool(user32.IsIconic(hwnd))})
        return True
    user32.EnumWindows(PROC(each), 0)
    return out


def foreground() -> int:
    return int(user32.GetForegroundWindow() or 0)


def press(vk: int, times: int = 1) -> None:
    for _ in range(times):
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, 2, 0)                        # KEYEVENTF_KEYUP
        time.sleep(0.03)


def media_sessions() -> list[dict]:
    """Windows' now-playing list (what the volume flyout shows): app, title, status (4 playing, 5 paused)."""
    async def read():
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as M
        m = await M.request_async()
        out = []
        for s in m.get_sessions():
            info = await s.try_get_media_properties_async()
            out.append({"app": s.source_app_user_model_id, "title": info.title or "", "artist": info.artist or "",
                        "status": int(s.get_playback_info().playback_status)})
        return out
    try:
        return asyncio.run(read())
    except Exception as e:  # noqa: BLE001  no evidence is reported as such, never as success
        log.warning("media sessions unreadable: %s", type(e).__name__)
        return []


_apps_cache: tuple[float, dict[str, str]] = (0.0, {})


def start_apps(ttl: float = 300.0) -> dict[str, str]:
    """{name: "shell:AppsFolder\\<AppID>"} from Get-StartApps (cached 5 min; ~1 s to read)."""
    global _apps_cache
    if time.monotonic() - _apps_cache[0] < ttl and _apps_cache[1]:
        return _apps_cache[1]
    try:
        out = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command",
                              "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
                              "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"],
                             capture_output=True, encoding="utf-8", errors="replace", timeout=20,
                             creationflags=0x08000000)                                    # no console window
        if out.returncode != 0:
            raise OSError(f"Get-StartApps exit {out.returncode}")
        rows = json.loads(out.stdout or "[]")
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        log.warning("start apps unreadable: %s", type(e).__name__)
        return _apps_cache[1]
    apps = {}
    for r in rows if isinstance(rows, list) else [rows]:
        name, aid = (r.get("Name"), r.get("AppID")) if isinstance(r, dict) else (None, None)
        if isinstance(name, str) and isinstance(aid, str) and name.strip() and not blocked(name, aid):
            apps.setdefault(" ".join(name.split()), "shell:AppsFolder\\" + aid)
    _apps_cache = (time.monotonic(), apps)
    return apps


def fetch(url: str, timeout: float = 8.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(3_000_000).decode("utf-8", "replace")


# --- the actions --------------------------------------------------------------------------------------------
class Hands:
    def __init__(self, data: Path, *, start=os.startfile, wins: Callable[[], list[dict]] = windows,
                 fg: Callable[[], int] = foreground, keys=press, media=media_sessions, get=fetch,
                 apps: Callable[[], dict[str, str]] = start_apps, sleep=time.sleep, clock=time.monotonic,
                 front: Callable[[int], bool] | None = None):
        self.data, self.start, self.wins, self.fg, self.keys = data, start, wins, fg, keys
        self.media, self.get, self.find_apps, self.sleep, self.clock = media, get, apps, sleep, clock
        if front is None:
            from ..win.winutil import bring_forward as front
        self.front = front                                    # restore + raise a window (playback needs it)
        self.pointer = None                                   # ui.body.Pointer: shows where things happened
        self.dpr = 1.0                                        # physical -> Qt logical pixels (set by the app)

    def active_window(self, p: dict) -> dict:
        """The window being worked in and the other open ones, top first."""
        wins, top = self.front_window()
        if top is None:
            return {"ok": True, "verified": False, "message": "no app window is open"}
        others = [f"{clean(w['title'], 60)} ({w['exe']})" for w in wins if w is not top and not w.get("min")][:6]
        return {"ok": True, "verified": True, "app": top["exe"], "window": clean(top["title"], 150),
                "message": "open too: " + "; ".join(others) if others else "no other windows open"}

    def front_window(self) -> tuple[list[dict], dict | None]:
        """(the open windows, the one in front). This app's own windows are skipped: you are talking to it, not
        asking about it."""
        wins = [w for w in self.wins() if w.get("pid") != os.getpid()]
        fg = self.fg()
        return wins, next((w for w in wins if w["hwnd"] == fg), None) or next(
            (w for w in wins if not w.get("min")), None)

    def app_list(self) -> dict[str, str]:
        apps = {**BUILTIN, **self.find_apps()}
        try:
            extra = json.loads((self.data / "apps.json").read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            extra = {}
        except (OSError, ValueError):
            log.warning("apps.json unreadable: ignored", exc_info=True)
            extra = {}
        if isinstance(extra, dict):
            deny = extra.get("deny") if isinstance(extra.get("deny"), list) else []
            deny = {norm(x) for x in deny if isinstance(x, str)}
            apps.update({k: v for k, v in extra.items() if isinstance(v, str) and k != "deny"})
            apps = {k: v for k, v in apps.items() if norm(k) not in deny}
        return {k: v for k, v in apps.items() if not blocked(k, v)}

    def _wait_window(self, test: Callable[[dict], bool], before: set[int], secs: float) -> dict | None:
        """A window passing `test` that is new, or is now in front (an app already open comes forward)."""
        end = self.clock() + secs
        while True:
            fg = self.fg()
            for w in self.wins():
                if test(w) and (w["hwnd"] not in before or w["hwnd"] == fg):
                    return w
            if self.clock() >= end:
                return None
            self.sleep(0.25)

    def _show(self, w: dict, caption: str) -> None:
        if self.pointer is None:
            return
        left, top, right, _ = w["rect"]
        try:
            self.pointer.glide(int((left + right) / 2 / self.dpr), int((top + 18) / self.dpr), caption)
            self.pointer.done()
        except Exception:  # noqa: BLE001  the cursor is decoration; never cost the action
            log.exception("pointer failed")

    def open_app(self, p: dict) -> dict:
        name = p.get("app")
        if not isinstance(name, str) or not APP_NAME.match(name) or not norm(name):
            return {"ok": False, "error": "app must be a short name"}
        apps = self.app_list()
        found, maybe = match_app(name, apps)
        if found is None:
            return {"ok": False, "error": f"no app called {name!r} on this computer"
                    + (f"; did you mean {', '.join(maybe)}?" if maybe else "")}
        if blocked(found, apps[found]):                       # belt and braces: never a shell
            return {"ok": False, "error": f"{found} is not something I open"}
        before = {w["hwnd"] for w in self.wins()}
        self.start(apps[found])
        tokens = words(found) or {norm(found)}
        target = Path(apps[found].split("!")[0]).stem.lower()

        def looks_right(w):
            return bool(tokens & (words(w["title"]) | words(w["exe"].removesuffix(".exe")))) or \
                w["exe"].removesuffix(".exe") == target
        w = self._wait_window(looks_right, before, 10.0)
        if w is None:
            return {"ok": True, "app": found, "verified": False,
                    "message": f"started {found}, but no {found} window showed up within 10 s"}
        self._show(w, f"Opened {found}")
        return {"ok": True, "app": found, "verified": True, "window": w["title"][:120],
                "message": f"{found} is open ({w['title'][:80]})"}

    def _open_in_browser(self, url: str, expect: Callable[[dict, bool], bool], secs: float = 10.0) -> dict | None:
        """A browser window whose title changed after the link opened and passes expect(window, is_new)."""
        before = {w["hwnd"]: w["title"] for w in self.wins()}
        self.start(url)

        def changed(w):
            return (w["exe"] in BROWSERS and before.get(w["hwnd"]) != w["title"]
                    and not TRANSIENT.match(w["title"]) and expect(w, w["hwnd"] not in before))
        return self._wait_window(changed, set(), secs)

    def open_url(self, p: dict) -> dict:
        url = safe_url(p.get("url"))
        if url is None:
            return {"ok": False, "error": "only plain http(s) links can be opened"}
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        if host in YOUTUBE:                                   # a video link must end playing, like play_youtube
            if parts.path.startswith(("/results", "/feed")) or parts.path in ("", "/"):
                return {"ok": False, "error": "that is a YouTube page, not a video: to play something use "
                        "play_youtube with search words"}
            return self._play_url(url, "", fallback=True)
        labels = words(" ".join(host.removeprefix("www.").split(".")[:-1])) or words(host)
        w = self._open_in_browser(url, lambda w, new: new or bool(labels & words(w["title"])))
        if w is None:
            return {"ok": True, "url": url, "verified": False, "message": f"opened {host}, but could not see the page load"}
        self._show(w, f"Opened {host}")
        return {"ok": True, "url": url, "verified": True, "page": clean(w["title"], 120),
                "message": f"opened {host}"}

    def play_youtube(self, p: dict) -> dict:
        q = p.get("query")
        if not isinstance(q, str) or not 1 <= len(q.strip()) <= 120:
            return {"ok": False, "error": "query must be 1-120 characters"}
        try:
            hit = youtube_first(self.get("https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q)))
        except OSError as e:
            return {"ok": False, "error": f"could not search YouTube ({type(e).__name__})"}
        if hit is None:
            return {"ok": False, "error": f"no YouTube video found for {q!r}"}
        vid, title = hit
        return self._play_url(f"https://www.youtube.com/watch?v={vid}", title)

    def _play_url(self, url: str, title: str, fallback: bool = False) -> dict:
        """Open a YouTube video and make sure it plays: the media session says so, or one play key if paused.
        Without a known title (a link you gave), the page title names the video."""
        w = self._open_in_browser(url, lambda w, new: "youtube" in w["title"].lower(), 12.0)
        if w is not None and (w.get("min") or w["hwnd"] != self.fg()):
            self.front(w["hwnd"])                             # a tab never on screen does not start (Chrome)
        if not title and w is not None:
            title = clean(re.split(r" - YouTube", w["title"])[0], 150)
            title = re.sub(r"^\(\d+\)\s*", "", title)        # "(3) Title - YouTube": unread count
        if not title:
            return {"ok": True, "url": url, "verified": False, "playing": False,
                    "message": "opened the YouTube link, but could not see the video load"}
        status, pressed = self._playing(title, 8.0), False
        if status == PAUSED:                                  # autoplay held back: one play key, then look again
            self.keys(MEDIA_KEYS["play_pause"])
            pressed = True
            status = self._playing(title, 4.0)
        if status is None and fallback:                       # no player at all: a dead link (models recall
            out = self.play_youtube({"query": title[:120]})   # old ones): play that title's top hit instead
            if out.get("ok"):
                out["message"] = "that link's video did not play; " + out["message"] + " (top search result for its title)"
            return out
        if w is not None:
            self._show(w, f"Playing: {title[:40]}")
        playing = status == PLAYING
        msg = ("playing the video on YouTube" if playing else
               "opened the video on YouTube, but Windows does not report it playing"
               + (" (paused)" if status == PAUSED else ""))
        return {"ok": True, "video": title[:150], "url": url, "verified": playing, "playing": playing,
                "pressed_play": pressed, "message": msg}

    def _playing(self, title: str, secs: float) -> int | None:
        """The media session status for this video (4 playing, 5 paused), waiting up to secs for it to appear
        and start."""
        end, status = self.clock() + secs, None
        while True:
            for s in self.media():
                if any(b in s["app"].lower() for b in ("chrome", "edge", "firefox", "brave", "opera", "vivaldi")) \
                        and same_media(s["title"], title):
                    status = s["status"]
            if status == PLAYING or self.clock() >= end:
                return status
            self.sleep(0.5)

    def media_key(self, p: dict) -> dict:
        key, times = p.get("key"), p.get("times", 1)
        if key not in MEDIA_KEYS and key not in ("play", "pause") or not isinstance(times, int) or not 1 <= times <= 10:
            return {"ok": False, "error": f"key must be one of {sorted(MEDIA_KEYS) + ['pause', 'play']}, times 1-10"}
        sessions = self.media()
        before = {(s["app"], s["title"]): s["status"] for s in sessions}
        if key in ("play", "pause"):                          # the toggle key would START something on "pause"
            playing = [s for s in sessions if s["status"] == PLAYING]
            if (key == "pause") == (not playing):
                return {"ok": True, "key": key, "verified": True, "state": "playing" if playing else "not playing",
                        "message": "nothing is playing" if key == "pause" else
                        f"already playing: {clean(playing[0]['title'], 80)}"}
            key_vk = MEDIA_KEYS["play_pause"]
        else:
            key_vk = MEDIA_KEYS[key]
        self.keys(key_vk, times if key.startswith("volume") else 1)
        if key.startswith("volume") or key == "mute":
            return {"ok": True, "key": key, "message": f"pressed {key.replace('_', ' ')}"
                    + (f" x{times}" if times > 1 and key.startswith("volume") else "")}
        self.sleep(0.8)
        now = [s for s in self.media() if s["title"]]
        if not now:
            return {"ok": True, "key": key, "verified": False, "message": f"pressed {key.replace('_', ' ')}; nothing "
                    "is reporting what plays"}
        moved = [s for s in now if before.get((s["app"], s["title"])) != s["status"]]
        s = (moved or [x for x in now if x["status"] == PLAYING] or now)[0]
        state = {PLAYING: "playing", PAUSED: "paused"}.get(s["status"], "stopped")
        return {"ok": True, "key": key, "verified": bool(moved), "now": clean(html.unescape(s["title"]), 120),
                "state": state, "message": f"{key.replace('_', ' ')}: now {state}"
                + ("" if moved else " (no change seen, it may not have reached the player)")}
