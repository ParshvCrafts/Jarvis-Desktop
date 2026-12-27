"""The client side of the VS Code extension, over a real named pipe."""
import json
import os
import threading
import time

import pytest

from jarvis.control import vscode
from jarvis.control.turns import Stopped, Turns


def server(name, answer):
    """One VS Code window: a real named pipe that answers one message."""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateNamedPipeW.restype = wintypes.HANDLE
    k.CreateNamedPipeW.argtypes = [wintypes.LPCWSTR] + [wintypes.DWORD] * 6 + [ctypes.c_void_p]
    for f in ("ConnectNamedPipe", "ReadFile", "WriteFile", "FlushFileBuffers", "CloseHandle"):
        getattr(k, f).argtypes = [wintypes.HANDLE] + {"ConnectNamedPipe": [ctypes.c_void_p], "FlushFileBuffers": [], "CloseHandle": []}.get(
            f, [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p])
    h = k.CreateNamedPipeW(vscode.PIPES + name, 3, 0, 1, 65536, 65536, 0, None)
    got = []

    def run():
        k.ConnectNamedPipe(h, None)
        buf, n = ctypes.create_string_buffer(65536), wintypes.DWORD()
        k.ReadFile(h, buf, 65536, ctypes.byref(n), None)
        got.append(json.loads(buf.raw[:n.value]))
        if answer is not None:
            out = json.dumps(answer).encode() + b"\n"
            k.WriteFile(h, out, len(out), ctypes.byref(n), None)
            k.FlushFileBuffers(h)
        else:
            time.sleep(1)
        k.CloseHandle(h)
    threading.Thread(target=run, daemon=True).start()
    return got


@pytest.fixture
def played_here(monkeypatch):
    """These tests play VS Code themselves."""
    monkeypatch.setattr(vscode, "EXE", vscode.exe_of(os.getpid()))


def test_a_message_and_its_answer_travel_over_a_real_pipe(played_here):
    name = f"jarvis-vscode-test{os.getpid()}"
    got = server(name, {"state": "done", "text": "caf\u00e9"})
    assert vscode.PIPES + name in vscode.pipes()
    assert vscode.ask(vscode.PIPES + name, {"do": "find", "words": "caf\u00e9"}, 3) == {"state": "done", "text": "caf\u00e9"}
    assert got == [{"do": "find", "words": "caf\u00e9"}]


def test_a_window_that_took_the_message_but_is_stuck_is_not_called_a_failure(played_here):
    name = f"jarvis-vscode-stuck{os.getpid()}"
    server(name, None)
    assert vscode.ask(vscode.PIPES + name, {"do": "save"}, 0.3) is None
    assert vscode.ask(vscode.PIPES + "jarvis-vscode-gone", {"do": "save"}, 0.3) == {"state": "elsewhere"}


HERE, ELSEWHERE = {"state": "here", "seen": 3}, {"state": "elsewhere"}


def client(answers, turns=None):
    """answers: per window, what it says to "here", then to anything else."""
    now, sent = [0.0], []

    def sleep(s): now[0] += s

    def ask(pipe, message, secs=5):
        sent.append((pipe, message))
        here, rest = answers[pipe]
        got = here if message["do"] == "here" else rest
        return got.pop(0) if isinstance(got, list) and len(got) > 1 else got[0] if isinstance(got, list) else got
    c = vscode.VSCode(turns or Turns(), lambda: list(answers), ask, sleep, lambda: now[0],
                      press=lambda vk: sent.append(("key", vk)), hands_off=lambda: True)
    return c, sent


def test_only_the_window_with_the_focus_acts():
    c, sent = client({"a": (ELSEWHERE, None), "b": ([ELSEWHERE, HERE], {"state": "done", "text": "ok"})})      # it got the focus a moment later
    assert c.do("save")["text"] == "ok"
    assert [p for p, m in sent if m["do"] == "save"] == ["b"]


