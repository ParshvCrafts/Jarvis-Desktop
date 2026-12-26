"""General browsing. Pure gate tests, then the real code path in headless Chromium against a
small local site (nothing appears on the screen)."""
import http.server
import re
import threading
import urllib.parse

import pytest

from desk_assistant.skills import browse
from desk_assistant.skills.browser import BrowserThread

INPUT = {"tag": "input", "type": "text", "role": "", "hints": "q Search", "autocomplete": "", "editable": False,
         "form": "get"}


def test_only_search_fields_take_typing():
    assert browse.search_like(INPUT) is None
    assert browse.search_like({**INPUT, "tag": "textarea", "role": "combobox", "hints": "q"}) is None   # Google
    assert browse.search_like({**INPUT, "form": None, "hints": "search_query"}) is None
    refused = [{**INPUT, "type": "password"}, {**INPUT, "hints": "email Email address"},
               {**INPUT, "hints": "otp Enter the code"}, {**INPUT, "autocomplete": "cc-number"},
               {**INPUT, "form": "post"}, {**INPUT, "tag": "textarea", "hints": "comment"},
               {**INPUT, "tag": "div", "editable": True, "hints": "Message"},
               {**INPUT, "form": None, "hints": "name"}, {**INPUT, "hints": "username Search"}]
    for info in refused:
        assert browse.search_like(info), info


def test_clicks_that_send_buy_or_submit_are_refused_and_links_are_not():
    link = {"tag": "a", "type": "", "role": "", "name": "Hans Zimmer - Interstellar", "raw": "/watch?v=1",
            "href": "https://www.youtube.com/watch?v=1", "form": None, "download": False, "arole": ""}
    assert browse.judge_click(link) is None
    assert browse.judge_click({**link, "name": "Save 20% on headphones"}) is None   # a link title may say anything
    for bad in [{**link, "name": "Sign out", "raw": "/x", "href": "https://www.youtube.com/x"},
                {**link, "raw": "/logout", "href": "https://www.youtube.com/logout"}, {**link, "download": True},
                {**link, "raw": "javascript:void(0)", "href": "javascript:void(0)", "name": "Go"},
                {**link, "raw": "#", "href": "https://www.youtube.com/#", "name": "Send"},
                {**link, "arole": "button", "name": "Buy now"},
                {"tag": "button", "type": "", "role": "", "name": "Search", "href": None, "form": "post"},
                {"tag": "div", "type": "", "role": "button", "name": "Place your order", "href": None, "form": None},
                {"tag": "button", "type": "", "role": "", "name": "Accept all", "href": None, "form": None},
                {"tag": "input", "type": "file", "role": "", "name": "", "href": None, "form": None}]:
        assert browse.judge_click(bad), bad
    assert browse.judge_click({"tag": "button", "type": "submit", "role": "", "name": "Search", "href": None,
                               "form": "get"}) is None
    assert browse.judge_click({"tag": "button", "type": "", "role": "", "name": "Reject all", "href": None,
                               "form": None}) is None


def test_action_shapes_and_urls():
    assert browse.check_action({"action": "click", "ref": "e12"}) is None
    assert browse.check_action({"action": "type", "ref": "e3", "text": "lofi"}) is None
    for bad in [{"action": "click", "ref": "#x"}, {"action": "type", "ref": "e3", "text": "a\nb"},
                {"action": "type", "ref": "e3", "text": "x" * 201}, {"action": "press", "key": "Control+A"},
                {"action": "eval"}, {"action": "goto", "url": "file:///C:/x"},
                {"action": "goto", "url": "https://user@evil.com/"},
                {"action": "goto", "url": "https://www.amazon.com/gp/buy/spc/handlers/display.html"}]:
        assert browse.check_action(bad), bad


def test_compact_drops_noise_and_caps_the_size():
    snap = ('- generic [ref=e1]:\n  - link "A" [ref=e2] [cursor=pointer]:\n    - /url: https://x.example/a\n'
            '  - paragraph [ref=e3]: ' + "word " * 200 + "\n")
    out = browse.compact(snap)
    assert "/url" not in out and "cursor" not in out and "generic" not in out and 'link "A" [ref=e2]' in out
    assert len(out.splitlines()[-1]) < 200
    big = browse.compact("\n".join(f'- link "n{i}" [ref=e{i}]' for i in range(3000)), limit=500)
    assert len(big) < 600 and big.endswith("use find to see a part]")


