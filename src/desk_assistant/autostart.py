"""Start with Windows: one value under the user's Run key. No service, no scheduled task, no admin rights."""
from __future__ import annotations

import sys
from pathlib import Path

from . import brand

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"


def windowless() -> str:
    """pythonw next to this Python: runs without a console window."""
    exe = Path(sys.executable)
    quiet = exe.with_name("pythonw.exe")
    return str(quiet if quiet.exists() else exe)


def command() -> str:
    return f'"{windowless()}" -m desk_assistant supervise'


def enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
            winreg.QueryValueEx(key, brand.SLUG)
            return True
    except OSError:
        return False


def set_enabled(on: bool) -> None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN, 0, winreg.KEY_SET_VALUE) as key:
        if on:
            winreg.SetValueEx(key, brand.SLUG, 0, winreg.REG_SZ, command())
        else:
            try:
                winreg.DeleteValue(key, brand.SLUG)
            except FileNotFoundError:
                pass
