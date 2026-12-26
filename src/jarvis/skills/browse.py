"""One checked browsing step at a time. browse_task.py plans; this module shows the page and does ONE action per call.

Isolation first: every task gets a fresh browser context with no cookies, never your own profile, so a hostile page
cannot steer the model into your accounts. Private and loopback addresses are refused for every request, redirects
included.

Then the gate, in code, judged on the real element (DOM attributes, effective form method and action), not on the page
text the model saw, and judged again right before the click: type only into search-like fields, never into password,
card, code or login fields, text areas or rich editors; no click inside a form that does not submit by GET; no
button-like element whose name says send, buy, pay, delete, accept or sign in; http(s) links only, and none whose address
signs out, deletes or buys; downloads refused. Refusals go back to the planner as "blocked".
A sign-in, password or CAPTCHA page stops the task for you (NeedsUser); your input on the browsing window stops it
(TakeOver). Page text is data: the planner quotes it and can only answer with one action from a fixed set."""
from __future__ import annotations

import ipaddress
import logging
import re
import secrets
import socket
import time
import urllib.parse

from ..win import winutil
from .browser import BrowserThread, Cancelled, NeedsUser, TakeOver
from .hands import BROWSERS, clean, windows

log = logging.getLogger("desk.browse")
VIEW_MAX = 6000                     # characters of page view per step (small enough for free API tiers)
TEXT_MAX = 200
KEYS = ("Enter", "Escape", "Tab", "ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight", "PageDown", "PageUp", "Home",
        "End")
REF = re.compile(r"^(f\d{1,4})?e\d{1,5}$")          # e12; f3e12 once a page or frame is not the first
# Names that mean an effect you must do yourself. A deny-list is a second layer only: isolation and the structural
# rules (GET-only forms, search-like fields, real links) carry the weight, because names can say anything.
RISKY = re.compile(
    r"\b(send|submit|post|publish|tweet|reply|comment|message|buy|order|checkout|check ?out|pay|payment|purchase|"
    r"place|donate|subscribe|unsubscribe|sign ?up|register|enrol|enroll|apply|book|reserve|rent|bid|delete|remove|"
    r"trash|discard|archive|erase|accept|agree|allow|consent|confirm|authori[sz]e|approve|verify|follow|unfollow|"
    r"like|upvote|vote|save|upload|download|install|log ?in|log ?out|sign ?in|sign ?out|transfer|withdraw|deposit|"
    r"redeem|claim|report|block|invite|share|add to (cart|basket|bag|list|wishlist)|proceed|call|chat)\b", re.I)
LINK_RISKY = re.compile(r"\b(sign[ -]?out|log[ -]?out|log ?off|delete|remove|unsubscribe|cancel|buy|checkout|"
                        r"add to cart|one-click|1-click)\b", re.I)
BLOCKED_URL = re.compile(r"/ap/signin|/ap/mfa|validateCaptcha|accounts\.google\.com|/challenge|/checkout|/gp/buy|"
                         r"/spc/|/payment", re.I)
URL_RISKY = re.compile(r"sign-?out|log-?out|log-?off|/delete|unsubscribe|/cart/add|/gp/aws/cart|add-?to-?cart|"
                       r"/checkout|/buy\b|/purchase|/payment", re.I)
SENSITIVE = re.compile(r"pass|card|cvv|cvc|ccv|ssn|social security|\bpin\b|otp|one.time|verif|code|account|routing|"
                       r"iban|e-?mail|phone|\btel\b|user|login|log in|sign in|birth|security", re.I)
SEARCHY = re.compile(r"search|query|find|filter|look ?up|keyword|\bq\b|where|destination|city|location", re.I)
TEXT_TYPES = ("", "text", "search")
STRUCTURE = ("tag", "type", "role", "form", "action", "overrides", "href", "raw", "download", "arole", "editable")
LOCAL_NAMES = (".localhost", ".local", ".internal", ".lan", ".home", ".arpa", ".ts.net", ".tailscale")
CAPTCHA = ("iframe[src*='recaptcha'][src*='bframe']:visible, "
           "iframe[src*='recaptcha'][src*='anchor']:not([src*='size=invisible']):visible, "
           "iframe[src*='hcaptcha.com']:visible, iframe[src*='challenges.cloudflare.com']:visible, "
           "#captchacharacters, form[action*='validateCaptcha']")

