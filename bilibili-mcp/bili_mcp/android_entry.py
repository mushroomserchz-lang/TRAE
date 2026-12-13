"""Android (Chaquopy) 入口：启动/停止内置 HTTP + MCP 服务。"""

from __future__ import annotations

import threading

from .mobile_server import run_server, stop_server

_lock = threading.Lock()
_running = False


def start(data_dir: str) -> str:
    global _running
    with _lock:
        if _running:
            return "already-running"
        _running = True
    try:
        run_server(data_dir)
    finally:
        with _lock:
            _running = False
    return "stopped"


def stop() -> str:
    stop_server()
    return "stopping"


def is_running() -> bool:
    return _running
