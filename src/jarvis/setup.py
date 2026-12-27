"""jarvis setup: a few questions, a tested provider, a readable config.toml. Run it again any time; it never
overwrites a file you already have without asking."""
from __future__ import annotations

import getpass
import json
import re
import sys
import threading
from pathlib import Path

import httpx

from . import brand, config
from .core.llm import Client, LLMError

PRESETS = (("Ollama (runs on this computer, free, private)", "ollama", "http://localhost:11434/v1", ""),
           ("Groq (cloud, has a free tier, fast)", "groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY"),
           ("OpenRouter (cloud, many models)", "openrouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
           ("OpenAI (cloud, paid)", "openai", "https://api.openai.com/v1", "OPENAI_API_KEY"),
           ("Another OpenAI-compatible address (LM Studio, vLLM, llama.cpp, LiteLLM, OpenClaw...)", "custom", "", ""))


def ask(question: str, default: str = "") -> str:
    got = input(f"{question}{f' [{default}]' if default else ''}: ").strip()
    return got or default


def yes(question: str, default: bool = True) -> bool:
    got = ask(f"{question} (y/n)", "y" if default else "n").lower()
    return got.startswith("y")


def choose(question: str, options: list[str], default: int = 1) -> int:
    print(f"\n{question}")
    for i, o in enumerate(options, 1):
        print(f"  {i}. {o}")
    while True:
        got = ask("Number", str(default))
        if got.isdigit() and 1 <= int(got) <= len(options):
            return int(got) - 1
        print(f"Type a number from 1 to {len(options)}.")


def models_at(base_url: str, key: str) -> list[str]:
    r = httpx.get(base_url.rstrip("/") + "/models", headers={"Authorization": f"Bearer {key}"} if key else {}, timeout=10)
    r.raise_for_status()
    return sorted(str(m["id"]) for m in r.json().get("data", []) if isinstance(m, dict) and m.get("id"))


def save_key(env_file: Path, name: str, value: str) -> None:
    """Set one variable in .env, leaving every other line as it is."""
    lines = env_file.read_text(encoding="utf-8-sig").splitlines() if env_file.exists() else []
    lines = [x for x in lines if not re.match(rf"\s*(?:export\s+)?{re.escape(name)}\s*=", x)] + [f"{name}={value}"]
    env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


def pick_provider(home: Path) -> config.Provider | None:
    """Ask, then prove it with one real request. None when the user gives up on this one."""
    label, name, url, key_env = PRESETS[choose("Which model should answer?", [p[0] for p in PRESETS])]
    if not url:
        url = ask("Address (ends in /v1)", "http://localhost:1234/v1")
        name = ask("A short name for it", "local")
        if yes("Does it need an API key?", False):
            key_env = re.sub(r"\W", "_", name).upper() + "_API_KEY"
    env = config.read_env(home / ".env")
    if key_env and not env.get(key_env):
        key = getpass.getpass(f"Paste the API key for {name} (it stays hidden, saved only in {home / '.env'}): ").strip()
        if not key:
            print("No key given.")
            return None
        save_key(home / ".env", key_env, key)
        env[key_env] = key
    try:
        found = models_at(url, env.get(key_env, ""))
    except (httpx.HTTPError, ValueError) as e:
        code = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else 0
        if code in (401, 403):
            print("The key was refused. Check it and try again.")
            save_key(home / ".env", key_env, "")
            return None
        print("Could not list its models" + (" (is Ollama running? https://ollama.com)" if name == "ollama" else "") + ".")
        found = []
    if name == "ollama" and not found:
        print("Ollama has no model yet. For example, run:  ollama pull qwen3:8b")
    if found:
        shown = found[:60] + (["..."] if len(found) > 60 else [])
        print("\nModels there:  " + "\n               ".join(shown))
        print("Pick one that supports tool calling, or the assistant can only talk.")
    model = ask("Model name", found[0] if len(found) == 1 else "")
    if not model:
        return None
    p = config.Provider(name=name, base_url=url, model=model, api_key_env=key_env, timeout=120 if name == "ollama" else 30)
    print("Testing it...", end=" ", flush=True)
    try:
        tool = {"type": "function", "function": {"name": "get_time", "description": "The current time.",
                                                 "parameters": {"type": "object", "properties": {}}}}
        reply = Client(config.Config(home, (p,), env=env)).chat(
            [{"role": "user", "content": "What time is it? Use the tool."}], [tool])
    except LLMError as e:
        print(f"failed: {e}")
        return p if yes("Keep it anyway?", False) else None
    print("it answers and can use tools." if reply.calls else
          "it answers, but it did not use the tool it was offered. Apps, timers and search may not work with it.")
    return p


KEYS = (("Right Ctrl", "RightCtrl"), ("Right Shift", "RightShift"),
        ("the Copilot key (then it no longer opens Copilot)", "Copilot"),
        ("Insert", "Insert"), ("Pause", "Pause"), ("F13", "F13"), ("F14", "F14"), ("F15", "F15"))


def seen(key: str, secs: float = 15) -> bool:
    """Is this key really on the keyboard? Watches for that one key only."""
    from .win.hotkeys import HOLD_KEYS
    from .win.keywatch import Watcher
    pressed = threading.Event()
    watcher = Watcher({HOLD_KEYS[key]}, lambda vk, down, injected, age: pressed.set())
    watcher.start()
    try:
        return watcher.ready.wait(secs) and pressed.wait(secs)
    finally:
        watcher.stop()


def pick_control(voice: bool = True) -> config.ControlCfg:
    print("\nVoice control: hold a key and say \"scroll down\", \"switch to Notepad\", \"show numbers\". It is understood")
    print("on this computer, never pays, sends or deletes files, and Ctrl+Alt+Backspace stops it. Commands are in English.")
    if not voice:
        print("Without a microphone you type the command in the panel, with > in front.")
    if not yes("Use it?"):
        return config.ControlCfg(enabled=False)
    if not voice:
        return config.ControlCfg()
    while True:
        label, key = KEYS[choose("Which key do you want to hold?", [k[0] for k in KEYS])]
        print(f"Press {label.split(' (')[0]} once now...", end=" ", flush=True)
        if seen(key):
            print("seen.")
            return config.ControlCfg(key=key)
        print("I did not see it. Some keyboards lack this key or send something else.")
        if yes("Keep it anyway?", False):
            return config.ControlCfg(key=key)


def to_toml(providers: list[config.Provider], a: config.Assistant, v: config.VoiceCfg,
            c: config.ControlCfg | None = None) -> str:
    c = c or config.ControlCfg()
    def s(x) -> str:
        return json.dumps(x, ensure_ascii=False)
    out = [f"# {brand.APP} settings. Everything you can change: docs/configuration.md. Restart the app after a change.\n",
           "[assistant]", f"name = {s(a.name)}", f"home = {s(a.home)}          # your city, for the weather",
           f"units = {s(a.units)}\n", "# Tried in order: the next one takes over when one is down or rate limited."]
    for p in providers:
        out += ["[[providers]]", f"name = {s(p.name)}", f"base_url = {s(p.base_url)}", f"model = {s(p.model)}"]
        if p.api_key_env:
            out.append(f"api_key_env = {s(p.api_key_env)}   # the key itself is in .env")
        out.append(f"timeout = {p.timeout:g}\n")
    out += ["[voice]", f"enabled = {s(v.enabled)}", f"wake_word = {s(v.wake_word)}",
            f"tts = {s(v.tts)}                 # auto | kokoro | windows | openai\n",
            "[control]                    # voice control", f"enabled = {s(c.enabled)}", f"key = {s(c.key)}\n"]
    return "\n".join(out)


def main() -> int:
    home = config.home_dir()
    home.mkdir(parents=True, exist_ok=True)
    path = home / "config.toml"
    print(f"{brand.APP} setup. Settings go to {home}\n")
    if path.exists() and not yes("You already have settings. Replace them (kept as config.old.toml)?", False):
        return 0
    providers: list[config.Provider] = []
    while not providers or yes("\nAdd a second one, used when the first is down?", False):
        if (p := pick_provider(home)) is not None:
            providers.append(p)
        elif not providers and not yes("Try another one?"):
            print("Nothing saved.")
            return 1
    print()
    city = ask("Your city, for the weather (Enter to skip)")
    units = "imperial" if yes("Fahrenheit and miles?", False) else "metric"
    voice = yes("\nTalk to it out loud? (local speech recognition; needs a microphone)")
    tts = "windows"
    if voice:
        from .voice import models
        folder = home / "models"
        if models.kokoro_ready(folder) or yes("Download the natural voice, Kokoro (about 340 MB)? No = the Windows voice"):
            def progress(name: str, done: int, total: int) -> None:
                print(f"\r  {name}: {done / 1e6:.0f} of {total / 1e6:.0f} MB ", end="", flush=True)
            try:
                models.fetch_kokoro(folder, progress)
                tts = "auto"
                print()
            except Exception as e:  # noqa: BLE001  speech still works with the Windows voice
                print(f"\nThe download failed ({e}). Using the Windows voice for now; run setup again to retry.")
    control = pick_control(voice)
    text = to_toml(providers, config.Assistant(home=city, units=units), config.VoiceCfg(enabled=voice, tts=tts), control)
    if path.exists():
        path.replace(home / "config.old.toml")
    path.write_text(text, encoding="utf-8", newline="\n")
    config.load(home)                                        # proves the file it just wrote
    print(f"\nSaved {path}\nStart it with:  {brand.SLUG}")
    if voice:
        print("The first start downloads the speech recognition model, so give it a few minutes.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
