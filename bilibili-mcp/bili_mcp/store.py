"""本地设置与运行状态（JSON），供桌面与移动端共用。"""

from __future__ import annotations

import copy
import json
import threading
from pathlib import Path

from .config import Config

_LOCK = threading.RLock()

DEFAULT_SETTINGS = {
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "api_key": "",
        "model": "gpt-4o-mini",
        "temperature": 0.6,
        "max_tokens": 300,
        "system_prompt": (
            "你是 B 站 UP 主的私信助理。回复要简短、自然、礼貌，一般不超过 120 字。"
            "不要承诺你做不到的事，不要索要隐私或验证码。"
            "遇到商业合作、退款、法律、医疗等敏感问题，礼貌说明会转告本人。"
        ),
    },
    "auto_reply": {
        "enabled": False,
        "whitelist_mids": [],
        "keywords": [],
        "cooldown_seconds": 600,
        "max_per_hour": 20,
        "poll_interval": 30,
        "signature": "（AI 自动回复）",
        "memory_enabled": True,
        "memory_turns": 10,
    },
    "mcp": {
        "token": "",
        "port": 8765,
        "allow_lan": True,
    },
    "bilibili": {
        "allow_write": False,
    },
}


def _merge(base: dict, patch: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (patch or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _read(path: Path, default: dict) -> dict:
    if not path.exists():
        return copy.deepcopy(default)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return copy.deepcopy(default)
    return data if isinstance(data, dict) else copy.deepcopy(default)


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def settings_path(config: Config) -> Path:
    return config.data_dir / "settings.json"


def state_path(config: Config) -> Path:
    return config.data_dir / "pm_state.json"


def load_settings(config: Config) -> dict:
    with _LOCK:
        return _merge(DEFAULT_SETTINGS, _read(settings_path(config), {}))


def save_settings(config: Config, data: dict) -> dict:
    with _LOCK:
        merged = _merge(DEFAULT_SETTINGS, data)
        _write(settings_path(config), merged)
        return merged


def update_settings(config: Config, patch: dict) -> dict:
    with _LOCK:
        return save_settings(config, _merge(load_settings(config), patch))


def load_state(config: Config) -> dict:
    with _LOCK:
        return _read(state_path(config), {})


def save_state(config: Config, state: dict) -> None:
    with _LOCK:
        _write(state_path(config), state)
