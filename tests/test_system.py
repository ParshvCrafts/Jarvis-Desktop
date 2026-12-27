"""GPU readings after a sleep: the driver library fails, nvidia-smi answers."""
import subprocess

from jarvis.win import system


def test_nvidia_smi_answers_when_the_driver_library_does_not_and_is_not_run_on_every_tick(monkeypatch):
    runs, now = [], [100.0]

    def broken():
        raise RuntimeError("Unknown Error")

    def smi(cmd, **_k):
        runs.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="44, 2560, 8188, 5628, 3\n")
    monkeypatch.setattr(system, "_gpu", {"why": "", "at": -1e9, "last": None})
    monkeypatch.setattr(system, "_nvml", broken)
    monkeypatch.setattr(system.subprocess, "run", smi)
    want = {"temp_c": 44, "used_mb": 2560, "total_mb": 8188, "free_mb": 5628, "load": 3}
    assert system.gpu(lambda: now[0]) == want
    now[0] += 5
    assert system.gpu(lambda: now[0]) == want and len(runs) == 1
    now[0] += 11
    system.gpu(lambda: now[0])
    assert len(runs) == 2


def test_no_nvidia_card_is_none(monkeypatch):
    def missing(*_a, **_k):
        raise FileNotFoundError("nvidia-smi")
    monkeypatch.setattr(system, "_gpu", {"why": "", "at": -1e9, "last": None})
    monkeypatch.setattr(system, "_nvml", missing)
    monkeypatch.setattr(system.subprocess, "run", missing)
    assert system.gpu() is None
