# Settings

`%LOCALAPPDATA%\jarvis\config.toml` (the tray menu opens the folder). Start from
[config.example.toml](../config.example.toml) or run `jarvis setup`. Restart the app after a change. A setting that does
not exist or has the wrong type stops the start with a message naming it.

Keys never go in this file. Put them in `.env` next to it and write the variable's name in `api_key_env`. For an MCP server write
`env = { API_TOKEN = "$MY_TOKEN" }`: a value that starts with `$` is taken from `.env`.

## `[assistant]`

| Setting | Default | Meaning |
|---|---|---|
| `name` | `"Jarvis"` | what it calls itself |
| `home` | `""` | your city, for the weather |
| `units` | `"metric"` | `metric` or `imperial` |
| `persona` | `""` | extra instructions for the model: tone, language, facts about you |
| `theme` | `"dark"` | `dark`, `light` or `auto` at the first start; the panel remembers your choice after that |
| `context_chars` | `48000` | how much conversation the model sees; the oldest turns are dropped whole |
| `talk_hotkey` | `"ctrl+alt+space"` | push to talk |
| `open_hotkey` | `"ctrl+alt+j"` | open the panel |

## `[[providers]]`

One block per model, tried in order. Any server with an OpenAI-style `/chat/completions` works: Ollama, LM Studio, vLLM,
llama.cpp, LiteLLM, Groq, OpenRouter, OpenAI.

| Setting | Default | Meaning |
|---|---|---|
| `name` | required | your label, shown in messages |
| `base_url` | required | the address, usually ending in `/v1` |
| `model` | required | the model's name there |
| `api_key_env` | `""` | the variable in `.env` that holds the key |
| `voice_model` | `""` | a faster model for spoken turns |
| `timeout` | `30` | seconds until the first piece of an answer |
| `max_tokens` | `2048` | the longest answer, hidden reasoning included |
| `tools` | `true` | `false` for a model without tool calling |
| `agent` | `false` | `true` when the address is itself an agent that keeps the conversation and runs its own tools (an OpenClaw gateway, for example). Only your new message is sent, and this app's tools are not offered to it. |
| `headers` | `{}` | extra HTTP headers |

A provider that fails is tried last for a minute; one with a refused key stays last until it works. If every provider is down
and one said "try again in a few seconds", it waits up to 15 seconds for it.

## `[voice]`

| Setting | Default | Meaning |
|---|---|---|
| `enabled` | `true` | `false`: typing only |
| `wake_word` | `true` | listen for the wake phrase (also in the tray menu) |
| `wake_model` | `"hey_jarvis"` | an [openWakeWord](https://github.com/dscripka/openWakeWord) model name, or the path of your own `.onnx` |
| `wake_name` | `"jarvis"` | the name inside the phrase, spelled as speech recognition writes it |
| `stt` | `"whisper"` | `whisper` (local) or `openai` (any `/audio/transcriptions`) |
| `whisper_model` | `"auto"` | `auto`: `large-v3-turbo` on a GPU, `base.en` on a CPU |
| `language` | `"en"` | the language you speak |
| `tts` | `"auto"` | `auto`, `kokoro` (local), `windows` (built in) or `openai` (any `/audio/speech`) |
| `voice` | `""` | a voice name of that engine, such as `af_heart` for Kokoro |
| `speed` | `1.1` | 1.0 is normal |
| `vocabulary` | `""` | names and jargon that recognition should expect |
| `api_base_url`, `api_key_env` | `""` | the server for `stt` or `tts` = `openai` |
| `stt_model`, `tts_model` | `"whisper-1"`, `"tts-1"` | its models |
| `quiet_while` | `[]` | programs such as `"dictate.exe"`: while one of them uses the microphone, this app does not listen |
| `keep_clips` | `false` | keep near misses and false wakes as WAV files, on this computer, to tune the wake word |

With `stt = "openai"` the second wake stage is off on purpose: it would send room audio to that server whenever something
sounded a little like the wake word.

To change the wake phrase, set `wake_model` and `wake_name` together. openWakeWord ships a few others and explains how to train
your own.

## `[control]`

Voice control: what it does and what it never does is in [voice-control.md](voice-control.md).

| Setting | Default | Meaning |
|---|---|---|
| `enabled` | `true` | the one switch: `false` leaves out the command key, the stop key and everything they do |
| `key` | `"RightCtrl"` | hold it and speak: `RightCtrl`, `RightShift`, `Copilot`, `Insert`, `Pause`, `F13`, `F14` or `F15` |
| `hands_free` | `true` | commands that change only the view also work after the wake word, without the key |
| `stop_key` | `"ctrl+alt+backspace"` | stops everything at once. If another program has it, voice control stays off and says so |

## `[tools]`

| Setting | Default | Meaning |
|---|---|---|
| `disabled` | `[]` | tools the model is not offered |
| `always_ask` | `[]` | tools that need your approval every time |
| `never_ask` | `[]` | tools you trust without approval. Read [security.md](security.md) first. |
| `approval_timeout` | `120` | seconds a card waits; no answer means no |
| `search` | `"duckduckgo"` | `duckduckgo` (no key, sometimes refuses), `tavily` or `searxng` |
| `search_key_env` | `"TAVILY_API_KEY"` | the variable with the Tavily key |
| `searxng_url` | `""` | your SearXNG address |
| `browser` | `"auto"` | `auto`, `chrome` or `msedge` for the `browse` tool |

Built-in tools: `open_app`, `open_url`, `play_youtube`, `media`, `timer`, `focus`, `computer_status`, `active_window`,
`screen_text`, `clipboard_text`, `weather`, `world_time`, `web_search`, `browse`.
`window_labels` is not a tool of the model. It is the card that asks before "show me how" sends the names of buttons, and it can
be listed in `disabled` or `never_ask` too.

Local commands ("pause", "set a timer for five minutes") are your own words, matched without a model, so these lists do not
apply to them.

## `[mcp.<name>]`

| Setting | Default | Meaning |
|---|---|---|
| `command`, `args`, `env` | | start a local server |
| `url` | `""` | or connect to a remote one that needs no sign-in |
| `auto_approve` | `[]` | its tools that may run without asking |

Tools appear as `<name>__<tool>`. Whatever a server returns counts as your private data. So after one MCP result, tools that
could send data out ask again, including that server's auto-approved ones. To stop that for a tool you trust fully, put its full
name in `never_ask`.

## Other files

`apps.json` in the same folder adds or hides apps: `{"notes": "C:/Tools/notes.exe", "deny": ["outlook"]}`.
`audit.jsonl` has one line per tool call: when, what, the arguments, who decided, how it ended.