def test_a_hung_window_neither_blocks_the_front_one_nor_gets_the_command():
    c, sent = client({"hung": (None, None), "b": (HERE, {"state": "done", "text": "ok"})})
    assert c.do("replace", by="")["text"] == "ok"
    assert [m["do"] for p, m in sent if p == "hung"] == ["here"]
    assert sent[-1][1]["expires"] > time.time() * 1000     # and the front one drops it when it is late


def test_without_an_answer_nothing_is_claimed():
    assert client({"a": (HERE, None)})[0].do("save")["state"] == "unconfirmed"
    assert client({})[0].do("save")["state"] == "no"
    assert "keyboard" in client({"a": (ELSEWHERE, None)})[0].do("save")["text"]
    assert "busy" in client({"a": (None, None)})[0].do("save")["text"]


def test_vs_code_itself_says_where_the_cursor_is():
    c, sent = client({"a": (HERE, {"state": "done", "text": "file"})})
    assert c.not_typing() == "" and c.cursor() == "file"
    assert sent[1:3] == [("key", vscode.F19), ("a", {"do": "typing", "after": 3})]
    c, _ = client({"a": (HERE, {"state": "done", "text": "other"})})
    assert c.cursor() == "other" and "not in the file" in c.not_typing()
    for silent in ({"state": "no"}, None):
        c, _ = client({"a": (HERE, silent)})
        assert "terminal" in c.cursor() and "terminal" in c.not_typing()


def test_a_stop_reaches_vs_code_too():
    g = Turns()
    c, sent = client({"a": (HERE, {"state": "done"})}, g)
    with g.running(g.begin()):
        g.stop()
        with pytest.raises(Stopped):
            c.do("save")
    assert sent == []


def test_stop_tells_the_window_that_is_still_working():
    g = Turns()
    c, sent = client({"a": (HERE, {"state": "done"})}, g)
    told, ask = threading.Event(), c.ask

    def slow(pipe, message, secs=5):
        if message["do"] == "rename":
            g.stop()
            told.wait(5)
        elif message["do"] == "stop":
            told.set()
        return ask(pipe, message)
    c.ask = slow
    c.do("rename", to="x")
    assert told.is_set() and not c.busy


def test_an_answer_that_may_be_late_is_not_trusted():
    answers = {"a": (HERE, [{"state": "no"}, {"state": "done", "text": "file"}, {"state": "done", "text": "other"}])}
    c, sent = client(answers)
    assert "terminal" in c.cursor()
    assert c.cursor() == "other"                           # the first answer belonged to the press before
    assert [m["after"] for p, m in sent if p == "a" and m["do"] == "typing"] == [3, 3, 4]


def test_an_older_extension_is_named():
    assert "Reload" in client({"a": ({"state": "no", "text": "does not know that"}, None)})[0].do("save")["text"]


def test_the_extension_is_packed_whole(tmp_path):
    import json
    import xml.dom.minidom
    import zipfile

    from jarvis.control import install_vscode
    with zipfile.ZipFile(install_vscode.pack(tmp_path)) as z:
        names = set(z.namelist())
        m = json.loads(z.read("extension/package.json"))
        manifest = xml.dom.minidom.parseString(z.read("extension.vsixmanifest"))
    assert {"extension/" + m["main"].removeprefix("./"), "extension/text.js", "[Content_Types].xml"} <= names
    assert manifest.getElementsByTagName("Identity")[0].getAttribute("Version") == m["version"]


def test_a_pipe_of_another_program_gets_nothing():
    import threading
    from multiprocessing.connection import Listener
    name = r"\\.\pipe\jarvis-vscode-test-not-vs-code"
    got = []
    with Listener(name, "AF_PIPE") as fake:
        def serve():
            try:
                got.append(fake.accept().recv_bytes())
            except (OSError, EOFError):
                pass
        threading.Thread(target=serve, daemon=True).start()
        assert vscode.ask(name, {"do": "here"}, 2) == {"state": "elsewhere"}
    assert got == []
