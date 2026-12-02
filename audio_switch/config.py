"""配置读写：%APPDATA%\\AudioSwitch\\config.json。"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

from . import APP_ID

# 热键默认值：output_1..9 切第 N 个输出，input_1..9 切第 N 个输入。
# 序号与界面上的徽标一致（同类设备按名称排序后的位置）。
DEFAULT_BINDINGS: dict[str, str] = {
    "toggle_show": "ctrl+alt+s",
    "cycle_output": "ctrl+alt+o",
    "cycle_input": "ctrl+alt+i",
    "quit": "ctrl+alt+q",
}
for _i in range(1, 10):
    DEFAULT_BINDINGS[f"output_{_i}"] = f"ctrl+alt+{_i}"
for _i in range(1, 10):
    DEFAULT_BINDINGS[f"input_{_i}"] = f"ctrl+alt+shift+{_i}"

DEFAULT_CONFIG: dict[str, Any] = {
    "hotkeys": copy.deepcopy(DEFAULT_BINDINGS),
    "window": {"geometry": "560x668+120+120", "topmost": False},
    "tray": {"enabled": True},
    "volume": {"enabled": True},
    "poll_interval_ms": 1200,
    "toast_ms": 1600,
}


def config_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / APP_ID


def config_path() -> Path:
    return config_dir() / "config.json"


def _merge(defaults: dict[str, Any], loaded: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(defaults)
    for key, value in loaded.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config() -> dict[str, Any]:
    """读取配置；文件不存在或损坏时回退到默认值（并补齐缺失的热键项）。"""
    path = config_path()
    loaded: dict[str, Any] = {}
    try:
        if path.is_file():
            # utf-8-sig：兼容记事本等编辑器保存的带 BOM 的 UTF-8
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(loaded, dict):
                loaded = {}
    except Exception:
        loaded = {}
    cfg = _merge(DEFAULT_CONFIG, loaded)
    hotkeys = cfg.get("hotkeys")
    if not isinstance(hotkeys, dict):
        hotkeys = {}
    merged_hotkeys = dict(DEFAULT_BINDINGS)
    for key, value in hotkeys.items():
        if isinstance(value, str) and value.strip():
            merged_hotkeys[key] = value.strip().lower()
    cfg["hotkeys"] = merged_hotkeys
    return cfg


def save_config(cfg: dict[str, Any]) -> bool:
    """尽力保存配置，失败只返回 False，不抛异常（不影响主流程）。"""
    try:
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def bindings_for_hotkeys(cfg: dict[str, Any]) -> dict[str, str]:
    """返回要注册的热键表（去掉值为空或 "none" 的项）。"""
    out: dict[str, str] = {}
    for action, spec in (cfg.get("hotkeys") or {}).items():
        if isinstance(spec, str) and spec.strip() and spec.strip().lower() != "none":
            out[action] = spec.strip().lower()
    return out