# --- the real code path ------------------------------------------------------------------------------------------
PAGES = {
    "/": """<title>Home</title><h1>Test shop</h1>
      <form action="/r" method="get"><input name="q" aria-label="Search"><button>Search</button></form>
      <form action="/c" method="post"><textarea aria-label="Comment"></textarea><button>Post comment</button></form>
      <div role="button" onclick="document.title='deleted'">Delete account</div>
      <a href="/logout">Sign out</a> <a href="/f.txt" download>Get file</a> <a href="/login">Your account</a>
      <a href="/r?q=tab" target="_blank">Open in new tab</a>
      <button aria-label="Learn more">Buy now</button>
      <form action="/r" method="get"><input name="q2" aria-label="Find"><button formmethod="post">Go</button></form>
      <form id="pf" action="/c" method="post"><input type=submit id="hs" style="display:none"></form>
      <label for="hs">Show more</label>
      <div onclick="document.getElementById('pf').submit()">More details</div>
      <a role="button" href="/account/sign-out">Menu</a>
      <script>document.cookie = "seen=1; path=/";</script>""",
    "/long": "<title>Long</title>" + "".join(f"<p><a href='/r?q={i}'>item {i}</a></p>" for i in range(1500))
             + "<p>pairwise was added in 3.10</p>",
    "/r": "<title>Results</title><p>Results for {q}</p>",
    "/login": "<title>Sign in</title><input type=password aria-label=Password>",
    "/logout": "<title>Signed out</title>", "/f.txt": "file",
}


class Site(http.server.BaseHTTPRequestHandler):
    hits: list = []

    def do_GET(self):  # noqa: N802
        u = urllib.parse.urlsplit(self.path)
        Site.hits.append(u.path)
        q = urllib.parse.parse_qs(u.query).get("q", [""])[0]
        body = PAGES.get(u.path, "<title>404</title>").replace("{q}", q).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain" if u.path == "/f.txt" else "text/html")
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def site():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    srv.handle_error = lambda *a: None                                       # a tab closed mid-request
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture(scope="module")
def b():
    pytest.importorskip("playwright")
    box = {}

    def launch():                                                            # on the browser thread
        from playwright.sync_api import sync_playwright
        box["pw"] = sync_playwright().start()
        box["br"] = box["pw"].chromium.launch(channel="chrome", headless=True)
        return box["br"]
    web = BrowserThread(input_tick=lambda: 0, foreground=lambda: 0)
    yield browse.Browse(web, launcher=launch, allow_private=True)            # the test site is on 127.0.0.1
    web.call(lambda: (box["br"].close(), box["pw"].stop(), {})[-1], 20)


def ref(view, pattern):
    return re.search(pattern + r" \[ref=((?:f\d+)?e\d+)\]", view).group(1)


def test_search_end_to_end_and_every_refusal_on_a_real_page(b, site):
    v = b.open(site + "/")
    assert v["ok"] and v["title"] == "Home" and 'textbox "Search"' in v["view"], v
    s = v["session"]
    v = b.act({"session": s, "action": "type", "ref": ref(v["view"], 'textbox "Search"'), "text": "lofi"})
    assert "blocked" not in v and "typed 'lofi'" in v["did"]
    v = b.act({"session": s, "action": "press", "key": "Enter"})
    assert "q=lofi" in v["url"] and "Results for lofi" in v["view"], v
    v = b.act({"session": s, "action": "back"})
    assert v["title"] == "Home"
    for pattern, kind in [('textbox "Comment"', "type"), ('button "Post comment"', "click"),
                          ('button "Delete account"', "click"), ('link "Sign out"', "click"),
                          ('link "Get file"', "click")]:
        a = {"session": s, "action": kind, "ref": ref(v["view"], pattern)}
        if kind == "type":
            a["text"] = "hello"
        v = b.act(a)
        assert v.get("blocked") and v["title"] == "Home", (pattern, v)
    assert "/c" not in Site.hits and "/logout" not in Site.hits and "/f.txt" not in Site.hits
    v = b.act({"session": s, "action": "click", "ref": ref(v["view"], 'textbox "Comment"')})   # focus it
    v = b.act({"session": s, "action": "press", "key": "Enter"})
    assert v.get("blocked") and "/c" not in Site.hits                        # Enter outside a search field
    v = b.act({"session": s, "action": "click", "ref": ref(v["view"], 'link "Open in new tab"')})
    assert "new tab" in v["did"] and "Results for tab" in v["view"]


