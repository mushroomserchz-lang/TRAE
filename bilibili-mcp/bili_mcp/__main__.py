"""命令行入口。

示例：
  python -m bili_mcp                          # stdio，供本机 MCP 客户端使用
  python -m bili_mcp --transport http         # 仅本机回环 http://127.0.0.1:8765/mcp
  python -m bili_mcp --transport http --host 0.0.0.0 --port 8765
  python -m bili_mcp --transport http --host 0.0.0.0 --allow-write
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
from pathlib import Path

from . import __version__
from .config import Config
from .server import run

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bili-mcp",
        description="B 站 MCP 服务：搜索、观看、播放、互动与账号运营",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default="stdio",
        help="stdio=本地进程通信（默认）；http=本地回环/局域网 HTTP",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP 监听地址，局域网用 0.0.0.0")
    parser.add_argument("--port", type=int, default=8765, help="HTTP 监听端口，默认 8765")
    parser.add_argument(
        "--token",
        default=os.environ.get("BILI_MCP_TOKEN", ""),
        help="HTTP Bearer Token；局域网未设置时会自动生成",
    )
    parser.add_argument("--data-dir", default="", help="Cookie/二维码保存目录，默认 ~/.bilibili-mcp")
    parser.add_argument(
        "--allow-write",
        action="store_true",
        help="开启点赞/投币/收藏/评论/弹幕/发动态等写操作（默认关闭）",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="禁止 bili_open_video 自动唤起浏览器",
    )
    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
        help="日志级别，默认 INFO",
    )
    parser.add_argument("--version", action="version", version=f"bilibili-mcp {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    config = Config.from_env()
    if args.data_dir:
        config.data_dir = Path(args.data_dir).expanduser().resolve()
        config.data_dir.mkdir(parents=True, exist_ok=True)
    if args.allow_write:
        config.allow_write = True
    if args.no_browser:
        config.open_browser = False

    token = (args.token or "").strip()
    if args.transport == "http" and args.host not in LOOPBACK and not token:
        token = secrets.token_urlsafe(12)
        print(
            "[bili-mcp] 检测到监听非回环地址，已自动生成访问令牌：\n"
            f"          {token}\n"
            "          客户端需携带 Authorization: Bearer <token>",
            file=sys.stderr,
            flush=True,
        )

    try:
        run(
            config,
            transport=args.transport,
            host=args.host,
            port=args.port,
            token=token,
            log_level=args.log_level,
        )
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
