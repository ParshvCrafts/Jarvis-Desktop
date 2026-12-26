"""BrowserThread.call: every ending becomes an honest answer, and a job whose caller gave up never starts."""
import threading
import time

import pytest

from desk_assistant.skills.browser import BrowserThread, Cancelled, NeedsUser, TakeOver


def boom(e):
    raise e


@pytest.mark.parametrize("error,has", [
    (TakeOver(), {"verified": False, "stopped": True}), (Cancelled(), {"verified": False, "stopped": True}),
    (NeedsUser("sign in"), {"needs_you": True, "message": "sign in"}),
    (ValueError("bad"), {"ok": False, "error": "ValueError: bad"})])
def test_every_ending_is_an_answer(error, has):
    out = BrowserThread().call(lambda: boom(error), 3)
    assert has.items() <= out.items()


def test_a_job_whose_caller_gave_up_never_starts():
    web, gate, ran = BrowserThread(), threading.Event(), []
    slow = threading.Thread(target=lambda: web.call(lambda: gate.wait(3) and {}, 3), daemon=True)
    slow.start()
    time.sleep(0.1)
    late = web.call(lambda: ran.append(1) or {}, 0.1)
    assert late["verified"] is False and "too long" in late["message"]
    gate.set()
    assert web.call(lambda: {"ok": True}, 3) == {"ok": True}
    assert ran == []
