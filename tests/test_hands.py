import json
import os

from desk_assistant.skills import hands

APPS = {"Google Chrome": "shell:AppsFolder\\Chrome", "Visual Studio Code": "shell:AppsFolder\\Microsoft.VisualStudioCode",
        "Zoom Workplace": "shell:AppsFolder\\zoom", "Notepad": "shell:AppsFolder\\Notepad!App", "Word": "w",
        "WordPad": "wp"}


def test_match_app_by_nickname_name_prefix_words_and_spelling():
    assert hands.match_app("vs code", APPS)[0] == "Visual Studio Code"
    assert hands.match_app("Chrome", APPS)[0] == "Google Chrome"
    assert hands.match_app("zoom", APPS)[0] == "Zoom Workplace"
    assert hands.match_app("word", APPS)[0] == "Word"                     # exact beats WordPad
    assert hands.match_app("notpad", APPS)[0] == "Notepad"                # close spelling
    found, maybe = hands.match_app("spotify", APPS)
    assert found is None and isinstance(maybe, list)


def test_shells_and_installers_are_never_apps():
    for n in ("Windows PowerShell", "Command Prompt", "Terminal", "Uninstall Zoom", "Python 3.13 (64-bit)",
              "Registry Editor"):
        assert hands.NOT_APPS.search(n), n


def test_only_plain_web_links_open():
    assert hands.safe_url("https://www.youtube.com/watch?v=abc")
    for bad in ("file:///C:/Windows/system32/cmd.exe", "javascript:alert(1)", "ms-settings:", "https://u:p@x.com",
                "https://x.com/a b", "ftp://x.com", "https://", "x" * 2001, None, 5):
        assert hands.safe_url(bad) is None, bad


def page(*renderers):
    return "var ytInitialData = " + json.dumps({"contents": list(renderers)}, separators=(",", ":"), ensure_ascii=False) + ";"


def test_youtube_first_skips_shorts_and_unescapes_the_title():
    html = page({"reelItemRenderer": {"videoId": "SHORT000000"}},
                {"videoRenderer": {"videoId": "rFZHOHl-L8A", "thumbnail": {}, "title": {"runs": [
                    {"text": "lofi hip hop radio \U0001f4da \"beats\""}]}}})
    assert hands.youtube_first(html) == ("rFZHOHl-L8A", "lofi hip hop radio \U0001f4da \"beats\"")
    assert hands.youtube_first("<html>nothing</html>") is None


def test_media_titles_match_loosely():
    assert hands.same_media("lofi hip hop radio - beats to relax/study to", "lofi hip hop radio 📚 beats to relax/study to")
    assert not hands.same_media("Some podcast episode 12", "lofi hip hop radio beats")


class Fake:
    """A pretend laptop: windows appear after start(), media sessions report what plays."""

    def __init__(self, after_start=(), media=(), apps=APPS):
        self.wins, self.after, self.started, self.keys = [{"hwnd": 1, "title": "Inbox - Outlook", "exe": "olk.exe",
                                                          "rect": (0, 0, 10, 10)}], list(after_start), [], []
        self.media_now, self.t, self.fronted = list(media), 0.0, []
        self.h = hands.Hands(hands.Path("."), start=self.start, wins=lambda: list(self.wins), fg=lambda: 0,
                             keys=lambda vk, n=1: self.keys.append((vk, n)), media=lambda: list(self.media_now),
                             get=lambda url: page({"videoRenderer": {"videoId": "rFZHOHl-L8A", "title": {"runs": [
                                 {"text": "lofi hip hop radio"}]}}}), apps=lambda: dict(apps),
                             sleep=self.sleep, clock=lambda: self.t, front=self.fronted.append)

    def start(self, target):
        self.started.append(target)
        self.wins += self.after

    def sleep(self, s):
        self.t += s


def test_open_app_reports_the_window_that_appeared():
    f = Fake(after_start=[{"hwnd": 7, "title": "Welcome - Visual Studio Code", "exe": "code.exe", "rect": (0, 0, 9, 9)}])
    out = f.h.open_app({"app": "vs code"})
    assert out["verified"] and out["app"] == "Visual Studio Code" and f.started == [APPS["Visual Studio Code"]]


def test_open_app_is_honest_when_no_window_shows():
    f = Fake()
    out = f.h.open_app({"app": "zoom"})
    assert out["ok"] and out["verified"] is False and "no Zoom Workplace window" in out["message"]
    assert f.h.open_app({"app": "rm -rf /"})["ok"] is False
    assert "did you mean" in f.h.open_app({"app": "notpd"}).get("error", "did you mean")


