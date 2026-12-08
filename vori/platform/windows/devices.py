"""Device changes — Windows, `IMMNotificationClient`'s default-device callback
(§1.2, §2.11.7).

**This service, not the audio service, owns "what is the current
device"** (`DeviceChanges`'s docstring, FR-32) — `windows/audio.py`
(T2.5+) asks this module rather than resolving a device itself.
The COM binding lives entirely inside `_real_api()`, built lazily so that
importing this module — on a machine with no `comtypes` installed, which
is every machine it is unit-tested on — never touches COM at all.
`WindowsDeviceChanges` itself knows nothing about COM: it is handed
anything satisfying `_ImmApi` (`current_pair`, `start`, `stop`), and the
fake the unit tests drive it against is the same shape `_real_api()`
builds. The COM interface layout (`IMMDeviceEnumerator`,
`IMMNotificationClient`, `IPropertyStore`, the CLSID/IID GUIDs) is written
from the public Windows Core Audio APIs documentation, and was first run
against real hardware on a Snapdragon X Elite laptop
(scripts/test_windows_devices_com.py).

`comtypes` ships in both Windows requirement sets since then (before, this
service was never selected and every device read as "default"). So a COM
failure must cost the identity, never the session: `verify()` asks for the
pair once before the selector accepts this service (a build or verify
failure leaves it absent, which is exactly the old behaviour), and after
that `current()` answers a raise with an empty pair and `start()` with no
notifications. The one thing no `except` can catch is Windows calling a
vtable slot we did not declare, which is why `IMMNotificationClient` is
declared in full, in the header's order.
"""
from __future__ import annotations

import sys
import threading
from typing import Callable, Protocol

from ...capability import Availability
from .. import services as S
from ..services import DevicePair, DeviceRef

# `PKEY_AudioEndpoint_FormFactor`, the endpoint's own statement of what kind
# of transducer it is (mmdeviceapi.h `EndpointFormFactor`). The built-in
# speakers of a laptop are `Speakers`; the headphone jack and a headset are
# not. Windows writes it under the endpoint's key in the MMDevices registry
# tree as a REG_DWORD named "<fmtid>,<pid>", which can be read without COM
# and without elevation.
_FORM_FACTOR_VALUE = "{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},0"
_MMDEVICES_RENDER = (r"SOFTWARE\Microsoft\Windows\CurrentVersion"
                     r"\MMDevices\Audio\Render")
_FF_SPEAKERS, _FF_HEADPHONES, _FF_HANDSET, _FF_HEADSET = 1, 3, 6, 5
_FF_DISPLAY_AUDIO = 9       # HDMI / DisplayPort: a monitor or TV's speakers


def loudspeaker_from_form_factor(form_factor: int | None) -> bool | None:
    """`DeviceRef.loudspeaker` for a Windows render endpoint (ADR 0035).

    Speakers and a display's audio put sound into the room; headphones, a
    headset and a handset sit on the ear. Line-level, S/PDIF, remote and
    unknown outputs could be either (a line out feeds a speaker or a
    headphone amp), so they are `None` and `coupling.detect()` measures,
    exactly as for a Bluetooth output on the Mac. The name is never read.
    """
    if form_factor in (_FF_SPEAKERS, _FF_DISPLAY_AUDIO):
        return True
    if form_factor in (_FF_HEADPHONES, _FF_HEADSET, _FF_HANDSET):
        return False
    return None


def endpoint_form_factor(endpoint_id: str, read=None) -> int | None:
    """The endpoint's `EndpointFormFactor`, or None when it cannot be read.

    `endpoint_id` is the IMMDevice id, `{0.0.0.00000000}.{guid}`; the registry
    keys on the trailing guid. `read(subkey, value)` is the registry seam the
    tests replace; the real one opens HKLM read-only.
    """
    guid = endpoint_id.rsplit(".", 1)[-1] if endpoint_id else ""
    if not guid.startswith("{"):
        return None
    if read is None:
        read = _read_registry_dword
    try:
        value = read(f"{_MMDEVICES_RENDER}\\{guid}\\Properties",
                     _FORM_FACTOR_VALUE)
    except Exception:           # noqa: BLE001 — a missing key is "unknown"
        return None
    return value if isinstance(value, int) else None


def _read_registry_dword(subkey: str, value: str) -> int | None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey) as key:
        data, kind = winreg.QueryValueEx(key, value)
    return data if kind == winreg.REG_DWORD else None

id = "immnotification"
service = S.DEVICE_CHANGES


class _ImmApi(Protocol):
    def current_pair(self) -> DevicePair: ...
    def start(self, on_change: Callable[[], None]) -> None: ...
    def stop(self) -> None: ...


def available() -> Availability:
    if sys.platform != "win32":
        return Availability.no(
            f"windows.devices only runs on Windows (this is {sys.platform})")
    try:
        import comtypes  # noqa: F401
    except ImportError as e:
        return Availability.no(f"comtypes is not installed: {e}")
    return Availability.yes()


def build() -> "WindowsDeviceChanges":
    return WindowsDeviceChanges(_real_api())


