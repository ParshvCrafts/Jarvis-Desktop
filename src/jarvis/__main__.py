"""The command line: jarvis [start | setup | doctor | vscode [--remove] | run | supervise | autostart on|off]"""
from __future__ import annotations

import argparse
import subprocess
import sys

from . import __version__, autostart, brand, config


def start() -> int:
    """Start in the background, without a console window."""
    if not (config.home_dir() / "config.toml").exists():
        from . import setup
        if setup.main() != 0:
            return 1
    try:
        config.load()                                        # a mistake is easier to read here than in a dialog
    except config.ConfigError as e:
        print(e, file=sys.stderr)
        return 1
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([autostart.windowless(), "-m", "jarvis", "supervise"], creationflags=flags, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(f"{brand.APP} is starting. Look for its icon in the taskbar's tray.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog=brand.SLUG, description="A voice assistant that lives on your Windows desktop.")
    ap.add_argument("--version", action="version", version=f"{brand.APP} {__version__}")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("start", help="start in the background (the default)")
    sub.add_parser("setup", help="choose a model and a voice")
    sub.add_parser("doctor", help="check every part and say what to fix")
    code = sub.add_parser("vscode", help="install the extension that lets voice control work in VS Code")
    code.add_argument("--remove", action="store_true", help="uninstall it")
    sub.add_parser("run", help="run in this window, without restarting after a crash")
    sub.add_parser("supervise", help="run, and restart after a native crash")
    auto = sub.add_parser("autostart", help="start with Windows")
    auto.add_argument("state", choices=("on", "off"))
    args = ap.parse_args()
    if sys.platform != "win32":
        print(f"{brand.APP} runs on Windows only for now.", file=sys.stderr)
        return 1
    if args.cmd == "setup":
        from . import setup
        return setup.main()
    if args.cmd == "doctor":
        from . import doctor
        return doctor.main()
    if args.cmd == "vscode":
        from .control import install_vscode
        return install_vscode.main(args.remove)
    if args.cmd == "run":
        from . import app
        return app.main()
    if args.cmd == "supervise":
        from .win import supervise
        return supervise.main()
    if args.cmd == "autostart":
        autostart.set_enabled(args.state == "on")
        print(f"Start with Windows: {args.state}")
        return 0
    return start()


if __name__ == "__main__":
    sys.exit(main())
