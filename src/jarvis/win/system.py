"""This computer's own state: battery, CPU, memory, GPU. Every reading is optional, so a missing sensor says so
instead of failing the answer."""
from __future__ import annotations

import logging

log = logging.getLogger("desk.system")


def battery() -> dict | None:
    import psutil
    b = psutil.sensors_battery()
    if b is None:
        return None
    left = b.secsleft if isinstance(b.secsleft, int) and b.secsleft > 0 else None
    return {"percent": round(b.percent), "plugged": bool(b.power_plugged), "left_s": left}


def cpu_ram() -> dict:
    import psutil
    m = psutil.virtual_memory()
    return {"cpu": round(psutil.cpu_percent(interval=0.3)), "ram_used_gb": round(m.used / 2**30, 1),
            "ram_total_gb": round(m.total / 2**30, 1)}


def gpu() -> dict | None:
    """The first NVIDIA GPU: temperature, memory, load. None when there is no driver/GPU."""
    try:
        import pynvml
        pynvml.nvmlInit()
    except Exception as e:  # noqa: BLE001  no NVIDIA driver
        log.info("gpu reading unavailable: %s", e)
        return None
    try:                                                  # init/shutdown pair: NVML counts them
        h = pynvml.nvmlDeviceGetHandleByIndex(0)
        mem = pynvml.nvmlDeviceGetMemoryInfo(h)
        return {"temp_c": pynvml.nvmlDeviceGetTemperature(h, pynvml.NVML_TEMPERATURE_GPU),
                "used_mb": mem.used // 2**20, "total_mb": mem.total // 2**20,
                "free_mb": mem.free // 2**20, "load": pynvml.nvmlDeviceGetUtilizationRates(h).gpu}
    except Exception as e:  # noqa: BLE001
        log.info("gpu reading failed: %s", e)
        return None
    finally:
        pynvml.nvmlShutdown()


def hm(seconds: int) -> str:
    h, m = divmod(seconds // 60, 60)
    return f"{h} hour{'s' if h != 1 else ''} {m} minutes" if h else f"{m} minutes"


def reply(what: str, read=None) -> str:
    """One spoken line for what in {"battery", "cpu", "ram", "gpu", "all"}. read: injectable readers (tests)."""
    read = read or {"battery": battery, "cpu_ram": cpu_ram, "gpu": gpu}
    parts = []
    if what in ("battery", "all"):
        b = read["battery"]()
        if b is None:
            parts.append("I can't read a battery on this computer.")
        elif b["plugged"]:
            parts.append(f"Battery {b['percent']}%, plugged in.")
        else:
            parts.append(f"Battery {b['percent']}%" + (f", about {hm(b['left_s'])} left." if b["left_s"] else "."))
    if what in ("cpu", "ram", "all"):
        c = read["cpu_ram"]()
        if what in ("cpu", "all"):
            parts.append(f"CPU at {c['cpu']}%.")
        if what in ("ram", "all"):
            parts.append(f"Memory {c['ram_used_gb']} of {c['ram_total_gb']} GB in use.")
    if what in ("gpu", "all"):
        g = read["gpu"]()
        parts.append("I can't read the GPU right now." if g is None else
                     f"GPU {g['temp_c']} degrees, {g['load']}% busy, {g['used_mb'] / 1024:.1f} of "
                     f"{g['total_mb'] / 1024:.0f} GB of video memory used.")
    return " ".join(parts)
