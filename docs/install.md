# Installing

The [quick start](../README.md#quick-start) is enough for most computers. This page covers the rest.

## Parts

| Install | Adds |
|---|---|
| `pip install -e .` | the panel, typing, every tool |
| `.[voice]` | microphone, wake word, speech recognition, speech |
| `.[mcp]` | tools from MCP servers |
| `.[gpu]` | NVIDIA libraries for the voice models |

Settings, models, logs and the audit file live in `%LOCALAPPDATA%\jarvis`. Set `JARVIS_HOME` to use another folder.
To uninstall, run `.venv\Scripts\jarvis autostart off` (and `vscode --remove` if you installed the extension), then delete that folder and the virtual environment.

## NVIDIA GPU

Optional. With one, `whisper_model = "auto"` uses `large-v3-turbo` instead of `base.en`.

```powershell
.venv\Scripts\python -m pip install -e ".[voice,mcp,gpu]"
.venv\Scripts\python -m pip uninstall -y onnxruntime
.venv\Scripts\python -m pip install --force-reinstall --no-deps "onnxruntime-gpu<1.27"
```

The swap is needed because kokoro-onnx installs the CPU build of onnxruntime, and the two builds share one folder. From 1.27 on
it needs CUDA 13, and speech recognition here uses CUDA 12: with a newer one Kokoro quietly runs on the CPU. cuDNN is
pinned to 9.10 because 9.27 failed on Kokoro's convolutions. If a library is missing, the log says which one and the voice
runs on the CPU instead.

The governor watches video memory. When a game or another program needs it, the voice models are unloaded, and they come back
when there is room.

## Ollama

Ollama gives a model only about 4,000 tokens of memory on a computer with less than 24 GB of video memory, and drops what does
not fit without saying so. A long conversation then loses its beginning. Raise it in the Ollama app's settings, or for your user:

```powershell
[Environment]::SetEnvironmentVariable("OLLAMA_CONTEXT_LENGTH", "16384", "User")     # then quit Ollama and start it again
```

More needs more memory. If you cannot spare it, set `context_chars = 9000` under `[assistant]` instead: the app then drops the
oldest turns itself, and the instructions always stay.

`.venv\Scripts\python scripts\model_check.py --url http://localhost:11434/v1 --model qwen3:8b` tells you whether a model picks the right tools.
Nothing is opened or played while it runs.

## When something does not work

Run `.venv\Scripts\jarvis doctor` first. It names the part and the fix.

| You see | Usual cause |
|---|---|
| Voice is off, `Invalid device` or `MME error 1` | Microphone access: Settings > Privacy & security > Microphone > let desktop apps access it. Microsoft Store Python has its own switch; use python.org Python. |
| It hears you but answers slowly | The model. Choose a faster one, or set `voice_model` for spoken turns. |
| "cannot use tools" in the log | The model has no tool calling. Pick one that does. |
| It misses the wake word | Speak from closer, or set `keep_clips = true` for a day and listen to the near misses in the `clips` folder. |
| It vanished | `app.log` and `crash.log` in the settings folder. After a native crash it restarts by itself, up to four times in ten minutes. |

## Licences of what gets downloaded

This repository contains no models. On first use the app downloads:

| What | Licence |
|---|---|
| openWakeWord pretrained models (`hey_jarvis`) | CC BY-NC-SA 4.0: not for commercial use |
| Two community "jarvis" wake helpers | MIT |
| whisper models | MIT |
| Kokoro-82M voice | Apache 2.0 |

Among the libraries, PySide6 is LGPL, and Kokoro's text-to-phoneme step uses espeak-ng, which is GPL 3. pip
installs them separately. If you package the app into one installer, read those licences first.
