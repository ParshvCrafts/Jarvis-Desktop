"""Settings: one readable config.toml, secrets only from the environment or a .env file next to it.

Everything has a working default except the model provider. A mistake in the file is reported with the exact key,
never ignored: a misspelt setting that silently does nothing is worse than an error."""
from __future__ import annotations

import json
import os
import re
import tomllib
from dataclasses import dataclass, field, fields, replace
from pathlib import Path

from .brand import ENV_PREFIX, SLUG


class ConfigError(Exception):
    """Shown to the user as is: what is wrong and where."""


def home_dir() -> Path:
    """Config, models, logs and the audit trail live together, outside the code."""
    if override := os.environ.get(ENV_PREFIX + "HOME"):
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share"
    return Path(base) / SLUG


@dataclass(frozen=True)
class Provider:
    """One OpenAI-compatible endpoint. Providers are tried in file order; the next one takes over when one is down,
    rate-limited or silent."""
    name: str
    base_url: str
    model: str
    api_key_env: str = ""            # the NAME of the variable that holds the key, never the key itself
    voice_model: str = ""            # a faster model for spoken turns (empty = model)
    timeout: float = 30.0            # seconds to the first piece of the answer
    max_tokens: int = 2048
    tools: bool = True               # False for models without tool calling: they can only talk
    agent: bool = False              # True when the endpoint is itself an agent (OpenClaw and similar): it keeps the
    headers: dict = field(default_factory=dict)      # conversation and runs its own tools, so only the new message goes


@dataclass(frozen=True)
class Assistant:
    name: str = "Jarvis"
    home: str = ""                   # your city, for "what's the weather"
    units: str = "metric"            # metric | imperial
    persona: str = ""                # extra instructions for the model
    theme: str = "dark"              # dark | light | auto
    context_chars: int = 48000       # conversation kept for the model; older turns are dropped whole
    talk_hotkey: str = "ctrl+alt+space"
    open_hotkey: str = "ctrl+alt+j"


@dataclass(frozen=True)
class VoiceCfg:
    enabled: bool = True
    wake_word: bool = True
    wake_model: str = "hey_jarvis"   # an openWakeWord model name, or the path of your own .onnx
    wake_name: str = "jarvis"        # the name inside the phrase, as speech recognition would spell it
    stt: str = "whisper"             # whisper (local) | openai (any /audio/transcriptions endpoint)
    whisper_model: str = "auto"      # auto = large-v3-turbo on a GPU, base.en on a CPU
    language: str = "en"
    tts: str = "auto"                # auto | kokoro (local) | windows (built in) | openai (any /audio/speech endpoint)
    voice: str = ""                  # empty = the engine's default
    speed: float = 1.1
    vocabulary: str = ""             # names and jargon that speech recognition should expect
    api_base_url: str = ""           # for stt/tts = "openai"
    api_key_env: str = ""
    stt_model: str = "whisper-1"
    tts_model: str = "tts-1"
    quiet_while: tuple[str, ...] = ()    # programs, like "dictate.exe": while one of them records, do not listen
    keep_clips: bool = False         # keep near misses and false wakes as local WAV files, to tune the wake word


@dataclass(frozen=True)
class ToolsCfg:
    disabled: tuple[str, ...] = ()
    always_ask: tuple[str, ...] = ()     # tools that need your approval even when they normally do not
    never_ask: tuple[str, ...] = ()      # tools you trust without approval, even when they normally ask
    approval_timeout: float = 120.0
    search: str = "duckduckgo"           # duckduckgo (no key) | tavily | searxng
    search_key_env: str = "TAVILY_API_KEY"
    searxng_url: str = ""
    browser: str = "auto"                # auto | chrome | msedge


@dataclass(frozen=True)
class ControlCfg:
    enabled: bool = True                 # the one switch for voice control
    key: str = "RightCtrl"               # hold it and say a command
    hands_free: bool = True              # harmless commands also after the wake word, without the key
    stop_key: str = "ctrl+alt+backspace"


@dataclass(frozen=True)
class McpServer:
    name: str
    command: str = ""                    # a local server started over stdio ...
    args: tuple[str, ...] = ()
    env: dict = field(default_factory=dict)
    url: str = ""                        # ... or a remote one
    auto_approve: tuple[str, ...] = ()   # its tools that may run without asking (every other one asks)


@dataclass(frozen=True)
class Config:
    home: Path
    providers: tuple[Provider, ...]
    assistant: Assistant = Assistant()
    voice: VoiceCfg = VoiceCfg()
    tools: ToolsCfg = ToolsCfg()
    control: ControlCfg = ControlCfg()
    mcp: tuple[McpServer, ...] = ()
    env: dict = field(default_factory=dict, repr=False)      # .env plus the process environment; never logged

    def secret(self, name: str) -> str:
        return self.env.get(name, "") if name else ""


