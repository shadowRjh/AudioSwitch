"""Windows Core Audio 设备枚举、默认设备切换与音量控制。

本模块是 AudioSwitch 的音频核心，供 GUI 轮询线程 / 热键切换动作调用。
设计约束（见 docs/CONTRACT.md 第 1 节）：

- 全部公开函数线程安全，可在任意线程调用；
- 每个线程首次调用时自动 ``CoInitializeEx(None, COINIT_APARTMENTTHREADED)``，
  用 ``threading.local()`` 只做一次，重复调用无害（忽略 RPC_E_CHANGED_MODE / S_FALSE）；
- 不在两次调用之间缓存任何 COM 指针或对象，每次调用都在当前线程重新创建、用完释放；
- 失败统一抛 :class:`AudioError`（中文可读消息），绝不把裸 COMError 抛给上层；
- 模块顶层无副作用（不建窗口、不注册热键、不主动初始化 COM 对象）。

实现路线（已在本机实测）：``IMMDeviceEnumerator`` 枚举 ACTIVE 端点，
``IPropertyStore`` 读友好名；未文档化的 ``IPolicyConfig::SetDefaultEndpoint``
一次性设置 eConsole / eMultimedia / eCommunications 三个角色（与系统"声音设置"行为一致）；
``IAudioEndpointVolume`` 读写当前默认端点的主音量。
"""

from __future__ import annotations

import ctypes
import logging
import math
import threading
from ctypes import POINTER, byref, c_float, c_int, c_long, c_ulong, c_ushort, c_void_p, c_wchar_p
from dataclasses import dataclass

import comtypes
from comtypes import CLSCTX_ALL, COMMETHOD, GUID, HRESULT, IUnknown, CoCreateInstance

logger = logging.getLogger(__name__)

__all__ = [
    "AudioError",
    "AudioDevice",
    "list_topology",
    "set_default",
    "get_volume",
    "set_volume",
]


# ---------------------------------------------------------------------------
# 对外异常与数据模型
# ---------------------------------------------------------------------------


class AudioError(Exception):
    """枚举或切换设备失败时抛出，消息为可展示给用户的中文。"""


@dataclass(frozen=True)
class AudioDevice:
    """一个音频端点（ACTIVE 状态）。"""

    id: str  # 端点 ID，如 "{0.0.0.00000000}.{...}"
    name: str  # 友好名，如 "扬声器 (Misiom-Alpha Pro)"
    kind: str  # "output" | "input"
    iface: str  # 接口/适配器友好名，如 "AMD High Definition Audio Device"、"USB"
    is_default: bool  # 是否为 eConsole 角色的默认设备
    index: int  # 在同类设备中的稳定序号，从 1 开始


# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

_CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
_IID_IMMDeviceEnumerator = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
_IID_IAudioEndpointVolume = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
# 未文档化接口：PolicyConfigClient / IPolicyConfig（Win7+ 一直可用）
_CLSID_PolicyConfig = GUID("{870AF99C-171D-4F9E-AF0D-E63DF40C2BC9}")
_IID_IPolicyConfig = GUID("{F8679F50-850A-41CF-9C72-430F290290C8}")

# PKEY_Device_FriendlyName / PKEY_DeviceInterface_FriendlyName
_PKEY_DEVICE_FRIENDLY_NAME = (GUID("{A45C254E-DF1C-4EFD-8020-67D146A850E0}"), 14)
_PKEY_DEVICEINTERFACE_FRIENDLY_NAME = (GUID("{026E516E-B814-414B-83CD-856D6FEF4822}"), 2)

_DEVICE_STATE_ACTIVE = 0x1
_STGM_READ = 0
_ERENDER = 0  # eRender，输出
_ECAPTURE = 1  # eCapture，输入

_eConsole = 0
_eMultimedia = 1
_eCommunications = 2
_ROLES = (_eConsole, _eMultimedia, _eCommunications)
_ROLE_NAMES = {
    _eConsole: "eConsole",
    _eMultimedia: "eMultimedia",
    _eCommunications: "eCommunications",
}