def test_a_sign_in_page_hands_over_and_old_sessions_are_refused(b, site):
    v = b.open(site + "/")
    old = v["session"]
    v = b.act({"session": old, "action": "click", "ref": ref(v["view"], 'link "Your account"')})
    assert v.get("needs_you") and "sign-in" in v["message"], v
    v2 = b.open(site + "/")
    assert v2["session"] != old
    assert "over" in b.act({"session": old, "action": "scroll", "direction": "down"})["error"]
    b.halt()                                                                  # the panel's Stop button
    assert "over" in b.act({"session": v2["session"], "action": "scroll", "direction": "down"})["error"]
    assert b.open("file:///C:/Windows/win.ini")["ok"] is False


def test_private_hosts_and_acting_addresses_are_refused():
    for host in ("localhost", "127.0.0.1", "127.1", "0x7f.0.0.1", "2130706433", "10.0.0.5", "192.168.1.2",
                 "100.101.102.103", "169.254.1.1", "[::1]", "box.tail1234.ts.net", "printer.local"):
        assert browse.url_problem(f"http://{host}:8118/") == "that is a private or local address", host
    assert browse.url_problem("https://en.wikipedia.org/wiki/Coffee") is None
    for url in ("https://www.amazon.com/gp/flex/sign-out.html", "https://www.amazon.com/gp/aws/cart/add.html?ASIN.1=X",
                "https://x.com/%2564elete?id=1", "https://shop.example/logout", "javascript:alert(1)",
                "java\tscript:alert(1)"):
        assert browse.url_problem(url), url


def test_known_bypasses_are_closed_in_the_pure_gate():
    base = {"tag": "a", "type": "", "role": "", "name": "Menu", "form": None, "download": False, "overrides": False}
    assert browse.judge_click({**base, "arole": "button", "href": "https://www.amazon.com/gp/flex/sign-out.html",
                               "raw": "/gp/flex/sign-out.html"})                          # role=button link
    assert browse.judge_click({"tag": "label", "type": "", "role": "", "name": "Show more", "href": None,
                               "form": "post"})                                          # label of a POST submit
    assert browse.judge_click({"tag": "button", "type": "", "role": "", "name": "Go", "href": None,
                               "form": "get", "overrides": True})
    assert browse.search_like({**INPUT, "overrides": True})                             # formmethod=post button
    assert browse.search_like({**INPUT, "action": "http://127.0.0.1:8100/"})            # form to a private host
    assert browse.check_action({"action": "find", "text": "pairwise"}) is None


def test_the_real_page_cannot_fool_the_gate_and_posts_never_leave(b, site):
    v = b.open(site + "/")
    s = v["session"]
    for pattern in ('button "Learn more"', 'button "Go"', 'button "Menu"'):    # (the label has no ref: pure test)
        v = b.act({"session": s, "action": "click", "ref": ref(v["view"], r"[^\n]*" + re.escape(pattern))})
        assert v.get("blocked") and v["title"] == "Home", (pattern, v)
    v = b.act({"session": s, "action": "type", "ref": ref(v["view"], 'textbox "Find"'), "text": "x"})
    assert v.get("blocked"), v                                              # its form has a POST override
    before = b.posts_refused
    v = b.act({"session": s, "action": "click", "ref": re.search(r"\[ref=((?:f\d+)?e\d+)\]: More details", v["view"]).group(1)})
    assert b.posts_refused == before + 1 and "/c" not in Site.hits          # JS form.submit(): stopped at the network


def test_find_shows_the_cut_part_and_each_task_starts_without_cookies(b, site):
    v = b.open(site + "/long")
    assert "pairwise" not in v["view"] and "use find" in v["view"]
    v = b.act({"session": v["session"], "action": "find", "text": "pairwise"})
    assert "pairwise was added in 3.10" in v["view"] and "mention" in v["did"]
    v = b.act({"session": v["session"], "action": "find", "text": "zebra"})
    assert "nothing on this page mentions" in v["blocked"]
    b.open(site + "/")                                      # sets a cookie
    assert b.web.call(lambda: {"c": b.ctx.cookies()}, 10)["c"]
    b.open(site + "/r")
    assert b.web.call(lambda: {"c": b.ctx.cookies()}, 10)["c"] == []          # a fresh context: none carried over
