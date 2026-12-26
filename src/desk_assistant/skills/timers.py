"""Timers and reminders. Kept in timers.json, so a restart keeps them; one that came due while the app was off (or the
computer slept) rings as soon as it can and says how late it is. Checked twice a second rather than with one OS timer
each: a sleeping laptop or a clock change then only makes a ring late, never lost."""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger("desk.timers")
MAX_S = 7 * 24 * 3600             # a week: longer is a calendar job
MAX_TIMERS = 20
KINDS = ("timer", "reminder", "focus")


class Timers:
    def __init__(self, path: Path, on_ring: Callable[[dict, float], None], clock: Callable[[], float] = time.time):
        self.path, self.on_ring, self.clock = path, on_ring, clock
        self.lock = threading.Lock()
        self.items: list[dict] = self._load()
        self.stopping = threading.Event()

    def _load(self) -> list[dict]:
        try:
            items = json.loads(self.path.read_text(encoding="utf-8-sig"))   # Notepad and PowerShell add a BOM
            return [i for i in items if isinstance(i, dict) and isinstance(i.get("due"), (int, float))
                    and isinstance(i.get("label"), str) and isinstance(i.get("id"), str)
                    and i.get("kind") in KINDS and isinstance(i.get("seconds"), (int, float))]
        except FileNotFoundError:
            return []
        except Exception:  # noqa: BLE001  a broken file must not stop the app; say so in the log
            log.warning("timers.json unreadable; starting with none", exc_info=True)
            return []

    def _save(self) -> bool:
        """Write timers.json; a failure (antivirus or a sync tool holding the file) is logged, never raised: the
        timers in memory still ring this session, and the next change writes the file again."""
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.items, indent=1), encoding="utf-8")
            tmp.replace(self.path)
            return True
        except OSError:
            log.exception("timers.json not saved")
            return False

    def add(self, seconds: float, label: str = "", kind: str = "timer") -> dict:
        if not 1 <= seconds <= MAX_S:
            raise ValueError("a timer runs from 1 second to 7 days")
        with self.lock:
            if len(self.items) >= MAX_TIMERS:
                raise ValueError(f"you already have {MAX_TIMERS} timers; cancel one first")
            now = self.clock()
            item = {"id": uuid.uuid4().hex[:8], "kind": kind, "label": label.strip()[:200], "set": now,
                    "due": now + seconds, "seconds": seconds}
            self.items.append(item)
            self._save()
        log.info("%s set for %.0fs", kind, seconds)
        return item

    def pending(self) -> list[dict]:
        with self.lock:
            return sorted(self.items, key=lambda i: i["due"])

    def cancel(self, kind: str | None = None, every: bool = True) -> list[dict]:
        """Cancel the timers of a kind ("timer" / "reminder"; None = both): all of them, or (every=False, "cancel
        the timer") only the one due soonest."""
        with self.lock:
            gone = sorted((i for i in self.items if i["kind"] == kind or (kind is None and i["kind"] != "focus")),
                          key=lambda i: i["due"])                # "cancel all timers and reminders" keeps focus
            gone = gone if every else gone[:1]
            self.items = [i for i in self.items if i not in gone]
            self._save()
        return gone

    def cancel_ids(self, ids: set[str]) -> None:
        with self.lock:
            self.items = [i for i in self.items if i["id"] not in ids]
            self._save()

    def tick(self) -> None:
        now = self.clock()
        with self.lock:
            due = [i for i in self.items if i["due"] <= now]
            if not due:
                return
            self.items = [i for i in self.items if i not in due]
            self._save()
        for item in due:
            try:
                self.on_ring(item, now - item["due"])
            except Exception:  # noqa: BLE001  one failed ring must not stop the others
                log.exception("timer ring failed")

    def start(self) -> None:
        def loop():
            while not self.stopping.wait(0.5):
                try:
                    self.tick()
                except Exception:  # noqa: BLE001  e.g. a disk error saving: try again next tick
                    log.exception("timer tick failed")
        threading.Thread(target=loop, daemon=True, name="timers").start()


def say_duration(seconds: float) -> str:
    s = int(round(seconds))
    parts = []
    for name, size in (("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1)):
        n, s = divmod(s, size)
        if n:
            parts.append(f"{n} {name}{'s' if n != 1 else ''}")
    if not parts:
        return "0 seconds"
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def clock_text(ts: float) -> str:
    return time.strftime("%I:%M %p", time.localtime(ts)).lstrip("0")


def day_text(ts: float, now: float) -> str:
    days = (time.localtime(ts).tm_yday - time.localtime(now).tm_yday) % 366
    return "" if days == 0 else " tomorrow" if days == 1 else time.strftime(" on %A", time.localtime(ts))


def set_text(item: dict) -> str:
    if item["kind"] == "reminder":
        when = (f"in {say_duration(item['seconds'])}" if item["seconds"] < 3600 else
                f"at {clock_text(item['due'])}{day_text(item['due'], item.get('set', item['due']))}")
        return f"OK, I'll remind you {when}" + (f" to {item['label']}." if item["label"] else ".")
    return f"Timer set for {say_duration(item['seconds'])}" + (f": {item['label']}." if item["label"] else ".")


def list_text(items: list[dict], now: float) -> str:
    if not items:
        return "No timers or reminders are set."
    lines = []
    for i in items[:5]:
        left = say_duration(max(0, i["due"] - now))
        what = f" ({i['label']})" if i["label"] else ""
        noun = {"reminder": "reminder", "focus": "focus session"}.get(i["kind"], "timer")
        lines.append(f"{noun}{what if i['kind'] != 'focus' else ''}: {left} left")
    more = f", and {len(items) - 5} more" if len(items) > 5 else ""
    text = "; ".join(lines) + more + "."
    return text[:1].upper() + text[1:]                    # not capitalize(): it would lower "call Mom"


def cancel_text(gone: list[dict], kind: str) -> str:
    if not gone:
        return f"There was no {kind if kind in ('timer', 'reminder') else 'timer or reminder'} to cancel."
    if len(gone) == 1:
        i = gone[0]
        what = f" ({i['label']})" if i["label"] else ""
        return (f"Cancelled the reminder{what}." if i["kind"] == "reminder" else
                f"Cancelled the {say_duration(i['seconds'])} timer{what}.")
    n_t = sum(i["kind"] == "timer" for i in gone)
    parts = [f"{n} {w}{'s' if n != 1 else ''}" for n, w in ((n_t, "timer"), (len(gone) - n_t, "reminder")) if n]
    return "Cancelled " + " and ".join(parts) + "."


def ring_text(item: dict, late_s: float) -> str:
    what = item["label"]
    if item["kind"] == "focus":
        return f"Focus session done: {say_duration(item['seconds'])}. Take a five-minute break." + (
            f" (It ended {say_duration(late_s)} ago, while I was off.)" if late_s > 90 else "")
    head = (f"Reminder: {what}." if item["kind"] == "reminder" and what else
            f"Your timer for {say_duration(item['seconds'])} is done" + (f": {what}." if what else "."))
    if late_s > 90:                                       # the app was off or the laptop slept
        head += f" (It was due {say_duration(late_s)} ago, while I was off.)"
    return head
