"""The tray icon and its menu."""
from __future__ import annotations

import logging
import os
import sys

from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from . import theme as th
from .panel import Panel

log = logging.getLogger("desk.ui")


def promote_tray_icon(name: str) -> bool:
    """Windows 11 hides a new tray icon in the overflow. Each icon's setting lives under
    HKCU\\Control Panel\\NotifyIconSettings\\<id>; IsPromoted=1 shows it on the taskbar. Touches only entries of this
    app's interpreter whose tooltip is blank or this app's. True when one was promoted."""
    if sys.platform != "win32":
        return False
    import winreg
    # a venv's python re-launches the base interpreter, and that is the path Windows records
    names = {os.path.basename(sys.executable), "pythonw.exe"}
    want = {os.path.normcase(os.path.join(d, n)) for n in names for d in (os.path.dirname(sys.executable), sys.base_prefix)}
    found = False

    def value(key, what) -> str:
        try:
            return str(winreg.QueryValueEx(key, what)[0])
        except OSError:
            return ""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\NotifyIconSettings") as root:
            for i in range(winreg.QueryInfoKey(root)[0]):
                with winreg.OpenKey(root, winreg.EnumKey(root, i), 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as sub:
                    if (os.path.normcase(value(sub, "ExecutablePath")) in want
                            and value(sub, "InitialTooltip") in ("", name)):
                        winreg.SetValueEx(sub, "IsPromoted", 0, winreg.REG_DWORD, 1)
                        found = True
    except OSError:
        log.info("tray icon not promoted", exc_info=True)
    return found


class Tray(QSystemTrayIcon):
    """toggles: (label, initial state, setter); actions: (label, function)."""

    def __init__(self, panel: Panel, quit_fn, open_key: str, toggles=(), actions=()):
        super().__init__(th.mark_icon())
        self.setToolTip(panel.name)
        menu = self._menu = QMenu()
        menu.addAction(QAction(f"Open {panel.name} ({open_key})", menu, triggered=lambda: panel.pop(focus=True)))
        self.toggles: dict[str, QAction] = {}
        for label, on, setter in toggles:
            act = QAction(label, menu, checkable=True, checked=on)
            act.toggled.connect(setter)
            menu.addAction(act)
            self.toggles[label] = act
        for label, fn in actions:
            menu.addAction(QAction(label, menu, triggered=lambda _=False, fn=fn: fn()))
        look = menu.addMenu("Appearance")
        group = QActionGroup(look)
        for mode, label in (("dark", "Dark"), ("light", "Light"), ("auto", "Match Windows")):
            act = QAction(label, look, checkable=True, checked=mode == panel.prefs.get("theme", "dark"),
                          triggered=lambda _=False, m=mode: panel.set_theme(m))
            group.addAction(act)
            look.addAction(act)
        menu.addSeparator()
        menu.addAction(QAction("Quit", menu, triggered=lambda: quit_fn()))
        self.setContextMenu(menu)
        self.activated.connect(
            lambda why: panel.pop(focus=True) if why == QSystemTrayIcon.ActivationReason.Trigger else None)
