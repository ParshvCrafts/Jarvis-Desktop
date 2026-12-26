"""Screen text: a fake UI Automation tree, no real windows."""
import threading

from desk_assistant.skills import screen


class Range:
    def __init__(self, text):
        self.text = text

    def GetText(self, n):  # noqa: N802  UIA's names
        return self.text[:n]


class TextPattern:
    def __init__(self, text, selection=""):
        self.DocumentRange = Range(text)
        self.sel = selection

    def GetSelection(self):  # noqa: N802
        return [Range(self.sel)] if self.sel else []

    def GetVisibleRanges(self):  # noqa: N802
        raise AssertionError("never called: 27.5 s on VS Code")


class Control:
    def __init__(self, kind, name="", text=None, selection="", password=False, children=()):
        self.ControlTypeName, self.Name, self.IsPassword = kind, name, password
        self.tp = TextPattern(text, selection) if text is not None else None
        self.children = list(children)

    def GetPattern(self, _id):  # noqa: N802
        return self.tp


class Auto:
    class PatternId:
        TextPattern = 10014

    def __init__(self, window, block=None):
        self.window, self.block = window, block

    def WalkControl(self, c, maxDepth=0):  # noqa: N802, N803
        def walk(node, depth):
            for ch in node.children:
                yield ch, depth
                yield from walk(ch, depth + 1)
        yield from walk(c, 1)

    def ControlFromHandle(self, hwnd):  # noqa: N802
        if self.block:
            self.block.wait(5)
        return self.window

    class UIAutomationInitializerInThread:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False


class Hands:
    def __init__(self, exe="chrome.exe"):
        self.exe = exe

    def wins(self):
        return [{"hwnd": 1, "exe": "pythonw.exe", "title": "Jarvis"}, {"hwnd": 2, "exe": self.exe, "title": "Page"}]

    def front_window(self):
        wins = [w for w in self.wins() if w["hwnd"] == 2]
        return wins, next(iter(wins), None)       # the assistant's own panel is skipped


def test_reads_the_document_and_selection_never_a_password_box():
    win = Control("WindowControl", children=[
        Control("EditControl", text="hunter2", password=True),
        Control("DocumentControl", text="Traceback (most recent call last):\n\n\n  KeyError: 'x'", selection="KeyError"),
    ])
    out = screen.Screen(Hands(), auto=Auto(win)).screen_text({})
    assert out["verified"] and out["app"] == "chrome.exe"
    assert out["text"] == "Traceback (most recent call last):\n KeyError: 'x'" and out["selection"] == "KeyError"
    assert "hunter2" not in str(out)


def test_a_long_terminal_keeps_its_end_and_a_page_keeps_both_ends():
    long = "start " + "x" * 9000 + " the error"
    term = Control("WindowControl", children=[Control("DocumentControl", text=long)])
    out = screen.Screen(Hands("WindowsTerminal.exe"), auto=Auto(term)).screen_text({})
    assert out["text"].endswith("the error") and "start" not in out["text"] and out["message"].endswith(", cut")
    page = screen.Screen(Hands(), auto=Auto(term)).screen_text({})
    assert page["text"].startswith("start") and page["text"].endswith("the error")
    assert len(page["text"]) <= screen.TEXT_MAX + 10


def test_an_app_without_documents_falls_back_to_control_names():
    win = Control("WindowControl", children=[
        Control("TextControl", "Inbox"), Control("TextControl", "Inbox"), Control("ButtonControl", "Send"),
        Control("EditControl", "secret", password=True), Control("PaneControl", "layout")])
    out = screen.Screen(Hands(), auto=Auto(win)).screen_text({})
    assert out["text"] == "Inbox\nSend"


def test_icon_glyphs_and_object_marks_are_dropped():
    assert screen.tidy(screen.OBJECT + "\nFile" + chr(0xEA9B) + "\n\n\nEdit") == "File \nEdit"


def test_a_window_that_never_answers_does_not_hold_the_job(monkeypatch):
    monkeypatch.setattr(screen, "READ_S", 0.3)
    gate = threading.Event()
    out = screen.Screen(Hands(), auto=Auto(Control("WindowControl"), block=gate)).screen_text({})
    gate.set()
    assert out["verified"] is False and "did not answer" in out["message"]


def test_an_empty_window_says_so():
    out = screen.Screen(Hands(), auto=Auto(Control("WindowControl"))).screen_text({})
    assert out["verified"] is False and "no readable text" in out["message"]


