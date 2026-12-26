from desk_assistant.win import supervise

CRASH = 0xC0000409                                              # fail-fast: faulthandler never sees it


def run_with(codes, clock_step=1.0):
    codes, runs, naps, t = list(codes), [], [], [0.0]

    def run():
        runs.append(1)
        t[0] += clock_step
        return codes.pop(0)

    def nap(s):
        naps.append(s)
        t[0] += s
    out = supervise.supervise(run, sleep=nap, clock=lambda: t[0], tell=told.append)
    return out, len(runs), naps


told: list = []


def test_a_native_crash_restarts_the_app_and_a_quit_ends_it():
    out, runs, naps = run_with([CRASH, 0])
    assert (out, runs) == (0, 2) and naps == [supervise.BACKOFF_S[0]]


def test_quit_startup_failure_kill_and_logoff_are_not_restarted():
    for code in (0, 1, 0xFFFFFFFF, -1, 0xC000013A):            # Quit / dialog / Stop-Process / logoff
        assert run_with([code])[1] == 1, code


def test_a_crash_loop_gives_up_instead_of_spinning_and_tells_him():
    told.clear()
    out, runs, naps = run_with([CRASH] * 50)
    assert runs == supervise.MAX_CRASHES + 1 and out == CRASH
    assert naps == sorted(naps)                                 # backs off
    assert len(told) == 1 and "crashed 5 times" in told[0]


def test_failing_to_start_the_app_is_logged_and_told_not_raised():
    told.clear()

    def run():
        raise OSError("no python")
    assert supervise.supervise(run, sleep=lambda s: None, tell=told.append) == 1 and told


def test_a_quiet_spell_resets_the_budget_mid_stream():
    codes = [CRASH] * 4 + [CRASH] * 4 + [0]                     # 4, a long gap, 4 more: never 5 in a window
    t, runs = [0.0], []

    def run():
        runs.append(1)
        if len(runs) == 5:
            t[0] += supervise.WINDOW_S                          # the gap
        return codes[len(runs) - 1]
    out = supervise.supervise(run, sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0], tell=told.append)
    assert (out, len(runs)) == (0, 9)


def test_crashes_far_apart_do_not_count_together():
    out, runs, _ = run_with([CRASH] * 6 + [0], clock_step=supervise.WINDOW_S)
    assert (out, runs) == (0, 7)