class WindowsDeviceChanges:
    id = id

    def __init__(self, api: _ImmApi):
        self._api = api
        self._started = False

    def verify(self) -> Availability:
        """Ask for the pair once before the selector accepts this service.
        A binding that cannot is rejected here and the service stays absent
        — every device "default", as before comtypes shipped. No default
        device of either kind is an answer, not a fault."""
        try:
            self._api.current_pair()
        except Exception as e:      # noqa: BLE001 — any COM failure is a "no"
            return Availability.no(f"IMMDeviceEnumerator failed: {e!r}")
        return Availability.yes()

    def start(self, on_change: Callable[[], None]) -> None:
        if not self._started:
            try:
                self._api.start(on_change)
            except Exception as e:  # noqa: BLE001 — identity without a watch
                # The pair is still answered on demand; only the push on a
                # default-device change is lost, as it was before.
                from ... import ui
                ui.event(ui.KIND_NOTICE,
                         f"  [devices] change notifications unavailable: {e!r}",
                         ui.DEBUG)
                return
            self._started = True

    def stop(self) -> None:
        if self._started:
            self._started = False
            try:
                self._api.stop()
            except Exception:       # noqa: BLE001 — shutting down regardless
                pass

    def current(self) -> DevicePair:
        try:
            return self._api.current_pair()
        except Exception as e:      # noqa: BLE001 — never raises (devices.current)
            return DevicePair(why=f"IMMDeviceEnumerator failed: {e!r}")

    def available(self) -> S.DeviceListing:
        return S.DeviceListing(
            supported=False,
            why="choosing a device is not available on this platform yet")


# ---------------------------------------------------------------------------
# The COM binding — never imported, never exercised, on anything but real
# Windows with comtypes installed. See the module docstring.
# ---------------------------------------------------------------------------

_CLSID_MMDeviceEnumerator = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
_IID_IMMDeviceEnumerator = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
_IID_IMMNotificationClient = "{7991EEC9-7E89-4D85-8390-6C703CEC60C0}"
_IID_IMMDevice = "{D666063F-1587-4E43-81F1-B948E807363F}"
_IID_IPropertyStore = "{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}"
_PKEY_Device_FriendlyName = ("{A45C254E-DF1C-4EFD-8020-67D146A850E0}", 14)

_eRender, _eCapture = 0, 1
_eConsole = 0