def test_open_url_waits_for_a_real_page_title_in_a_browser():
    f = Fake(after_start=[{"hwnd": 9, "title": "Untitled - Google Chrome", "exe": "chrome.exe", "rect": (0, 0, 1, 1)}])
    assert f.h.open_url({"url": "https://example.com"})["verified"] is False   # never got past "Untitled"
    f = Fake(after_start=[{"hwnd": 9, "title": "Example Domain - Google Chrome", "exe": "chrome.exe", "rect": (0, 0, 1, 1)}])
    assert f.h.open_url({"url": "https://example.com"})["page"].startswith("Example Domain")
    assert f.h.open_url({"url": "file:///etc/passwd"})["ok"] is False


def test_youtube_playing_is_verified_by_the_media_session():
    yt = [{"hwnd": 5, "title": "lofi hip hop radio - YouTube - Google Chrome", "exe": "chrome.exe", "rect": (0, 0, 1, 1)}]
    f = Fake(after_start=yt, media=[{"app": "Chrome", "title": "lofi hip hop radio", "artist": "", "status": 4}])
    out = f.h.play_youtube({"query": "lofi"})
    assert out["playing"] and out["verified"] and not out["pressed_play"]
    assert f.fronted == [5]                     # brought forward: Chrome does not start a tab never on screen
    assert f.started == ["https://www.youtube.com/watch?v=rFZHOHl-L8A"]


def test_youtube_paused_gets_one_play_key_and_an_honest_receipt():
    yt = [{"hwnd": 5, "title": "lofi - YouTube - Google Chrome", "exe": "chrome.exe", "rect": (0, 0, 1, 1)}]
    f = Fake(after_start=yt, media=[{"app": "Chrome", "title": "lofi hip hop radio", "artist": "", "status": 5}])
    out = f.h.play_youtube({"query": "lofi"})
    assert out["pressed_play"] and out["playing"] is False and "does not report it playing (paused)" in out["message"]
    assert f.keys == [(hands.MEDIA_KEYS["play_pause"], 1)]


def test_media_keys_are_a_fixed_set_and_report_the_new_state():
    f = Fake(media=[{"app": "Spotify", "title": "Song A", "artist": "X", "status": 5}])
    out = f.h.media_key({"key": "play_pause"})
    assert out["state"] == "paused" and out["now"] == "Song A"
    assert f.h.media_key({"key": "volume_up", "times": 3})["message"] == "pressed volume up x3"
    assert f.keys[-1] == (hands.MEDIA_KEYS["volume_up"], 3)
    assert f.h.media_key({"key": "shutdown"})["ok"] is False
    assert f.h.media_key({"key": "volume_up", "times": 50})["ok"] is False


def test_his_apps_json_adds_and_denies(tmp_path):
    (tmp_path / "apps.json").write_text(json.dumps({"Obsidian": "C:/x/obsidian.exe", "deny": ["zoom workplace"]}))
    h = hands.Hands(tmp_path, apps=lambda: dict(APPS))
    apps = h.app_list()
    assert "Obsidian" in apps and "Zoom Workplace" not in apps and "deny" not in apps


def test_shells_are_blocked_by_what_they_launch_not_only_by_name():
    for name, target in (("Anaconda", "C:/x/cmd.exe"), ("My Tools", "Microsoft.WindowsTerminal_8wekyb3d8bbwe!App"),
                         ("Linux", "Microsoft.WSL"), ("Helper", "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"),
                         ("Anaconda Prompt", "Microsoft.AutoGenerated.{X}"), ("Fun", "C:/x/mshta.exe")):
        assert hands.blocked(name, target), (name, target)
    for name, target in (("Visual Studio Code", "Microsoft.VisualStudioCode"),
                         ("WhatsApp", "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"),
                         ("Notepad", "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"), ("Google Chrome", "Chrome")):
        assert not hands.blocked(name, target), name


def test_his_apps_json_cannot_add_a_shell(tmp_path):
    (tmp_path / "apps.json").write_text(json.dumps({"Helper": "C:/Windows/System32/cmd.exe", "deny": None}))
    assert "Helper" not in hands.Hands(tmp_path, apps=lambda: dict(APPS)).app_list()


def test_a_name_without_letters_opens_nothing():
    f = Fake()
    for bad in ("...", "()", " - "):
        assert f.h.open_app({"app": bad})["ok"] is False and f.started == []