def test_obvious_secrets_are_hidden_before_the_text_leaves_the_computer():
    aws = "AK" + "IA" + "Q" * 16                      # built at run time: no key-shaped literal in the repo
    openai = "sk" + "-proj-" + "a1B2" * 8
    pem = "-----BEGIN " + "PRIVATE KEY-----" + chr(10) + "MIIE" + "x" * 40 + chr(10) + "-----END PRIVATE KEY-----"
    text = f"export AWS_KEY={aws}{chr(10)}API_KEY: {openai}{chr(10)}password = hunter22{chr(10)}{pem}{chr(10)}ok"
    out, n = screen.redact(text)
    assert aws not in out and openai not in out and "hunter22" not in out and "MIIE" not in out
    assert "API_KEY: [hidden]" in out and "password = [hidden]" in out and out.endswith("ok") and n == 4
    assert screen.redact("the password reset page") == ("the password reset page", 0)


def test_a_password_manager_is_never_read():
    win = Control("WindowControl", children=[Control("DocumentControl", text="vault entries")])
    for exe, title in (("KeePassXC.exe", "Passwords.kdbx"), ("chrome.exe", "Bitwarden Web Vault")):
        h = Hands(exe)
        h.wins = lambda e=exe, t=title: [{"hwnd": 2, "exe": e, "title": t}]
        out = screen.Screen(h, auto=Auto(win)).screen_text({})
        assert out["verified"] is False and "password manager" in out["message"] and "vault" not in str(out.get("text"))


def test_a_stuck_read_blocks_only_itself(monkeypatch):
    monkeypatch.setattr(screen, "READ_S", 0.2)
    gate = threading.Event()
    s = screen.Screen(Hands(), auto=Auto(Control("WindowControl"), block=gate))
    assert "did not answer" in s.screen_text({})["message"]
    assert "did not answer" in s.screen_text({})["message"]          # no second thread piled onto the hung app
    gate.set()


def test_any_failure_is_a_plain_refusal():
    class Broken(Hands):
        def wins(self):
            raise OSError("EnumWindows failed")
    out = screen.Screen(Broken(), auto=Auto(Control("WindowControl"))).screen_text({})
    assert out == {"ok": False, "error": "could not read the screen: OSError"}


# --- clipboard, on request only -------------------------------------------------------------------------
def clip_screen(text, private=False):
    return screen.Screen(None, clip=lambda: (text, private))


def test_clipboard_text_is_read_redacted_and_cut():
    out = clip_screen("KeyError: 'user_id'\napi_key = sk-abcdefghijklmnopqrstuvwxyz123456").clipboard_text({})
    assert out["verified"] and "KeyError" in out["text"] and "sk-abc" not in out["text"]
    long = clip_screen("word " * 2000).clipboard_text({})
    assert len(long["text"]) <= screen.CLIP_MAX + 10 and long["message"].endswith(", cut")


def test_clipboard_refuses_password_managers_and_password_like_tokens():
    assert "password manager" in clip_screen(None, private=True).clipboard_text({})["message"]
    for pw in ("Xk9#mPq2vL", "hunter2Hunter2", "c0rrect-H0rse"):
        assert clip_screen(pw).clipboard_text({})["verified"] is False, pw
    for fine in ("https://github.com/Owner/Repo/pull/12", "hello world", "lowercaseonlyword", "SELECT 1"):
        assert clip_screen(fine).clipboard_text({})["verified"] is True, fine


def test_clipboard_empty_or_broken():
    assert clip_screen("").clipboard_text({})["verified"] is False
    s = screen.Screen(None, clip=lambda: (_ for _ in ()).throw(OSError("busy")))
    assert s.clipboard_text({})["ok"] is False


def test_clipboard_hung_owner_and_more_secret_shapes(monkeypatch):
    monkeypatch.setattr(screen, "CLIP_S", 0.2)
    import threading as th
    gate = th.Event()
    s = screen.Screen(None, clip=lambda: gate.wait(5) and ("x", False))
    assert "not answering" in s.clipboard_text({})["error"]
    assert "busy" in s.clipboard_text({})["error"]                   # the stuck read still holds it
    gate.set()
    for secret in ("hunter2hunter", "a" * 8 + "0123456789abcdef", "ZXhhbXBsZXNlY3JldGtleXZhbHVlMTIzNDU2Nzg5MA=="):
        assert screen.password_like(secret), secret
