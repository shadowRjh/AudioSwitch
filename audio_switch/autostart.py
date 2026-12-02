"""开机自启：读写 ``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run``。

设计要点
--------
* 只操作 **``HKEY_CURRENT_USER``**（``HKCU``），不碰 ``HKLM``，因此不需要管理员权限，
  也不修改系统级设置。
* 启动命令固定为 ``"<pythonw.exe>" "<项目根>\\AudioSwitch.pyw"``：用 ``pythonw.exe``
  启动不会弹黑色控制台窗口；被 PyInstaller 打包（``sys.frozen``）时直接用 exe 本身。
* ``is_enabled()`` 只判断「有没有这个值」，``status()["matches_current"]`` 才判断
  「注册表里的路径和当前程序位置是否一致」（用户挪过目录时需要重新勾选一次）。
* 删除是幂等的：值或整个 ``Run`` 键不存在都不算错误。
* 失败统一抛 :class:`OSError`（消息为中文、带具体原因），调用方可以展示给用户。
* 模块导入时无副作用（不读也不写注册表）。

用法::

    from audio_switch import autostart

    if not autostart.is_enabled():
        autostart.set_enabled(True)
    print(autostart.status())   # {"enabled": True, "command": "...", "matches_current": True}
"""

from __future__ import annotations

import logging
import os
import sys
import winreg
from pathlib import Path
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

__all__ = [
    "VALUE_NAME",
    "RUN_KEY",
    "target_command",
    "is_enabled",
    "status",
    "set_enabled",
]

#: 注册表里的值名（用户看到的名字）
VALUE_NAME = "AudioSwitch"
#: HKCU 下的 Run 键（只影响当前用户，无需管理员）
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _project_root() -> Path:
    """项目根目录（``audio_switch`` 的上一级）。"""
    return Path(__file__).resolve().parent.parent


def _script_path() -> Path:
    """入口脚本 ``AudioSwitch.pyw`` 的绝对路径。"""
    return _project_root() / "AudioSwitch.pyw"


def _pythonw_path() -> Path:
    """与当前解释器同目录的 ``pythonw.exe``；不存在时退回当前解释器。"""
    executable = Path(sys.executable)
    candidate = executable.with_name("pythonw.exe")
    if candidate.is_file():
        return candidate
    return executable


def target_command() -> str:
    """返回要写进注册表的启动命令。

    普通运行（源码）时为 ``'"<pythonw.exe>" "<项目根>\\AudioSwitch.pyw"'``；
    被 PyInstaller 打包（``sys.frozen``）时用 ``sys.executable`` 本身。
    """
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    return f'"{_pythonw_path()}" "{_script_path()}"'


def _read_registry_command() -> Optional[str]:
    """读 ``HKCU\\...\\Run\\AudioSwitch`` 的值；不存在返回 ``None``。"""
    try:
        # 先用 KEY_READ 打开，避免只读账户为此申请写权限失败
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as key:
            value, _value_type = winreg.QueryValueEx(key, VALUE_NAME)
    except FileNotFoundError:
        return None  # Run 键或值不存在都按「未启用」处理
    except OSError as exc:
        logger.warning("读取开机自启注册表值失败: %s", exc)
        return None
    if value is None:
        return None
    return str(value)


def is_enabled() -> bool:
    """注册表里是否已有本程序的启动项（不判断路径是否过期）。"""
    return _read_registry_command() is not None


def _split_command(command: str) -> Tuple[str, ...]:
    """把命令行拆成参数列表，支持双引号包裹含空格的路径。"""
    parts = []
    buffer = []
    in_quotes = False
    for char in command:
        if char == '"':
            if in_quotes:
                parts.append("".join(buffer))
                buffer = []
            in_quotes = not in_quotes
        elif char.isspace() and not in_quotes:
            if buffer:
                parts.append("".join(buffer))
                buffer = []
        else:
            buffer.append(char)
    if buffer:
        parts.append("".join(buffer))
    return tuple(part for part in parts if part)


def _normalize_path(path: str) -> str:
    """路径比较用的归一化形式（绝对路径 + 忽略大小写）。"""
    try:
        return os.path.normcase(os.path.abspath(os.path.expandvars(path)))
    except Exception:  # noqa: BLE001 - 畸形路径按原样比较
        return os.path.normcase(path)


def _matches_current(command: Optional[str]) -> bool:
    """注册表里的命令是否与当前程序位置一致。"""
    if not command:
        return False
    try:
        stored = _split_command(str(command))
        current = _split_command(target_command())
    except Exception:  # noqa: BLE001
        return False
    if len(stored) != len(current) or not current:
        return False
    return all(_normalize_path(left) == _normalize_path(right) for left, right in zip(stored, current))


def status() -> dict:
    """返回 ``{"enabled": bool, "command": str, "matches_current": bool}``。

    ``matches_current=False`` 表示注册表里的路径和当前程序位置不一致（用户挪过目录，
    或曾经用别的 Python 安装运行过），此时界面可以提示用户重新勾选一次。
    """
    command = _read_registry_command()
    enabled = command is not None
    return {
        "enabled": enabled,
        "command": command or "",
        "matches_current": bool(enabled and _matches_current(command)),
    }


def set_enabled(enabled: bool) -> None:
    """写入 / 删除 ``HKCU\\...\\Run`` 里的启动项。

    成功返回 ``None``；失败抛 :class:`OSError`（消息为中文、包含具体原因）。
    删除是幂等的：值不存在或 ``Run`` 键不存在都不算失败。
    """
    if enabled:
        command = target_command()
        try:
            # CreateKeyEx：Run 键理论上一定存在，但便携/精简系统上缺失时也能补建
            key = winreg.CreateKeyEx(
                winreg.HKEY_CURRENT_USER,
                RUN_KEY,
                0,
                winreg.KEY_READ | winreg.KEY_WRITE,
            )
            try:
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command)
            finally:
                winreg.CloseKey(key)
        except OSError as exc:
            logger.warning("写入开机自启注册表值失败: %s", exc)
            raise OSError(f"设置开机自启失败：{_reason(exc)}") from exc
        logger.info("已开启开机自启：%s", command)
        return

    try:
        try:
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                RUN_KEY,
                0,
                winreg.KEY_READ | winreg.KEY_WRITE,
            )
        except FileNotFoundError:
            return  # 没有 Run 键，自然没有启动项，视为成功
        try:
            try:
                winreg.DeleteValue(key, VALUE_NAME)
            except FileNotFoundError:
                pass  # 幂等：本来就没有这个值
        finally:
            winreg.CloseKey(key)
    except OSError as exc:
        logger.warning("删除开机自启注册表值失败: %s", exc)
        raise OSError(f"关闭开机自启失败：{_reason(exc)}") from exc
    logger.info("已关闭开机自启")


def _reason(exc: BaseException) -> str:
    """把异常转成可读的中文原因。"""
    if isinstance(exc, OSError):
        winerror = getattr(exc, "winerror", None)
        strerror = getattr(exc, "strerror", None)
        if strerror:
            return str(strerror)
        if winerror:
            return f"Windows 错误码 {winerror}"
        return str(exc) or exc.__class__.__name__
    return str(exc) or exc.__class__.__name__
