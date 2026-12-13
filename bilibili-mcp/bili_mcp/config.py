"""进程级配置：数据目录、写操作开关、请求节奏等。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    try:
        value = float(raw) if raw not in (None, "") else default
    except ValueError:
        return default
    return value if value >= 0 else default


@dataclass(slots=True)
class Config:
    """运行时配置。"""

    data_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("BILI_MCP_HOME") or Path.home() / ".bilibili-mcp"
        ).expanduser()
    )
    allow_write: bool = False
    timeout: float = 20.0
    min_interval: float = 0.4
    open_browser: bool = True
    user_agent: str = DEFAULT_UA
    max_text_chars: int = 30000

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            data_dir=Path(
                os.environ.get("BILI_MCP_HOME") or Path.home() / ".bilibili-mcp"
            ).expanduser(),
            allow_write=_env_bool("BILI_MCP_ALLOW_WRITE", False),
            timeout=_env_float("BILI_MCP_TIMEOUT", 20.0) or 20.0,
            min_interval=_env_float("BILI_MCP_MIN_INTERVAL", 0.4),
            open_browser=_env_bool("BILI_MCP_OPEN_BROWSER", True),
        )

    def __post_init__(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)

    @property
    def cookie_file(self) -> Path:
        return self.data_dir / "cookies.json"

    @property
    def qr_file(self) -> Path:
        return self.data_dir / "login_qr.png"
