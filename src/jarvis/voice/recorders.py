"""Is another app of your choice recording right now? Windows knows which program holds an active microphone stream, so the
assistant can go quiet while you dictate, without the two apps talking to each other. Only which program it is gets read,
never audio."""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from ctypes import POINTER, byref, c_int, c_uint32, c_void_p

log = logging.getLogger("desk.recorders")
POLL_S = 0.1
CAPTURE, ACTIVE = 1, 1                    # EDataFlow.eCapture; DEVICE_STATE_ACTIVE and AudioSessionStateActive


def recorders() -> Callable[[], set[int]]:
    """A function returning the ids of the processes recording now. COM objects belong to the calling thread."""
    import comtypes
    from comtypes import CLSCTX_ALL, COMMETHOD, GUID, HRESULT, IUnknown

    def gap(n):                           # vtable slots this module never calls
        return [COMMETHOD([], HRESULT, f"unused{i}") for i in range(n)]

    def out(name, kind, *before):
        return COMMETHOD([], HRESULT, name, *before, (["out"], POINTER(kind)))

    class Session(IUnknown):              # IAudioSessionControl2
        _iid_ = GUID("{bfb7ff88-7239-4fc9-8fa2-07c950be9c6d}")
        _methods_ = [out("GetState", c_int)] + gap(10) + [out("GetProcessId", c_uint32)]

    class Sessions(IUnknown):             # IAudioSessionEnumerator
        _iid_ = GUID("{E2F5BB11-0570-40CA-ACDD-3AA01277DEE8}")
        _methods_ = [out("GetCount", c_int), out("GetSession", POINTER(IUnknown), (["in"], c_int))]

    class Manager(IUnknown):              # IAudioSessionManager2
        _iid_ = GUID("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")
        _methods_ = gap(2) + [out("GetSessionEnumerator", POINTER(Sessions))]

    class Device(IUnknown):               # IMMDevice
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [out("Activate", POINTER(IUnknown), (["in"], POINTER(GUID)), (["in"], c_uint32), (["in"], c_void_p))]

    class Devices(IUnknown):              # IMMDeviceCollection
        _iid_ = GUID("{0BD7A1BE-7A1A-44DB-8397-CC5392387B5E}")
        _methods_ = [out("GetCount", c_uint32), out("Item", POINTER(Device), (["in"], c_uint32))]

    class Enumerator(IUnknown):           # IMMDeviceEnumerator
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [out("EnumAudioEndpoints", POINTER(Devices), (["in"], c_int), (["in"], c_uint32))]

    comtypes.CoInitialize()
    enum = comtypes.CoCreateInstance(GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"), Enumerator, CLSCTX_ALL)

    def now() -> set[int]:
        pids, mics = set(), enum.EnumAudioEndpoints(CAPTURE, ACTIVE)
        for i in range(mics.GetCount()):
            manager = mics.Item(i).Activate(byref(Manager._iid_), CLSCTX_ALL, None).QueryInterface(Manager)
            sessions = manager.GetSessionEnumerator()
            for j in range(sessions.GetCount()):
                s = sessions.GetSession(j).QueryInterface(Session)
                if s.GetState() == ACTIVE:
                    pids.add(s.GetProcessId())
        return pids
    return now


class QuietWhile:
    """busy: one of these programs (exe names) is recording. If Windows cannot say, busy stays False: the assistant listens
    as it would without this setting, and the log says why."""

    def __init__(self, apps: Iterable[str], exe_of: Callable[[int], str], recorders: Callable = recorders):
        self.apps = {a.lower() if a.lower().endswith(".exe") else a.lower() + ".exe" for a in apps}
        self.exe_of, self.recorders = exe_of, recorders
        self.busy = False
        self.works = True
        self.stopping = threading.Event()

    def tick(self, now: Callable[[], set[int]]) -> None:
        busy = any(self.exe_of(pid) in self.apps for pid in now())
        if busy != self.busy:
            log.info("another app %s recording", "started" if busy else "stopped")
        self.busy = busy

    def run(self) -> None:
        now, wait = None, POLL_S
        while not self.stopping.wait(wait):
            try:
                now = now or self.recorders()
                self.tick(now)
                self.works, wait = True, POLL_S
            except Exception as e:  # noqa: BLE001  the audio service restarts, devices come and go
                if self.works:
                    log.warning("cannot see who is recording: %s", e)
                now, self.busy, self.works, wait = None, False, False, 5.0

    def start(self) -> None:
        if self.apps:
            threading.Thread(target=self.run, daemon=True, name="quiet-while").start()

    def stop(self) -> None:
        self.stopping.set()