def _real_api() -> _ImmApi:
    import ctypes
    import comtypes
    from comtypes import COMMETHOD, GUID, HRESULT, COMObject, IUnknown
    from ctypes import POINTER, Structure, c_ushort, c_void_p, c_wchar_p
    from ctypes.wintypes import DWORD

    class PROPERTYKEY(Structure):
        _fields_ = [("fmtid", GUID), ("pid", DWORD)]

    class PROPVARIANT(Structure):
        # 24 bytes on 64-bit Windows: the type tag, three reserved words,
        # then a 16-byte union of which only the VT_LPWSTR pointer is read.
        _fields_ = [("vt", c_ushort), ("_r1", c_ushort), ("_r2", c_ushort),
                    ("_r3", c_ushort), ("pwszVal", c_void_p),
                    ("_pad", c_void_p)]

    _VT_LPWSTR = 31

    class IPropertyStore(IUnknown):
        _iid_ = GUID(_IID_IPropertyStore)
        _methods_ = [
            COMMETHOD([], HRESULT, "GetCount"),
            COMMETHOD([], HRESULT, "GetAt"),
            COMMETHOD([], HRESULT, "GetValue",
                      (["in"], POINTER(PROPERTYKEY), "key"),
                      (["out"], POINTER(PROPVARIANT), "pv")),
            COMMETHOD([], HRESULT, "SetValue"),
            COMMETHOD([], HRESULT, "Commit"),
        ]

    class IMMDevice(IUnknown):
        _iid_ = GUID(_IID_IMMDevice)
        # Activate and GetState are declared for their vtable slot alone,
        # which is why Activate's parameters are left off: never called.
        _methods_ = [
            COMMETHOD([], HRESULT, "Activate"),
            COMMETHOD([], HRESULT, "OpenPropertyStore",
                      (["in"], DWORD, "stgmAccess"),
                      (["out"], POINTER(POINTER(IPropertyStore)), "ppProperties")),
            COMMETHOD([], HRESULT, "GetId",
                      (["out"], POINTER(c_wchar_p), "ppstrId")),
            COMMETHOD([], HRESULT, "GetState",
                      (["out"], POINTER(DWORD), "pdwState")),
        ]

    class IMMNotificationClient(IUnknown):
        # Windows calls into these, so unlike the interfaces above every
        # slot must be real and in mmdeviceapi.h's order: a missing one is a
        # jump through a garbage pointer on the next device change.
        # PROPERTYKEY (20 bytes) is passed by value, which both 64-bit
        # Windows ABIs (x64, ARM64) lower to a pointer; it is never read.
        _iid_ = GUID(_IID_IMMNotificationClient)
        _methods_ = [
            COMMETHOD([], HRESULT, "OnDeviceStateChanged",
                      (["in"], c_wchar_p, "pwstrDeviceId"),
                      (["in"], DWORD, "dwNewState")),
            COMMETHOD([], HRESULT, "OnDeviceAdded",
                      (["in"], c_wchar_p, "pwstrDeviceId")),
            COMMETHOD([], HRESULT, "OnDeviceRemoved",
                      (["in"], c_wchar_p, "pwstrDeviceId")),
            COMMETHOD([], HRESULT, "OnDefaultDeviceChanged",
                      (["in"], DWORD, "flow"),
                      (["in"], DWORD, "role"),
                      (["in"], c_wchar_p, "pwstrDefaultDeviceId")),
            COMMETHOD([], HRESULT, "OnPropertyValueChanged",
                      (["in"], c_wchar_p, "pwstrDeviceId"),
                      (["in"], c_void_p, "key")),
        ]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID(_IID_IMMDeviceEnumerator)
        _methods_ = [
            COMMETHOD([], HRESULT, "EnumAudioEndpoints"),
            COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint",
                      (["in"], DWORD, "dataFlow"),
                      (["in"], DWORD, "role"),
                      (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint")),
            COMMETHOD([], HRESULT, "GetDevice",
                      (["in"], c_wchar_p, "pwstrId"),
                      (["out"], POINTER(POINTER(IMMDevice)), "ppDevice")),
            COMMETHOD([], HRESULT, "RegisterEndpointNotificationCallback",
                      (["in"], POINTER(IMMNotificationClient), "pClient")),
            COMMETHOD([], HRESULT, "UnregisterEndpointNotificationCallback",
                      (["in"], POINTER(IMMNotificationClient), "pClient")),
        ]

    class _NotificationClient(COMObject):
        _com_interfaces_ = [IMMNotificationClient]

        def __init__(self, on_default_changed):
            super().__init__()
            self._on_default_changed = on_default_changed

        # Called on a Windows worker thread. Nothing may raise back into
        # COM, and the session's handler is not ours to vouch for.
        def OnDefaultDeviceChanged(self, flow, role, device_id):
            if role == _eConsole:
                try:
                    self._on_default_changed()
                except Exception:   # noqa: BLE001
                    pass

        def OnDeviceStateChanged(self, device_id, new_state):
            pass

        def OnDeviceAdded(self, device_id):
            pass

        def OnDeviceRemoved(self, device_id):
            pass

        def OnPropertyValueChanged(self, device_id, key):
            pass

    # Every thread that calls COM must have joined an apartment, and
    # `current()` is asked from whichever thread wants the pair. Multi-
    # threaded where we get to choose; a thread already in a single-threaded
    # apartment (RPC_E_CHANGED_MODE) is fine as it is.
    joined = threading.local()

    def _join_apartment() -> None:
        if getattr(joined, "done", False):
            return
        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except OSError:
            pass
        joined.done = True

    def _enumerator():
        # A fresh enumerator per call, in the caller's apartment, rather
        # than one shared across threads it was never marshalled to.
        _join_apartment()
        return comtypes.CoCreateInstance(
            GUID(_CLSID_MMDeviceEnumerator), interface=IMMDeviceEnumerator)

    def _name_of(device) -> str:
        try:
            store = device.OpenPropertyStore(0)         # STGM_READ
            key = PROPERTYKEY(GUID(_PKEY_Device_FriendlyName[0]),
                              _PKEY_Device_FriendlyName[1])
            pv = store.GetValue(ctypes.byref(key))
            try:
                if pv.vt == _VT_LPWSTR and pv.pwszVal:
                    return ctypes.wstring_at(pv.pwszVal)
                return ""
            finally:
                ctypes.oledll.ole32.PropVariantClear(ctypes.byref(pv))
        except Exception:   # noqa: BLE001 — a label, never worth a failure
            return ""

    def _ref_of(device, *, output: bool = False) -> DeviceRef:
        dev_id = device.GetId()
        loudspeaker = (loudspeaker_from_form_factor(endpoint_form_factor(dev_id))
                       if output else None)
        return DeviceRef(id=dev_id, name=_name_of(device) or dev_id,
                         loudspeaker=loudspeaker)

    class _Real:
        def __init__(self):
            _enumerator()       # fail at build, not at first use
            self._watch = None
            self._client = None

        def current_pair(self) -> DevicePair:
            output = input_ = None
            why = ""
            enum = _enumerator()
            try:
                dev = enum.GetDefaultAudioEndpoint(_eRender, _eConsole)
                output = _ref_of(dev, output=True)
            except comtypes.COMError:
                why = "no default output device"
            try:
                dev = enum.GetDefaultAudioEndpoint(_eCapture, _eConsole)
                input_ = _ref_of(dev)
            except comtypes.COMError:
                why = why or "no default input device"
            return DevicePair(input=input_, output=output, why=why)

        def start(self, on_change) -> None:
            enum = _enumerator()
            client = _NotificationClient(on_change)
            enum.RegisterEndpointNotificationCallback(client)
            self._watch, self._client = enum, client

        def stop(self) -> None:
            if self._client is not None:
                _join_apartment()
                self._watch.UnregisterEndpointNotificationCallback(self._client)
                self._watch = self._client = None

    return _Real()
