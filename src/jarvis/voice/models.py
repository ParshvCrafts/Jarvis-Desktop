"""Where models run and where they come from. Everything downloaded is pinned by checksum."""
from __future__ import annotations

import ctypes
import hashlib
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger("desk.voice")

KOKORO_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
KOKORO = {"kokoro-v1.0.onnx": "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5",
          "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"}
# hey_jarvis scores a bare "Jarvis" (no "hey") 0.00 about half the time. Two community openWakeWord heads trained on
# "jarvis" (MIT) only ASK for the second-stage check, they never wake on their own: by itself the better one wakes
# falsely 9 times an hour.
HELPERS_URL = "https://raw.githubusercontent.com/fwartner/home-assistant-wakewords-collection/main/en/jarvis/"
HELPERS = {"jarvis_v1.onnx": "32171d04d3e4b6fdb8907412ab060c486a2b0a8bc6cff0703212a812b5dd5056",
           "djar_vis.onnx": "f44708552c9176fd66eecda9cb688d72e5b23423fcaf26fddb23b1955ca34d87"}
# openWakeWord's own files, in its package folder. Its downloader writes straight to the final name and never looks again, so
# closing the app during the first start would leave half a file and no voice for good.
WAKE_URL = "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/"
WAKE_BASE = {"embedding_model.onnx": "70d164290c1d095d1d4ee149bc5e00543250a7316b59f31d056cff7bd3075c1f",
             "melspectrogram.onnx": "ba2b0e0f8b7b875369a2c89cb13360ff53bac436f2895cced9f479fa65eb176f",
             "silero_vad.onnx": "a35ebf52fd3ce5f1469b2a36158dba761bc47b973ea3382b3186ca15b1f5af28"}
WAKE_WORDS = {"alexa_v0.1.onnx": "6ff566a01d12670e8d9e3c59da32651db1575d17272a601b7f8a39283dfbae3e",
              "hey_jarvis_v0.1.onnx": "94a13cfe60075b132f6a472e7e462e8123ee70861bc3fb58434a73712ee0d2cb",
              "hey_mycroft_v0.1.onnx": "c2a311e8fa1338de89c31b3b46dc4dffd4af2f9a8d6ddead48893c2d301b1f18",
              "hey_rhasspy_v0.1.onnx": "5a9b3ed3be2910e35780e097905aa9f35a9c10038df47914cf2b3ec4d670f6ea",
              "timer_v0.1.onnx": "371e44535470a29248b3b8f1bbbbaf2525c86417fd8f75c67fcf02ae0b9626df",
              "weather_v0.1.onnx": "8441da8e746899e8d969528d5bad5651cdd563079c05962788f77753041f60e7"}
CUDA_DLLS = ("cudart64_12.dll", "cublas64_12.dll", "cudnn64_9.dll", "cudnn_ops64_9.dll")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def download(url: str, path: Path, sha: str, progress: Callable[[int, int], None] = lambda done, total: None) -> None:
    """Fetch one file next to its final place, check it, then move it in: a broken download never looks complete."""
    import httpx
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    with httpx.stream("GET", url, follow_redirects=True, timeout=30) as r:
        r.raise_for_status()
        total, done = int(r.headers.get("content-length", 0)), 0
        with part.open("wb") as f:
            for block in r.iter_bytes(1 << 18):
                f.write(block)
                done += len(block)
                progress(done, total)
    if sha256(part) != sha:
        part.unlink()
        raise ValueError(f"{path.name}: the download does not match its checksum")
    part.replace(path)


def kokoro_ready(folder: Path) -> bool:
    return all((folder / name).exists() for name in KOKORO)


def fetch_kokoro(folder: Path, progress: Callable[[str, int, int], None] = lambda name, done, total: None) -> None:
    for name, sha in KOKORO.items():
        if not (folder / name).exists():
            download(KOKORO_URL + name, folder / name, sha, lambda d, t, n=name: progress(n, d, t))


def fetch_wake(folder: Path, wake_model: str = "") -> None:
    """What openWakeWord needs, and the model of this name when it is one of its own. A file that is not right is fetched
    again."""
    name = wake_model.replace(" ", "_")
    wanted = WAKE_BASE | {f: sha for f, sha in WAKE_WORDS.items() if name and name in f}
    for f, sha in wanted.items():
        if not (folder / f).exists() or sha256(folder / f) != sha:
            log.info("downloading the wake word file %s", f)
            download(WAKE_URL + f, folder / f, sha)


def wake_helpers(folder: Path, fetch: bool = True) -> list[str]:
    """Paths of the helper heads. A failed fetch only means no helpers: the wake word works without them."""
    out = []
    for name, sha in HELPERS.items():
        path = folder / name
        try:
            if not path.exists() and fetch:
                download(HELPERS_URL + name, path, sha)
            if path.exists() and sha256(path) == sha:
                out.append(str(path))
            elif path.exists():
                log.warning("wake helper %s does not match its checksum: not used", name)
        except Exception as e:  # noqa: BLE001
            log.info("wake helper %s unavailable: %s", name, e)
    return out


def use_cuda_wheels() -> None:
    """Put the nvidia-* wheel DLL folders on PATH before onnxruntime and ctranslate2 load. cuDNN loads its
    sub-libraries by plain name later, so add_dll_directory alone is not enough."""
    bins = [str(p) for p in (Path(sys.prefix) / "Lib" / "site-packages" / "nvidia").glob("*/bin") if p.is_dir()]
    if bins and os.name == "nt":
        os.environ["PATH"] = os.pathsep.join(bins) + os.pathsep + os.environ.get("PATH", "")
        for b in bins:
            os.add_dll_directory(b)


def cuda_ready() -> bool:
    """True when speech recognition can run on the GPU. ctranslate2 kills the whole process (there is no exception to
    catch) when it sees a GPU but cannot load cuDNN, so look before asking for it."""
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() < 1:
            return False
    except Exception:  # noqa: BLE001
        return False
    if os.name != "nt":
        return True
    for name in CUDA_DLLS:
        try:
            ctypes.WinDLL(name)
        except OSError:
            log.warning("a GPU was found but %s is missing: speech recognition runs on the CPU (see docs/install.md)",
                        name)
            return False
    return True
