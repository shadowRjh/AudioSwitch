"""Probe: enumerate Windows audio endpoints + read default, via comtypes (no pycaw)."""
import ctypes
from ctypes import POINTER, byref, c_void_p, c_ulong, c_wchar_p, c_ushort
from comtypes import GUID, COMMETHOD, HRESULT, IUnknown, CoCreateInstance, CLSCTX_ALL

CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
IID_IMMDeviceEnumerator = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
IID_IAudioEndpointVolume = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
PKEY_Device_FriendlyName = (GUID("{A45C254E-DF1C-4EFD-8020-67D146A850E0}"), 14)
PKEY_Device_DeviceDesc = (GUID("{A45C254E-DF1C-4EFD-8020-67D146A850E0}"), 2)
PKEY_DeviceInterface_FriendlyName = (GUID("{026E516E-B814-414B-83CD-856D6FEF4822}"), 2)
PKEY_AudioEndpoint_FormFactor = (GUID("{1DA5D803-D492-4EDD-8C23-E0C0FFE1F5F9}"), 0)
PKEY_Device_EnumeratorName = (GUID("{A45C254E-DF1C-4EFD-8020-67D146A850E0}"), 24)


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", c_ulong)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", c_ushort), ("r1", c_ushort), ("r2", c_ushort), ("r3", c_ushort),
                ("v1", c_void_p), ("v2", c_void_p)]


class IPropertyStore(IUnknown):
    _iid_ = GUID("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetCount", (["out"], POINTER(c_ulong), "cProps")),
        COMMETHOD([], HRESULT, "GetAt", (["in"], c_ulong, "iProp"), (["out"], POINTER(PROPERTYKEY), "pkey")),
        COMMETHOD([], HRESULT, "GetValue", (["in"], POINTER(PROPERTYKEY), "key"), (["out"], POINTER(PROPVARIANT), "pv")),
        COMMETHOD([], HRESULT, "SetValue", (["in"], POINTER(PROPERTYKEY), "key"), (["in"], POINTER(PROPVARIANT), "pv")),
        COMMETHOD([], HRESULT, "Commit"),
    ]


class IMMDevice(IUnknown):
    _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
    _methods_ = [
        COMMETHOD([], HRESULT, "Activate", (["in"], POINTER(GUID), "iid"), (["in"], c_ulong, "dwClsCtx"),
                  (["in"], c_void_p, "pActivationParams"), (["out"], POINTER(POINTER(IUnknown)), "ppInterface")),
        COMMETHOD([], HRESULT, "OpenPropertyStore", (["in"], c_ulong, "stgmAccess"),
                  (["out"], POINTER(POINTER(IPropertyStore)), "ppProperties")),
        COMMETHOD([], HRESULT, "GetId", (["out"], POINTER(c_wchar_p), "ppstrId")),
        COMMETHOD([], HRESULT, "GetState", (["out"], POINTER(c_ulong), "pdwState")),
    ]


class IMMDeviceCollection(IUnknown):
    _iid_ = GUID("{0BD7A1BE-7A1A-44DB-8397-CC5392387B5E}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetCount", (["out"], POINTER(c_ulong), "pcDevices")),
        COMMETHOD([], HRESULT, "Item", (["in"], c_ulong, "nDevice"),
                  (["out"], POINTER(POINTER(IMMDevice)), "ppDevice")),
    ]


class IMMDeviceEnumerator(IUnknown):
    _iid_ = IID_IMMDeviceEnumerator
    _methods_ = [
        COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], c_ulong, "dataFlow"),
                  (["in"], c_ulong, "dwStateMask"), (["out"], POINTER(POINTER(IMMDeviceCollection)), "ppDevices")),
        COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], c_ulong, "dataFlow"),
                  (["in"], c_ulong, "role"), (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint")),
        COMMETHOD([], HRESULT, "GetDevice", (["in"], c_wchar_p, "pwstrId"),
                  (["out"], POINTER(POINTER(IMMDevice)), "ppDevice")),
        COMMETHOD([], HRESULT, "RegisterEndpointNotificationCallback", (["in"], c_void_p, "pClient")),
        COMMETHOD([], HRESULT, "UnregisterEndpointNotificationCallback", (["in"], c_void_p, "pClient")),
    ]


DEVICE_STATE_ACTIVE = 0x1
ERENDER, ECAPTURE = 0, 1


def propval(store, key):
    pk = PROPERTYKEY(key[0], key[1])
    pv = store.GetValue(byref(pk))
    vt = pv.vt
    if vt == 31:  # VT_LPWSTR
        return ctypes.wstring_at(pv.v1)
    if vt == 8:  # VT_BSTR
        return ctypes.wstring_at(pv.v1)
    if vt == 19:  # VT_UI4
        return int(pv.v1)
    if vt == 3:  # VT_I4
        return int(pv.v1)
    return None


def main():
    dev_enum = CoCreateInstance(CLSID_MMDeviceEnumerator, interface=IMMDeviceEnumerator, clsctx=CLSCTX_ALL)
    for flow, label in ((ERENDER, "OUTPUT"), (ECAPTURE, "INPUT")):
        coll = dev_enum.EnumAudioEndpoints(flow, DEVICE_STATE_ACTIVE)
        n = coll.GetCount()
        print(f"== {label}: {n} active endpoint(s)")
        default_id = None
        try:
            default_id = dev_enum.GetDefaultAudioEndpoint(flow, 0).GetId()
        except Exception as e:
            print("   default query failed:", e)
        for i in range(n):
            dev = coll.Item(i)
            did = dev.GetId()
            st = dev.OpenPropertyStore(0)
            name = propval(st, PKEY_Device_FriendlyName)
            desc = propval(st, PKEY_Device_DeviceDesc)
            iface = propval(st, PKEY_DeviceInterface_FriendlyName)
            enumr = propval(st, PKEY_Device_EnumeratorName)
            form = propval(st, PKEY_AudioEndpoint_FormFactor)
            mark = "*DEFAULT*" if did == default_id else ""
            print(f"  [{i}] {name!r} | desc={desc!r} | iface={iface!r} | enum={enumr!r} | form={form} {mark}")
            print(f"       id={did}")


if __name__ == "__main__":
    main()