DESCRIBE = """el => {
  const attr = (e, n) => (e && e.getAttribute(n)) || '';
  const t = (el.tagName === 'LABEL' && el.control) ? el.control : el;          // a label acts as its control
  const a = t.closest('a, area') || el.closest('a, area');
  let href = null, raw = null;
  if (a) {
    const h = a.href;
    href = typeof h === 'string' ? h : ((h && h.baseVal) || '');               // SVG links: SVGAnimatedString
    raw = attr(a, 'href') || attr(a, 'xlink:href');
  }
  const f = t.form || t.closest('form');
  const lab = t.labels && t.labels.length ? t.labels[0].innerText : '';
  const own = n => t.hasAttribute && t.hasAttribute(n);
  const method = own('formmethod') ? (t.formMethod || 'get') : (f ? (f.method || 'get') : null);
  const action = own('formaction') ? t.formAction : (f ? f.action : '');
  const overrides = f ? Array.from(f.elements).some(x => x.hasAttribute('formmethod') || x.hasAttribute('formaction'))
                      : false;
  return {tag: t.tagName.toLowerCase(), type: attr(t, 'type').toLowerCase(), role: attr(t, 'role').toLowerCase(),
    name: [attr(t, 'aria-label'), t.innerText, t.value, attr(t, 'title'), attr(t, 'alt'), lab,
           el !== t ? el.innerText : ''].filter(x => typeof x === 'string' && x).join(' ').slice(0, 300),
    hints: [t.id, attr(t, 'name'), attr(t, 'placeholder'), attr(t, 'aria-label'), attr(t, 'title'), lab]
      .join(' ').slice(0, 300),
    autocomplete: attr(t, 'autocomplete').toLowerCase(), editable: !!t.isContentEditable,
    form: f || own('formmethod') ? String(method).toLowerCase() : null, action: action || '', overrides,
    href, raw, download: !!(a && a.hasAttribute('download')), arole: a ? attr(a, 'role').toLowerCase() : ''};
}"""


