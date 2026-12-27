# Jarvis

[![CI](https://github.com/ParshvCrafts/Jarvis-Desktop/actions/workflows/ci.yml/badge.svg)](https://github.com/ParshvCrafts/Jarvis-Desktop/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A voice assistant for Windows that answers out loud, does things on your computer, and asks before anything risky.
Bring any model: Ollama on your own machine, or any OpenAI-compatible API.

![Demo: "show numbers" puts a number on every button and "five" picks one, "show me how" points at each step, and after reading the screen the assistant asks before opening a link](docs/assets/demo.gif)

*The app's own panel, strip, numbers and rings, in a scripted and shortened scene (`scripts/capture_demo.py`).*

Say "Hey Jarvis, play some lofi", or press Ctrl+Alt+Space and talk, or type. Speech recognition, the wake word and the
voice run on your computer. Only the conversation goes to the model you choose, and with Ollama that stays local too.

## What it does

- **Talks.** Interrupt it with the wake word or the talk key. Replies are spoken sentence by sentence while they are still arriving.
- **Acts.** Opens apps and links, plays YouTube, controls media and volume, sets timers and reminders, starts focus
  sessions, reports battery, CPU and GPU.
- **Sees what you see, when you ask.** "Explain this error" reads the text of the window in front through Windows'
  accessibility interface. No screenshots; password managers are refused and obvious keys are masked.
- **Takes voice commands for the window you are in.** Hold Right Ctrl and say "switch to Notepad", "show numbers", "replace loss with
  accuracy" or "show me how to freeze the top row". Fixed patterns on your computer understand them; only "show me how" asks
  your model. It never presses a button that says pay, send or delete, and Ctrl+Alt+Backspace stops everything. The key is
  a setting, and one switch turns it all off: [docs/voice-control.md](docs/voice-control.md).
- **Looks things up.** Weather, time zones, web search, and a browser it drives step by step while you watch.
- **Plugs into MCP servers.** A [Model Context Protocol](https://modelcontextprotocol.io) server on your computer, or a
  remote one without a sign-in, adds its tools, and each one asks before every use unless you trust it.

![Three states of the panel: an approval card, a finished conversation in the light theme, and listening](docs/assets/panel.png)

## Quick start

You need Windows 10 or 11, [Git](https://git-scm.com/downloads/win), Chrome or Edge, and Python 3.13 from
[python.org](https://www.python.org/downloads/windows/). 3.11 works too; 3.15 does not yet, because the speech package has no
release for it. The Microsoft Store version of Python has a separate microphone permission that is often off.

```powershell
git clone https://github.com/ParshvCrafts/Jarvis-Desktop
cd Jarvis-Desktop
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -e ".[voice,mcp]"
.venv\Scripts\jarvis setup
.venv\Scripts\jarvis
```

`setup` asks which model to use, tests it with one real request, and offers the natural voice (about 340 MB).
`.venv\Scripts\jarvis doctor` tries the parts and says what to fix: it calls the model, runs a search, opens a hidden
browser, and turns a sentence into speech and back. It does not play sound or test the wake word.

An NVIDIA GPU is optional; see [docs/install.md](docs/install.md). Without a microphone, leave out `voice` and type.

## How it works

```mermaid
flowchart LR
  mic[Microphone] --> wake["Wake word<br/>two stages"]
  wake --> stt[whisper]
  stt --> fast{"Local<br/>command?"}
  key[Typed text] --> fast
  fast -->|yes| skills
  fast -->|no| agent[Agent loop]
  agent <--> llm["Your models<br/>with failover"]
  agent --> gate{{Gate}}
  gate -->|allowed| skills["Built-in tools<br/>and MCP servers"]
  gate -->|risky| card[Approval card]
  card -->|Approve| skills
  agent --> tts["Voice, sentence<br/>by sentence"]
```

Four decisions shape it. [docs/architecture.md](docs/architecture.md) has the rest.

**The model proposes, code decides.** Every tool call goes through [one gate](src/jarvis/core/gate.py). It checks
the arguments against the tool's schema, applies daily limits, and shows you the exact arguments when the action sends
something or cannot be undone. Once text from your screen or clipboard is in the conversation, any tool that could carry
it to an address the model picks also has to ask. A web page can tell the model to leak what it read; it cannot press
Approve. What this does not protect against is written down in [docs/security.md](docs/security.md).

**The wake word has two stages.** One threshold trades missed wakes for false ones. Here a confident score wakes at
once, and an uncertain one asks whisper whether the name was really said in the last two seconds. The wake model itself
is openWakeWord's pretrained `hey_jarvis`; the second stage, the pre-roll and the interruption logic are this project's.

**Simple commands skip the model.** "Pause", "set a timer for ten minutes" and "what time is it" are matched locally and
answered without one, even with no internet.

**Failover stops at the first word.** Providers are tried in order, but only until one starts to answer. Switching after
that would repeat or contradict what you already heard.

## Customise it

Settings live in one commented file, [config.example.toml](config.example.toml): models, voice, the command key,
which tools ask. A misspelt setting stops the start with a message that names it. The other settings, such as hotkeys and
speech engines, are in [docs/configuration.md](docs/configuration.md).

Adding a tool is one function and one entry in a list: [docs/adding-a-tool.md](docs/adding-a-tool.md). To call it
something else, change its name and wake word in the settings ([docs/configuration.md](docs/configuration.md)).

## Status

Version 0.1, a young project. What has been checked, on one laptop (Core i9-14900HX, RTX 4060 with 8 GB, Windows 11):

- The test suite passes, including real browser runs against a local test site.
- `scripts/voice_check.py` plays synthetic voices through the real wake word and speech recognition: 13 or 14 of
  15 commands come out exact (the miss is always "lofi"), and its own voice woke it 0 times in 3, with whisper `base.en`
  on the CPU. On the GPU, with `large-v3-turbo`, 15 of 15. That is a regression check with clean audio, not a measure of a
  noisy room.
- The whole app with a synthetic voice on a virtual audio cable: wake word, a question to the model with the answer read
  aloud, a command without the key, interrupting it, and the card that asks before button names are sent. For a question with
  a local answer, speech began about 1.3 s after the last word, which includes the 0.9 s of silence that ends a turn.
- On the CPU, voice was ready about 6 seconds after the start, and Kokoro took about 0.3 s per second of speech.
- `scripts/model_check.py` asks for eight things and checks which tool the model picks. Groq (`gpt-oss-120b`) and an
  OpenRouter free model got every request right that their free limits let through: 6 of 8 each, the other 2 were refused
  for the rate limit. If you use a free tier, add a second provider.
- Ollama with `qwen3:8b` and a 16k context: 7 of 8 with 80% of the model on the GPU, 8 to 65 s a request. On the CPU alone 6 of
  8, 36 to 129 s. Both times it read the window's title instead of its text.
- A fresh clone installed in about 3 minutes, and `jarvis setup` finished against that model.
- Voice control: `scripts/control_check.py` passes on real Chrome windows, with real typing. With the key held in the whole
  app, a command was done 0.3 to 0.9 s after letting go of it, on the GPU and on the CPU. The VS Code commands passed in
  a real VS Code window, and "show me how" led through real Excel and File Explorer with rings in the right places.
- The GPU set-up in [docs/install.md](docs/install.md), from a fresh clone.

Not checked yet: the command key on other keyboards, languages other than English for the
wake word and local commands, other people's microphones. Windows only for now: hotkeys, screen reading and media control use
Windows interfaces. Reports are welcome.

## Project layout

```
src/jarvis/
  core/     model client, agent loop, gate, MCP
  voice/    microphone, wake word, speech recognition, speech
  skills/   what it can do: apps, browser, screen, timers, web
  control/  voice control of windows, text and VS Code
  ui/       panel, orb, tray (PySide6)
  win/      keyboard shortcuts, GPU governor, crash supervisor
scripts/    voice check, model check, README pictures
tests/
```

```powershell
.venv\Scripts\python -m pip install -e ".[voice,mcp,dev]"
.venv\Scripts\python -m pytest -n 4
```

## Credits and licence

MIT, see [LICENSE](LICENSE). It stands on [openWakeWord](https://github.com/dscripka/openWakeWord),
[faster-whisper](https://github.com/SYSTRAN/faster-whisper), [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M) through
[kokoro-onnx](https://github.com/thewh1teagle/kokoro-onnx), [Playwright](https://playwright.dev) and
[Qt](https://doc.qt.io/qtforpython-6/). Models are downloaded, not included, and have their own terms: openWakeWord's
pretrained models are CC BY-NC-SA 4.0, so commercial use needs a wake model of your own. Details:
[docs/install.md](docs/install.md#licences-of-what-gets-downloaded).