_VT_EMPTY = 0
_VT_BSTR = 8
_VT_LPWSTR = 31

_COINIT_APARTMENTTHREADED = 0x2
_RPC_E_CHANGED_MODE = -2147417850  # 0x80010106


# ---------------------------------------------------------------------------
# COM 结构体与接口声明（沿用 _probe/enum_probe.py 中已实测的声明）
# ---------------------------------------------------------------------------


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", c_ulong)]


class PROPVARIANT(ctypes.Structure):
    # 24 字节：vt(2) + 保留(6) + 两个指针槽（union）
    _fields_ = [
        ("vt", c_ushort),
        ("r1", c_ushort),
        ("r2", c_ushort),
        ("r3", c_ushort),
        ("v1", c_void_p),
        ("v2", c_void_p),
    ]


class IPropertyStore(IUnknown):
    _iid_ = GUID("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetCount", (["out"], POINTER(c_ulong), "cProps")),
        COMMETHOD(
            [],
            HRESULT,
            "GetAt",
            (["in"], c_ulong, "iProp"),
            (["out"], POINTER(PROPERTYKEY), "pkey"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetValue",
            (["in"], POINTER(PROPERTYKEY), "key"),
            (["out"], POINTER(PROPVARIANT), "pv"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "SetValue",
            (["in"], POINTER(PROPERTYKEY), "key"),
            (["in"], POINTER(PROPVARIANT), "pv"),
        ),
        COMMETHOD([], HRESULT, "Commit"),
    ]


class IMMDevice(IUnknown):
    _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
    _methods_ = [
        COMMETHOD(
            [],
            HRESULT,
            "Activate",
            (["in"], POINTER(GUID), "iid"),
            (["in"], c_ulong, "dwClsCtx"),
            (["in"], c_void_p, "pActivationParams"),
            (["out"], POINTER(POINTER(IUnknown)), "ppInterface"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "OpenPropertyStore",
            (["in"], c_ulong, "stgmAccess"),
            (["out"], POINTER(POINTER(IPropertyStore)), "ppProperties"),
        ),
        COMMETHOD([], HRESULT, "GetId", (["out"], POINTER(c_wchar_p), "ppstrId")),
        COMMETHOD([], HRESULT, "GetState", (["out"], POINTER(c_ulong), "pdwState")),
    ]


class IMMDeviceCollection(IUnknown):
    _iid_ = GUID("{0BD7A1BE-7A1A-44DB-8397-CC5392387B5E}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetCount", (["out"], POINTER(c_ulong), "pcDevices")),
        COMMETHOD(
            [],
            HRESULT,
            "Item",
            (["in"], c_ulong, "nDevice"),
            (["out"], POINTER(POINTER(IMMDevice)), "ppDevice"),
        ),
    ]


class IMMDeviceEnumerator(IUnknown):
    _iid_ = _IID_IMMDeviceEnumerator
    _methods_ = [
        COMMETHOD(
            [],
            HRESULT,
            "EnumAudioEndpoints",
            (["in"], c_ulong, "dataFlow"),
            (["in"], c_ulong, "dwStateMask"),
            (["out"], POINTER(POINTER(IMMDeviceCollection)), "ppDevices"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetDefaultAudioEndpoint",
            (["in"], c_ulong, "dataFlow"),
            (["in"], c_ulong, "role"),
            (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetDevice",
            (["in"], c_wchar_p, "pwstrId"),
            (["out"], POINTER(POINTER(IMMDevice)), "ppDevice"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "RegisterEndpointNotificationCallback",
            (["in"], c_void_p, "pClient"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "UnregisterEndpointNotificationCallback",
            (["in"], c_void_p, "pClient"),
        ),
    ]


class IPolicyConfig(IUnknown):
    """未文档化的 PolicyConfig 接口（Win7+）。

    vtable 顺序（契约指定）：GetMixFormat, GetDeviceFormat, ResetDeviceFormat,
    SetDeviceFormat, GetProcessingPeriod, SetProcessingPeriod, GetShareMode,
    SetShareMode, GetPropertyValue, SetPropertyValue, **SetDefaultEndpoint**,
    SetEndpointVisibility。SetDefaultEndpoint 之前恰好 10 个方法，不能数错。
    """

    _iid_ = _IID_IPolicyConfig
    _methods_ = [
        COMMETHOD(
            [],
            HRESULT,
            "GetMixFormat",
            (["in"], c_wchar_p, "wszDeviceId"),
            (["out"], POINTER(c_void_p), "ppFormat"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetDeviceFormat",
            (["in"], c_wchar_p, "wszDeviceId"),
            (["in"], c_int, "bDefault"),
            (["out"], POINTER(c_void_p), "ppFormat"),
        ),
        COMMETHOD([], HRESULT, "ResetDeviceFormat", (["in"], c_wchar_p, "wszDeviceId")),
        COMMETHOD(
            [],
            HRESULT,
            "SetDeviceFormat",
            (["in"], c_wchar_p, "wszDeviceId"),
            (["in"], c_void_p, "pEndpointFormat"),
            (["in"], c_void_p, "pMixFormat"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetProcessingPeriod",
            (["in"], c_wchar_p, "wszDeviceId"),
            (["in"], c_int, "bDefault"),
            (["out"], POINTER(c_long), "pmftDefaultPeriod"),
            (["out"], POINTER(c_long), "pmftMinimumPeriod"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "SetProcessingPeriod",
            (["in"], c_wchar_p, "wszDeviceId"),
            (["in"], POINTER(c_long), "pmftPeriod"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetShareMode",
            (["in"], c_wchar_p, "wszDeviceId"),
            (["out"], POINTER(c_void_p), "pMode"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "SetShareMode",
            (["in"], c_wchar_p, "wszDeviceId"),
            (["in"], c_void_p, "mode"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetPropertyValue",
            (["in"], c_wchar_p, "wszDeviceId"),
            (["in"], POINTER(PROPERTYKEY), "key"),
            (["out"], POINTER(PROPVARIANT), "value"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "SetPropertyValue",
            (["in"], c_wchar_p, "wszDeviceId"),
            (["in"], POINTER(PROPERTYKEY), "key"),
            (["in"], POINTER(PROPVARIANT), "value"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "SetDefaultEndpoint",
            (["in"], c_wchar_p, "wszDeviceId"),
            (["in"], c_int, "eRole"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "SetEndpointVisibility",
            (["in"], c_wchar_p, "wszDeviceId"),
            (["in"], c_int, "bVisible"),
        ),
    ]


class IAudioEndpointVolume(IUnknown):
    """端点主音量接口（只用到其中部分方法，但 vtable 必须按真实顺序声明）。"""

    _iid_ = _IID_IAudioEndpointVolume
    _methods_ = [
        COMMETHOD([], HRESULT, "RegisterControlChangeNotify", (["in"], c_void_p, "pNotify")),
        COMMETHOD([], HRESULT, "UnregisterControlChangeNotify", (["in"], c_void_p, "pNotify")),
        COMMETHOD([], HRESULT, "GetChannelCount", (["out"], POINTER(c_ulong), "pnChannelCount")),
        COMMETHOD(
            [],
            HRESULT,
            "SetMasterVolumeLevel",
            (["in"], c_float, "fLevel"),
            (["in"], c_void_p, "pguidEventContext"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "SetMasterVolumeLevelScalar",
            (["in"], c_float, "fLevel"),
            (["in"], c_void_p, "pguidEventContext"),
        ),
        COMMETHOD([], HRESULT, "GetMasterVolumeLevel", (["out"], POINTER(c_float), "pfLevel")),
        COMMETHOD(
            [],
            HRESULT,
            "GetMasterVolumeLevelScalar",
            (["out"], POINTER(c_float), "pfLevel"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "SetChannelVolumeLevel",
            (["in"], c_ulong, "nChannel"),
            (["in"], c_float, "fLevel"),
            (["in"], c_void_p, "pguidEventContext"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "SetChannelVolumeLevelScalar",
            (["in"], c_ulong, "nChannel"),
            (["in"], c_float, "fLevel"),
            (["in"], c_void_p, "pguidEventContext"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetChannelVolumeLevel",
            (["in"], c_ulong, "nChannel"),
            (["out"], POINTER(c_float), "pfLevel"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetChannelVolumeLevelScalar",
            (["in"], c_ulong, "nChannel"),
            (["out"], POINTER(c_float), "pfLevel"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "SetMute",
            (["in"], c_int, "bMute"),
            (["in"], c_void_p, "pguidEventContext"),
        ),
        COMMETHOD([], HRESULT, "GetMute", (["out"], POINTER(c_int), "pbMute")),
        COMMETHOD(
            [],
            HRESULT,
            "GetVolumeStepInfo",
            (["out"], POINTER(c_ulong), "pnStep"),
            (["out"], POINTER(c_ulong), "pnStepCount"),
        ),
        COMMETHOD([], HRESULT, "VolumeStepUp", (["in"], c_void_p, "pguidEventContext")),
        COMMETHOD([], HRESULT, "VolumeStepDown", (["in"], c_void_p, "pguidEventContext")),
        COMMETHOD(
            [],
            HRESULT,
            "QueryHardwareSupport",
            (["out"], POINTER(c_ulong), "pdwHardwareSupportMask"),
        ),
        COMMETHOD(
            [],
            HRESULT,
            "GetVolumeRange",
            (["out"], POINTER(c_float), "pfMin"),
            (["out"], POINTER(c_float), "pfMax"),
            (["out"], POINTER(c_float), "pfIncrement"),
        ),
    ]


# ---------------------------------------------------------------------------
# 原生函数与线程级 COM 初始化
# ---------------------------------------------------------------------------

_ole32 = ctypes.WinDLL("ole32")

_CoInitializeEx = _ole32.CoInitializeEx
_CoInitializeEx.argtypes = [ctypes.c_void_p, c_ulong]
_CoInitializeEx.restype = c_long

_PropVariantClear = _ole32.PropVariantClear
_PropVariantClear.argtypes = [POINTER(PROPVARIANT)]
_PropVariantClear.restype = c_long

_tls = threading.local()


def _ensure_com() -> None:
    """确保当前线程已初始化 COM（STA）。每个线程只做一次，重复调用无害。

    - 忽略 ``S_FALSE``（本线程已初始化过，例如 comtypes 导入时自动初始化）；
    - 忽略 ``RPC_E_CHANGED_MODE``（本线程已被初始化成 MTA，COM 仍可用）；
    - 不调用 ``CoUninitialize``：音频线程通常长期存活，不在调用间缓存指针，
      进程退出时由系统回收。这样绝不会出现"初始化/反初始化计数不配对导致崩溃"。
    """
    if getattr(_tls, "com_ready", False):
        return
    try:
        hr = _CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
    except OSError as exc:  # 理论上不会发生，防御性处理
        raise AudioError(f"初始化 COM 失败：{exc}") from exc
    if hr < 0 and hr != _RPC_E_CHANGED_MODE:
        raise AudioError(f"初始化 COM 失败（HRESULT 0x{hr & 0xFFFFFFFF:08X}）。")
    _tls.com_ready = True


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------


def _kind_flow(kind: str) -> tuple[int, str]:
    """把 "output"/"input" 转成 (dataFlow, 中文标签)；非法值抛 AudioError。"""
    if kind == "output":
        return _ERENDER, "输出"
    if kind == "input":
        return _ECAPTURE, "输入"
    raise AudioError('设备类型必须是 "output" 或 "input"，收到 %r。' % (kind,))


def _error_text(exc: BaseException) -> str:
    """把 COMError / OSError / 普通异常转成可读中文（含 HRESULT）。"""
    if isinstance(exc, AudioError):
        return str(exc)
    com_error = getattr(comtypes, "COMError", None)
    if com_error is not None and isinstance(exc, com_error):
        args = list(exc.args) + [None, None, None]
        code, desc = args[0], args[1]
        try:
            hex_code = "0x%08X" % (int(code) & 0xFFFFFFFF)
        except (TypeError, ValueError):
            hex_code = str(code)
        return "%s（HRESULT %s）" % (desc or "系统未提供错误描述", hex_code)
    text = str(exc).strip()
    return text or exc.__class__.__name__


def _friendly(action: str, exc: BaseException) -> str:
    return "%s失败：%s" % (action, _error_text(exc))


def _new_enumerator() -> IMMDeviceEnumerator:
    """在当前线程创建 IMMDeviceEnumerator（调用方保证已 _ensure_com）。"""
    return CoCreateInstance(
        _CLSID_MMDeviceEnumerator, interface=IMMDeviceEnumerator, clsctx=CLSCTX_ALL
    )


def _new_policy_config() -> IPolicyConfig:
    return CoCreateInstance(
        _CLSID_PolicyConfig, interface=IPolicyConfig, clsctx=CLSCTX_ALL
    )


def _default_endpoint_id_from_enum(enum: IMMDeviceEnumerator, flow: int, role: int) -> str:
    """读某个角色的默认端点 ID；没有默认设备时返回空字符串（不抛异常）。"""
    try:
        device = enum.GetDefaultAudioEndpoint(flow, role)
        return str(device.GetId() or "")
    except Exception as exc:  # E_NOTFOUND 等：视为"该角色没有默认设备"
        logger.debug("读取默认端点失败（flow=%s role=%s）：%s", flow, role, exc)
        return ""


def _default_endpoint_id(kind: str, role: int = _eConsole) -> str:
    """内部辅助：读 kind 在指定角色下的默认端点 ID（测试用来核对三个角色）。

    仅供本模块与测试使用，不属于契约 API。
    """
    flow, _label = _kind_flow(kind)
    _ensure_com()
    try:
        enum = _new_enumerator()
        return _default_endpoint_id_from_enum(enum, flow, role)
    except AudioError:
        raise
    except Exception as exc:
        raise AudioError(_friendly("读取默认设备", exc)) from exc


def _clear_propvariant(pv: PROPVARIANT) -> None:
    """释放 PROPVARIANT 内部字符串，避免反复枚举造成内存泄漏。"""
    try:
        _PropVariantClear(byref(pv))
    except Exception:  # 清理失败不影响功能
        pass


def _read_prop_str(store: IPropertyStore, key: tuple[GUID, int]) -> str:
    """从 IPropertyStore 读一个字符串属性；读不到返回空字符串。"""
    pk = PROPERTYKEY(key[0], key[1])
    pv = store.GetValue(byref(pk))
    try:
        if pv.vt in (_VT_LPWSTR, _VT_BSTR) and pv.v1:
            return ctypes.wstring_at(pv.v1)
        return ""
    finally:
        _clear_propvariant(pv)


def _active_ids(enum: IMMDeviceEnumerator, flow: int) -> set[str]:
    """收集某 flow 下所有 ACTIVE 端点 ID。"""
    label = "输出" if flow == _ERENDER else "输入"
    try:
        collection = enum.EnumAudioEndpoints(flow, _DEVICE_STATE_ACTIVE)
        count = int(collection.GetCount())
    except AudioError:
        raise
    except Exception as exc:
        raise AudioError(_friendly("枚举%s设备" % label, exc)) from exc
    ids: set[str] = set()
    for i in range(count):
        try:
            ids.add(str(collection.Item(i).GetId() or ""))
        except Exception as exc:
            logger.debug("读取第 %d 个端点 ID 失败：%s", i, exc)
    ids.discard("")
    return ids


def _device_tuple(device: IMMDevice, default_id: str) -> tuple[str, str, str, bool]:
    """把一个 IMMDevice 变成 (id, name, iface, is_default)；属性读失败时优雅降级。"""
    device_id = str(device.GetId() or "")
    if not device_id:
        raise ValueError("端点 ID 为空")
    name = ""
    iface = ""
    try:
        store = device.OpenPropertyStore(_STGM_READ)
        try:
            name = _read_prop_str(store, _PKEY_DEVICE_FRIENDLY_NAME)
            iface = _read_prop_str(store, _PKEY_DEVICEINTERFACE_FRIENDLY_NAME)
        finally:
            store = None  # 及时释放 COM 引用
    except Exception as exc:
        logger.warning("读取设备属性失败（id=%s）：%s", device_id, exc)
    if not name:
        name = iface or device_id
    return device_id, name, iface, device_id == default_id


def _collect(enum: IMMDeviceEnumerator, flow: int, kind: str) -> list[AudioDevice]:
    """枚举某 flow 下的 ACTIVE 设备，按 (name.casefold(), id) 排序并写 index/is_default。"""
    if flow == _ERENDER:
        label = "输出"
    else:
        label = "输入"
    default_id = _default_endpoint_id_from_enum(enum, flow, _eConsole)
    try:
        collection = enum.EnumAudioEndpoints(flow, _DEVICE_STATE_ACTIVE)
        count = int(collection.GetCount())
    except AudioError:
        raise
    except Exception as exc:
        raise AudioError(_friendly("枚举%s设备" % label, exc)) from exc

    rows: list[tuple[str, str, str, bool]] = []
    for i in range(count):
        try:
            device = collection.Item(i)
            rows.append(_device_tuple(device, default_id))
        except Exception as exc:
            logger.warning("读取第 %d 个%s设备失败，已跳过：%s", i, label, exc)

    rows.sort(key=lambda item: (item[1].casefold(), item[0]))
    devices: list[AudioDevice] = []
    for index, (device_id, name, iface, is_default) in enumerate(rows, 1):
        devices.append(
            AudioDevice(
                id=device_id,
                name=name,
                kind=kind,
                iface=iface,
                is_default=is_default,
                index=index,
            )
        )
    return devices


def _rollback_defaults(
    previous: dict[int, str], applied_roles: list[int]
) -> None:
    """切换失败时，把已经改过的角色尽量恢复成切换前的默认设备。"""
    if not applied_roles:
        return
    try:
        policy = _new_policy_config()
    except Exception as exc:
        logger.warning("回滚默认设备失败（无法创建 IPolicyConfig）：%s", exc)
        return
    for role in applied_roles:
        old_id = previous.get(role, "")
        if not old_id:
            continue
        try:
            policy.SetDefaultEndpoint(old_id, role)
        except Exception as exc:
            logger.warning(
                "回滚角色 %s 的默认设备失败：%s", _ROLE_NAMES.get(role, role), exc
            )


# ---------------------------------------------------------------------------
# 公开 API
# ---------------------------------------------------------------------------


def list_topology() -> tuple[list[AudioDevice], list[AudioDevice]]:
    """返回 (outputs, inputs)，均为 ACTIVE 设备，已按 name 排序并写好 index/is_default。

    同一类设备按 ``(name.casefold(), id)`` 排序，保证 index 稳定可预测。
    默认设备（eConsole 角色）的 is_default 为 True，每类最多一个；
    若系统当前没有默认设备（例如刚禁用了所有端点），则全部为 False 而不报错。
    """
    _ensure_com()
    try:
        enum = _new_enumerator()
        outputs = _collect(enum, _ERENDER, "output")
        inputs = _collect(enum, _ECAPTURE, "input")
        return outputs, inputs
    except AudioError:
        raise
    except Exception as exc:
        raise AudioError(_friendly("枚举音频设备", exc)) from exc


def set_default(kind: str, device_id: str) -> None:
    """把 kind("output"/"input") 的默认设备切换为 device_id。

    必须同时设置 eConsole(0) / eMultimedia(1) / eCommunications(2) 三个角色，
    与系统"声音设置"里手动选择默认设备的行为一致。失败抛 AudioError。
    """
    flow, label = _kind_flow(kind)
    if not isinstance(device_id, str) or not device_id.strip():
        raise AudioError("设备 ID 不能为空。")
    device_id = device_id.strip()

    _ensure_com()
    previous: dict[int, str] = {}
    applied_roles: list[int] = []
    try:
        enum = _new_enumerator()
        if device_id not in _active_ids(enum, flow):
            raise AudioError(
                "找不到可用的%s设备（设备可能已拔出或被禁用）：%s" % (label, device_id)
            )
        for role in _ROLES:
            previous[role] = _default_endpoint_id_from_enum(enum, flow, role)

        policy = _new_policy_config()
        for role in _ROLES:
            try:
                policy.SetDefaultEndpoint(device_id, role)
            except Exception as exc:
                raise AudioError(
                    "切换默认%s设备失败（角色 %s）：%s"
                    % (label, _ROLE_NAMES[role], _error_text(exc))
                ) from exc
            applied_roles.append(role)

        # 读回校验：三个角色都必须立刻指向新设备（GetDefaultAudioEndpoint 立即生效）
        for role in _ROLES:
            actual = _default_endpoint_id_from_enum(enum, flow, role)
            if actual != device_id:
                raise AudioError(
                    "系统未接受默认%s设备切换（角色 %s 仍为 %s），请稍后重试。"
                    % (label, _ROLE_NAMES[role], actual or "无")
                )
    except AudioError:
        _rollback_defaults(previous, applied_roles)
        raise
    except Exception as exc:
        _rollback_defaults(previous, applied_roles)
        raise AudioError(_friendly("切换默认%s设备" % label, exc)) from exc


def get_volume(kind: str) -> float | None:
    """当前默认设备的主音量 0.0-1.0；拿不到返回 None。"""
    flow, _label = _kind_flow(kind)  # kind 非法属于调用方编码错误，直接抛 AudioError
    try:
        _ensure_com()
        enum = _new_enumerator()
        device = enum.GetDefaultAudioEndpoint(flow, _eConsole)
        volume = _activate_endpoint_volume(device)
        value = float(volume.GetMasterVolumeLevelScalar())
    except Exception as exc:
        logger.debug("读取 %s 音量失败：%s", kind, exc)
        return None
    if not math.isfinite(value):
        return None
    return min(max(value, 0.0), 1.0)


def set_volume(kind: str, value: float) -> None:
    """设置当前默认设备主音量，value 0.0-1.0。失败抛 AudioError。"""
    flow, label = _kind_flow(kind)
    try:
        level = float(value)
    except (TypeError, ValueError) as exc:
        raise AudioError("音量必须是 0.0-1.0 之间的数字，收到 %r。" % (value,)) from exc
    if not math.isfinite(level) or level < 0.0 or level > 1.0:
        raise AudioError("音量必须是 0.0-1.0 之间的数字，收到 %r。" % (level,))

    _ensure_com()
    try:
        enum = _new_enumerator()
        device = enum.GetDefaultAudioEndpoint(flow, _eConsole)
        volume = _activate_endpoint_volume(device)
        volume.SetMasterVolumeLevelScalar(level, None)
    except AudioError:
        raise
    except Exception as exc:
        raise AudioError(_friendly("设置%s音量" % label, exc)) from exc


def _activate_endpoint_volume(device: IMMDevice) -> IAudioEndpointVolume:
    """在指定端点上激活 IAudioEndpointVolume。"""
    unknown = device.Activate(_IID_IAudioEndpointVolume, CLSCTX_ALL, None)
    return unknown.QueryInterface(IAudioEndpointVolume)