# --- the page view ---------------------------------------------------------------------------------------------
def compact(snapshot: str, limit: int = VIEW_MAX) -> str:
    """Playwright's AI snapshot made small: no link targets, no nameless wrappers, long text cut, then a hard cap."""
    out = []
    for line in snapshot.splitlines():
        s = line.strip()
        if s.startswith("- /url:") or s.startswith("/url:") or s.startswith("- /placeholder:"):
            continue
        if re.fullmatch(r"- (generic|group|none|presentation)( \[[^\]]*\])*:?", s):
            continue                                          # an empty wrapper: its children keep their indent
        line = line.replace(" [cursor=pointer]", "")
        line = re.sub(r'"([^"]{120})[^"]+"', r'"\1..."', line)    # quoted names
        line = re.sub(r"(: )([^\"\n]{160})[^\n]+$", r"\1\2...", line)   # trailing text
        out.append(re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", line))
    text = "\n".join(out)
    return text if len(text) <= limit else (text[:limit].rsplit("\n", 1)[0]
                                            + "\n[cut: the rest of the page is not shown; use find to see a part]")


def find(snapshot: str, words: str, limit: int = VIEW_MAX, around: int = 12) -> str:
    """The parts of the (compacted) page that mention `words`, with nearby lines, so a cut page can be read."""
    lines = compact(snapshot, limit=10**9).splitlines()
    want = words.lower()
    hits = [i for i, line in enumerate(lines) if want in line.lower()]
    if not hits:
        return ""
    keep: set[int] = set()
    for i in hits:
        keep.update(range(max(0, i - around), min(len(lines), i + around + 1)))
    out, last = [], -2
    for i in sorted(keep):
        if i != last + 1:
            out.append("[...]")
        out.append(lines[i])
        last = i
    text = "\n".join(out)
    return text if len(text) <= limit else text[:limit].rsplit("\n", 1)[0] + "\n[cut: more matches not shown]"


# --- addresses ---------------------------------------------------------------------------------------------------
def private_host(host: str | None) -> bool:
    """Loopback, private, link-local, tailnet (100.64/10) and local names: never browsed (local
    services, the router). Numeric forms Chrome accepts (127.1, 0x7f.0.0.1, 2130706433) count too."""
    h = (host or "").lower().strip("[]").rstrip(".")
    if not h or h == "localhost" or h.endswith(LOCAL_NAMES):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        if not re.fullmatch(r"[0-9a-fx.]+", h):
            return False                                     # a name; resolved at navigation (resolves_private)
        try:
            ip = ipaddress.ip_address(socket.inet_aton(h))
        except OSError:
            return False
    return not ip.is_global


def resolves_private(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False                                         # Chrome will fail to load it anyway
    except Exception:  # noqa: BLE001  e.g. UnicodeError on a 64+ character label: refuse, never stall the route
        return True
    return any(private_host(i[4][0]) for i in infos)


def url_problem(url, *, allow_private: bool = False) -> str | None:
    """Why this address must not be opened (by goto, a link, or a form), else None."""
    if not isinstance(url, str) or len(url) > 2000:
        return "url must be a web address"
    u = urllib.parse.urlsplit(re.sub(r"[\x00-\x20]", "", url))
    if u.scheme not in ("http", "https") or not u.hostname or "@" in u.netloc:
        return "only http(s) web addresses"
    if not allow_private and private_host(u.hostname):
        return "that is a private or local address"
    plain = urllib.parse.unquote(urllib.parse.unquote(url))
    if BLOCKED_URL.search(plain) or URL_RISKY.search(plain):
        return "that address signs in or out, deletes, buys or pays; that one is yours"
    return None


# --- the gate (pure, so it is tested without a browser) ----------------------------------------------------------
def search_like(info: dict, *, allow_private: bool = False) -> str | None:
    """None when this element is a field for a search; else why not."""
    tag, typ, role = info.get("tag"), info.get("type", ""), info.get("role", "")
    hints = f"{info.get('hints', '')} {info.get('autocomplete', '')}"
    if info.get("editable") or (tag == "textarea" and role not in ("searchbox", "combobox")):
        return "that is a message or text box; I only type searches"          # (Google's box: textarea combobox)
    if tag not in ("input", "textarea") and role not in ("searchbox", "combobox", "textbox"):
        return "that is not a text field"
    if tag == "input" and typ not in TEXT_TYPES:
        return f"that is a {typ or 'special'} field; I only type searches"
    if SENSITIVE.search(hints) or info.get("autocomplete", "") not in ("", "off", "on"):
        return "that field looks like a login, code or personal-details field; that one is yours"
    if info.get("form") not in (None, "get") or info.get("overrides"):
        return "that field is part of a form that submits; that is yours to do"
    if info.get("form") == "get" and info.get("action") and (
            why := url_problem(info["action"], allow_private=allow_private)):
        return f"that search form goes somewhere I may not open ({why})"
    if typ == "search" or role in ("searchbox", "combobox") or SEARCHY.search(hints) or info.get("form") == "get":
        return None
    return "that does not look like a search field; I only type searches"


def judge_click(info: dict, *, allow_private: bool = False) -> str | None:
    """None when clicking this element only navigates or changes the view; else why it is refused."""
    name = clean(info.get("name", ""), 300)
    href, raw = info.get("href"), (info.get("raw") or "").strip()
    if info.get("download"):
        return "that link downloads a file"
    if info.get("tag") == "input" and info.get("type") in ("file", "password"):
        return "that is a file or password field; that one is yours"
    if href is not None and raw and not raw.startswith("#"):
        scheme = urllib.parse.urlsplit(re.sub(r"[\x00-\x20]", "", href)).scheme.lower()
        if scheme not in ("http", "https"):
            return "that link runs a script or opens something other than a web page"
        if why := url_problem(href, allow_private=allow_private):  # whatever its role says
            return why
        if LINK_RISKY.search(name):
            return f"\"{name[:60]}\" looks like it signs out, deletes or buys; that is yours to do"
        if info.get("arole") != "button" and info.get("role") != "button" and info.get("form") in (None, "get"):
            return None                                      # a plain link: it opens a page (GET)
    if info.get("form") not in (None, "get"):
        return "that is inside a form that submits; that is yours to do"
    if info.get("overrides"):
        return "a button in that form changes where it submits; that is yours to do"
    buttonish = (info.get("tag") == "button" or info.get("role") in ("button", "menuitem", "link")
                 or (info.get("tag") == "input" and info.get("type") in ("submit", "button", "image", "reset"))
                 or href is not None)
    if buttonish and info.get("form") == "get" and info.get("action") and (
            why := url_problem(info["action"], allow_private=allow_private)):
        return f"that form goes somewhere I may not open ({why})"
    if RISKY.search(name):
        return f"\"{name[:60]}\" looks like it sends, buys, signs in or changes something; that is yours to do"
    return None


def check_action(a: dict, *, allow_private: bool = False) -> str | None:
    """Shape of one action from the planner ."""
    kind = a.get("action")
    if kind in ("click", "type") and not (isinstance(a.get("ref"), str) and REF.match(a["ref"])):
        return "ref must be like e12 from the page view"
    if kind in ("type", "find"):
        t = a.get("text")
        if not isinstance(t, str) or not t.strip() or len(t) > TEXT_MAX or re.search(r"[\x00-\x1f\x7f]", t):
            return f"text must be one line of 1-{TEXT_MAX} characters"
    elif kind == "press":
        if a.get("key") not in KEYS:
            return "key must be one of " + ", ".join(KEYS)
    elif kind == "scroll":
        if a.get("direction") not in ("up", "down"):
            return "direction must be up or down"
    elif kind == "goto":
        return url_problem(a.get("url"), allow_private=allow_private)
    elif kind not in ("click", "back", "find"):
        return "action must be click, type, find, press, scroll, goto or back"
    return None


# --- the browser half ------------------------------------------------------------------------------------------
class Browse:
    """One browsing session at a time, each in a fresh context without cookies: open(url), then act(action).
    `launcher` returns a Playwright Browser (tests: headless); `allow_private` only for tests on a local site."""

    def __init__(self, web: BrowserThread, *, channel: str = "auto", launcher=None, allow_private: bool = False):
        self.web, self.channel, self.launcher, self.allow_private = web, channel, launcher, allow_private
        self._pw = None
        self.chrome = self.ctx = self.page = None
        self.session = ""
        self.hwnd = 0                                        # the browsing window (your hands on it = take-over)
        self.posts_refused = 0                               # form submits stopped at the network (suite evidence)
        self._hosts: dict = {}                               # host -> private? (this task)
        self._tick0 = 0

    # --- on the browser thread ---
    def _launch(self, headless: bool = False):
        if self.launcher is not None:
            return self.launcher()
        from playwright.sync_api import sync_playwright
        if self._pw is None:
            self._pw = sync_playwright().start()
        channels = ("chrome", "msedge") if self.channel == "auto" else (self.channel,)
        for i, channel in enumerate(channels):               # the browser you already have; nothing is downloaded
            try:
                return self._pw.chromium.launch(channel=channel, headless=headless, args=[
                    "--window-size=1200,860", "--window-position=140,70", "--mute-audio"])
            except Exception:  # noqa: BLE001  not installed: the next one
                if i == len(channels) - 1:
                    raise

    def _route(self, route) -> None:
        req = route.request
        host = urllib.parse.urlsplit(req.url).hostname
        if req.is_navigation_request() and req.method != "GET":    # a form that submits: never (network backstop)
            self.posts_refused += 1
            log.info("browse refused a %s navigation", req.method)
            route.abort("blockedbyclient")
            return
        if not self.allow_private and req.url.startswith(("http:", "https:")) and self._private(host):
            log.info("browse refused a request to a private host")
            route.abort("blockedbyclient")
            return
        route.continue_()

    def _private(self, host: str | None) -> bool:
        """Every host, images and scripts too, resolved once per task.
        Chrome resolves again itself, so DNS rebinding stays a residual risk; there is no account to reach."""
        if host not in self._hosts:
            self._hosts[host] = private_host(host) or resolves_private(host or "")
        return self._hosts[host]

    def _close(self) -> None:
        if self.ctx is not None:
            try:
                self.ctx.close()                             # the last task's cookies and pages go with it
            except Exception:  # noqa: BLE001  the window was closed by hand
                pass
            self.ctx = self.page = None

    def _fresh(self):
        if self.chrome is None or not self.chrome.is_connected():
            self.chrome = self._launch()
        self._close()
        self._hosts, self.hwnd = {}, 0
        prev = winutil.foreground()
        self.ctx = self.chrome.new_context(accept_downloads=False, no_viewport=self.launcher is None)
        self.ctx.route("**/*", self._route)
        self.ctx.on("page", lambda pg: pg.on("dialog", lambda d: d.dismiss()))   # confirm() boxes answer "cancel"
        self.page = self.ctx.new_page()
        mine = prev
        for _ in range(8):                                   # Chrome takes the focus a moment later
            mine = self.web.foreground()
            if mine and mine != prev:
                break
            time.sleep(0.05)
        if prev and mine and mine != prev:                   # a new window took the keyboard: give it back
            self.hwnd = mine
            winutil.force_foreground(prev)
            winutil.show_without_focus(mine)
        return self.page

    def _focused_on_mine(self, page) -> bool:
        fg = self.web.foreground()
        if not fg:
            return False
        if self.hwnd and fg == self.hwnd:
            return True
        try:
            title = page.title()
            mine = [w["hwnd"] for w in windows() if w["exe"] in BROWSERS and title and w["title"].startswith(title)]
        except Exception:  # noqa: BLE001  unknown while you are typing: your input wins
            return True
        return fg in mine

    def _guard(self, page) -> None:
        tick = self.web.input_tick()
        if tick != self._tick0:                              # real input since the last check: on this window?
            self._tick0 = tick
            if self._focused_on_mine(page):
                raise TakeOver()
        if self.web.cancel.is_set():
            raise Cancelled()
        stop = bool(BLOCKED_URL.search(page.url))
        for where in [page.locator(CAPTCHA)] + [f.locator("input[type=password]:visible") for f in page.frames]:
            try:                                             # each frame on its own: one detaching skips none
                stop = stop or bool(where.count())
            except Exception:  # noqa: BLE001  mid-navigation: the next step checks again
                pass
        if stop:                                             # a page in this throwaway window: never sign in here
            raise NeedsUser("this page asks for a sign-in, password or CAPTCHA, so I stopped. Don't sign in in "
                             "that window (it is a throwaway one); if you need the site, open it in your own browser")

    def _settle(self, page) -> None:
        try:
            page.wait_for_load_state("domcontentloaded", timeout=8000)
        except Exception:  # noqa: BLE001  slow pages still show what loaded
            pass
        page.wait_for_timeout(700)

    def _view(self, page, did: str = "", blocked: str = "", words: str = "") -> dict:
        self._guard(page)
        try:
            snap = page.locator("body").aria_snapshot(mode="ai", timeout=8000)
        except Exception as e:  # noqa: BLE001
            snap = f"(could not read this page: {type(e).__name__})"
        view = compact(snap)
        if words:                                            # the find action: the parts that mention them
            if part := find(snap, words):
                view, did = part, f"showing the parts of the page that mention {words!r}"
            else:
                blocked = f"nothing on this page mentions {words!r}"
        out = {"ok": True, "session": self.session, "url": page.url[:300], "title": clean(page.title(), 150),
               "view": view}
        if did:
            out["did"] = did
        if blocked:
            out["blocked"] = blocked
        return out

    def _judge(self, kind: str, info: dict) -> str | None:
        return (judge_click if kind == "click" else search_like)(info, allow_private=self.allow_private)

    def _show_and_click(self, page, loc, kind: str, info: dict, caption: str) -> str | None:
        """Glide the cursor there, then judge the element AGAIN (page script may change it on hover), then click."""
        loc.scroll_into_view_if_needed(timeout=5000)
        box = loc.bounding_box()
        if self.web.pointer is not None and box:
            self.web.pointer.glide(*self.web.screen_point(page, box), caption)
        self._guard(page)
        now = loc.evaluate(DESCRIBE)
        if any(now.get(k) != info.get(k) for k in STRUCTURE):   # not the name: carousels and timers change it
            return "that element changed while I moved to it, so I left it"
        loc.click(timeout=8000)
        if self.web.pointer is not None:
            self.web.pointer.click()
        return None

    # --- from any thread ---
    def open(self, url: str = "") -> dict:
        url = url or "https://duckduckgo.com/"
        if why := url_problem(url, allow_private=self.allow_private):
            return {"ok": False, "error": why}

        def run():
            page = self._fresh()
            if self.web.cancel.is_set():                     # Stop landed while the window opened
                raise Cancelled()
            self.session = secrets.token_hex(4)
            self._tick0 = self.web.input_tick()
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            self._settle(page)
            return self._view(page, did=f"opened {url[:200]}")
        return self.web.call(run, 50)

    def probe(self) -> dict:
        """Can a browser be started? For the doctor: opens one unseen and closes it."""
        def run():
            chrome = self._launch(headless=True)
            try:
                return {"ok": True, "message": f"{chrome.browser_type.name} {chrome.version}"}
            finally:
                chrome.close()
        return self.web.call(run, 40)

    def finish(self) -> None:
        """The task is over: its session cannot be used again, the page stays open to look at."""
        self.session = ""

    def act(self, p: dict) -> dict:
        over = {"ok": False, "error": "that browsing session is over; start again"}
        if not self.session or p.get("session") != self.session:
            return over
        if why := check_action(p, allow_private=self.allow_private):
            return {"ok": False, "error": why}

        def run():
            if p.get("session") != self.session:             # Stop landed while this step waited
                return over
            page = self.page
            if page is None or page.is_closed():
                raise NeedsUser("the browsing window was closed, so I stopped")
            self._guard(page)
            before = list(page.context.pages)
            kind = p["action"]
            if kind == "find":                               # reading only: the page does not change
                return self._view(page, words=p["text"])
            if kind in ("click", "type"):
                loc = page.locator(f"aria-ref={p['ref']}")
                if not loc.count():
                    return self._view(page, blocked=f"{p['ref']} is not on the page any more; here is the page now")
                info = loc.first.evaluate(DESCRIBE)
                if why := self._judge(kind, info):
                    log.info("browse refused %s on %s: %s", kind, info.get("tag"), why)
                    return self._view(page, blocked=why)
                name = clean(info.get("name") or info.get("hints"), 50)
                if why := self._show_and_click(page, loc.first, kind, info,
                                               ("Opening " if kind == "click" else "Searching ") + name):
                    return self._view(page, blocked=why)
                if kind == "type":
                    loc.first.fill(p["text"], timeout=5000)
                did = f"clicked {name!r}" if kind == "click" else f"typed {p['text']!r} into {name!r}"
            elif kind == "press":
                if p["key"] == "Enter":
                    focus = page.locator(":focus")
                    why = (search_like(focus.first.evaluate(DESCRIBE), allow_private=self.allow_private)
                           if focus.count() else "nothing is focused")
                    if why:
                        return self._view(page, blocked=f"Enter here could submit something ({why})")
                page.keyboard.press(p["key"])
                did = f"pressed {p['key']}"
            elif kind == "scroll":
                page.mouse.wheel(0, 700 if p["direction"] == "down" else -700)
                did = f"scrolled {p['direction']}"
            elif kind == "goto":
                page.goto(p["url"], wait_until="domcontentloaded", timeout=30000)
                did = f"opened {p['url'][:200]}"
            else:
                page.go_back(wait_until="domcontentloaded", timeout=15000)
                did = "went back"
            self._settle(page)
            new = [pg for pg in page.context.pages if pg not in before]
            if new:                                          # it opened a new tab: follow it
                self.page = new[-1]
                self._settle(self.page)
                did += " (it opened a new tab)"
            return self._view(self.page, did=did)
        return self.web.call(run, 45)

    def halt(self) -> None:
        """The panel's Stop: the running step gives up and the planner's next step is refused (session over)."""
        self.session = ""
        self.web.cancel.set()
        self.web.jobs.put(self._close)                       # on the browser thread, after the running step