def test_an_unrelated_tab_title_change_is_not_proof_the_page_opened():
    f = Fake()
    f.wins = [{"hwnd": 1, "title": "Inbox - Gmail - Google Chrome", "exe": "chrome.exe", "rect": (0, 0, 1, 1)}]

    def start(target):                       # the same window's title changes, but not to the new site
        f.started.append(target)
        f.wins = [{"hwnd": 1, "title": "(3) Inbox - Gmail - Google Chrome", "exe": "chrome.exe", "rect": (0, 0, 1, 1)}]
    f.h.start = start
    assert f.h.open_url({"url": "https://en.wikipedia.org/wiki/Jarvis"})["verified"] is False


def test_a_youtube_link_through_open_url_is_played_and_verified_and_search_pages_are_refused():
    yt = [{"hwnd": 5, "title": "(3) lofi hip hop radio - YouTube - Google Chrome", "exe": "chrome.exe", "rect": (0, 0, 1, 1)}]
    f = Fake(after_start=yt, media=[{"app": "Chrome", "title": "lofi hip hop radio", "artist": "", "status": 5}])
    out = f.h.open_url({"url": "https://www.youtube.com/watch?v=jfKfPfyJRdk"})
    assert out["pressed_play"] and out["video"] == "lofi hip hop radio"      # (once: the link opened but never played)
    out = f.h.open_url({"url": "https://www.youtube.com/results?search_query=lofi"})
    assert out["ok"] is False and "play_youtube" in out["error"]


def test_a_dead_youtube_link_falls_back_to_the_top_result_for_its_title():
    f = Fake(after_start=[{"hwnd": 5, "title": "lofi hip hop radio - YouTube - Google Chrome", "exe": "chrome.exe",
                           "rect": (0, 0, 1, 1)}])
    calls = []

    def start(target):                       # the dead link opens but never plays; the search result does
        calls.append(target)
        f.wins = list(f.after)
        if "rFZHOHl-L8A" in target:
            f.media_now = [{"app": "Chrome", "title": "lofi hip hop radio", "artist": "", "status": 4}]
    f.h.start = start
    out = f.h.open_url({"url": "https://www.youtube.com/watch?v=jfKfPfyJRdk"})
    assert out["playing"] and "did not play" in out["message"] and calls[-1].endswith("rFZHOHl-L8A")


def test_pause_never_starts_something_and_play_never_toggles_a_playing_video_off():
    f = Fake(media=[{"app": "Chrome", "title": "Old video", "artist": "", "status": 5}])
    out = f.h.media_key({"key": "pause"})
    assert out["message"] == "nothing is playing" and f.keys == []          # (once: "pause it" resumed it)
    f = Fake(media=[{"app": "Chrome", "title": "lofi radio", "artist": "", "status": 4}])
    assert "already playing" in f.h.media_key({"key": "play"})["message"] and f.keys == []
    f.h.keys = lambda vk, n=1: f.media_now.__setitem__(0, {**f.media_now[0], "status": 5})
    assert f.h.media_key({"key": "pause"})["state"] == "paused"


def test_a_media_key_is_verified_only_when_the_player_changed():
    f = Fake(media=[{"app": "Spotify", "title": "Song A", "artist": "X", "status": 4}])
    unchanged = f.h.media_key({"key": "play_pause"})
    assert unchanged["verified"] is False and "no change seen" in unchanged["message"]
    f.h.keys = lambda vk, n=1: f.media_now.__setitem__(0, {**f.media_now[0], "status": 5})
    changed = f.h.media_key({"key": "play_pause"})
    assert changed["verified"] and changed["state"] == "paused"


def test_active_window_skips_jarvis_panel_and_lists_the_rest_top_first():
    wins = [{"hwnd": 1, "pid": os.getpid(), "title": "Jarvis", "exe": "pythonw.exe"},
            {"hwnd": 2, "title": "notes.md - Visual Studio Code", "exe": "Code.exe"},
            {"hwnd": 3, "title": "Inbox (3) - Gmail - Google Chrome", "exe": "chrome.exe"},
            {"hwnd": 4, "title": "Spotify", "exe": "Spotify.exe", "min": True}]
    h = hands.Hands(hands.Path("."), wins=lambda: wins, fg=lambda: 1)
    out = h.active_window({})
    assert out["app"] == "Code.exe" and "Visual Studio Code" in out["window"]
    assert "Gmail" in out["message"] and "Spotify" not in out["message"] and "Jarvis" not in out["message"]
    assert hands.Hands(hands.Path("."), wins=lambda: wins, fg=lambda: 3).active_window({})["app"] == "chrome.exe"
    assert hands.Hands(hands.Path("."), wins=lambda: wins[:1], fg=lambda: 1).active_window({})["verified"] is False