CHOICES = {("assistant", "units"): ("metric", "imperial"), ("assistant", "theme"): ("dark", "light", "auto"),
           ("voice", "stt"): ("whisper", "openai"), ("voice", "tts"): ("auto", "kokoro", "windows", "openai"),
           ("tools", "search"): ("duckduckgo", "tavily", "searxng"), ("tools", "browser"): ("auto", "chrome", "msedge"),
           ("control", "key"): ("RightCtrl", "RightShift", "Copilot", "F13", "F14", "F15", "Pause", "Insert")}


def read_env(path: Path) -> dict:
    out = {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return out
    for line in lines:
        if m := re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$", line):
            out[m.group(1)] = m.group(2).strip('"').strip("'")
    return out


def _build(cls, raw: dict, where: str):
    """A dataclass from a TOML table, refusing unknown keys and wrong types."""
    if not isinstance(raw, dict):
        raise ConfigError(f"[{where}] must be a table")
    known = {f.name: f for f in fields(cls)}
    if unknown := sorted(set(raw) - set(known)):
        raise ConfigError(f"[{where}] has an unknown setting: {', '.join(unknown)}. "
                          f"Known: {', '.join(k for k in known if k != 'name' or cls is Assistant or cls is Provider)}")
    out = {}
    for key, value in raw.items():
        kind = str(known[key].type)
        want = (dict if kind == "dict" else list if kind.startswith("tuple") else bool if kind == "bool" else
                int if kind == "int" else (int, float) if kind == "float" else str)
        if not isinstance(value, want) or (isinstance(value, bool) and want is not bool):
            names = getattr(want, "__name__", "number")
            raise ConfigError(f"[{where}] {key} must be a {names}, not {value!r}")
        if want is list:
            if not all(isinstance(v, str) for v in value):
                raise ConfigError(f"[{where}] {key} must be a list of strings")
            value = tuple(value)
        allowed = CHOICES.get((where, key))
        if allowed and value not in allowed:
            raise ConfigError(f"[{where}] {key} must be one of {', '.join(allowed)}, not {value!r}")
        out[key] = value
    try:
        return cls(**out)
    except TypeError as e:
        raise ConfigError(f"[{where}] is incomplete: {e}") from None


def parse(raw: dict, home: Path, env: dict | None = None) -> Config:
    if unknown := sorted(set(raw) - {"assistant", "providers", "voice", "control", "tools", "mcp"}):
        raise ConfigError(f"unknown section: {', '.join(unknown)}")
    rows = raw.get("providers", [])
    if not isinstance(rows, list):
        raise ConfigError("providers must be written as [[providers]] (double brackets)")
    providers = tuple(_build(Provider, p, "providers") for p in rows)
    if not providers:
        raise ConfigError("no model provider is set up. Run: jarvis setup")
    for p in providers:
        if not p.base_url.startswith(("http://", "https://")):
            raise ConfigError(f"[providers] {p.name}: base_url must start with http:// or https://")
        if re.match(r"(sk-|gsk_|nvapi-|AIza)", p.api_key_env):
            raise ConfigError(f"[providers] {p.name}: api_key_env holds a key. Put the key in .env and write its "
                              "variable NAME here")
    servers = []
    for name, row in (raw.get("mcp") or {}).items():
        s = _build(McpServer, {**row, "name": name}, f"mcp.{name}")
        if bool(s.command) == bool(s.url):
            raise ConfigError(f"[mcp.{name}] needs either command or url")
        for k, v in s.env.items():                           # "$NAME": the secret itself stays in .env
            if str(v).startswith("$") and not (env or {}).get(str(v)[1:]):
                raise ConfigError(f"[mcp.{s.name}] {k} needs {str(v)[1:]} in .env")
        s = replace(s, env={k: (env or {})[v[1:]] if str(v).startswith("$") else v for k, v in s.env.items()})
        servers.append(s)
    return Config(home=home, providers=providers, assistant=_build(Assistant, raw.get("assistant", {}), "assistant"),
                  voice=_build(VoiceCfg, raw.get("voice", {}), "voice"),
                  control=_build(ControlCfg, raw.get("control", {}), "control"),
                  tools=_build(ToolsCfg, raw.get("tools", {}), "tools"), mcp=tuple(servers), env=env or {})


def load(home: Path | None = None) -> Config:
    home = home or home_dir()
    path = home / "config.toml"
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise ConfigError(f"no settings yet at {path}. Run: jarvis setup") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path} is not valid TOML: {e}") from None
    return parse(raw, home, {**read_env(home / ".env"), **os.environ})


class Prefs:
    """What the app remembers by itself (window place, toggles), apart from the file you edit."""

    def __init__(self, path: Path):
        self.path = path
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        self.data = data if isinstance(data, dict) else {}

    def get(self, key: str, default=None):
        return self.data.get(key, default)

    def set(self, key: str, value) -> None:
        self.data[key] = value
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        tmp.replace(self.path)
