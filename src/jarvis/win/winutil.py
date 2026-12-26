"""Small Windows helpers. No Qt here."""
from __future__ import annotations

import sys


def force_foreground(hwnd: int) -> bool:
    """Windows only lets the process that got the last input take the foreground; a global hotkey hook does
    not count, so a plain activate only draws a focus ring while keys go to the old window. Attaching to the
    foreground window's input thread for the switch is the documented workaround."""
    if sys.platform != "win32":
        return False
    import ctypes
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    fg = user32.GetForegroundWindow()
    fg_thread = user32.GetWindowThreadProcessId(fg, None)
    me = kernel32.GetCurrentThreadId()
    attached = fg_thread and fg_thread != me and user32.AttachThreadInput(me, fg_thread, True)
    try:
        user32.BringWindowToTop(hwnd)
        ok = bool(user32.SetForegroundWindow(hwnd))
        user32.SetFocus(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(me, fg_thread, False)
    return ok and user32.GetForegroundWindow() == hwnd


def foreground() -> int:
    if sys.platform != "win32":
        return 0
    import ctypes
    return int(ctypes.windll.user32.GetForegroundWindow() or 0)


def show_without_focus(hwnd: int) -> None:
    """Put a window on top of the others without activating it (the keyboard stays where it was)."""
    if sys.platform != "win32" or not hwnd:
        return
    import ctypes
    user32 = ctypes.windll.user32
    flags = 0x0001 | 0x0002 | 0x0010                         # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
    user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, flags)          # HWND_TOPMOST, then back to normal: raised, not pinned
    user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, flags)          # HWND_NOTOPMOST


def bring_forward(hwnd: int) -> bool:
    """Restore a minimized window and put it in front (Chrome holds back playback in a tab never on screen)."""
    if sys.platform != "win32":
        return False
    import ctypes
    user32 = ctypes.windll.user32
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)                          # SW_RESTORE
    return force_foreground(hwnd)
