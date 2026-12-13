"""MCP 服务装配：stdio / HTTP（本地回环或局域网）。"""

from __future__ import annotations

import socket
from typing import Any
from urllib.parse import parse_qs

import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import __version__
from .auto_reply import AutoReplyEngine
from .client import BiliClient
from .config import Config
from .tools_account import register as register_account
from .tools_actions import register as register_actions
from .tools_auth import register as register_auth
from .tools_bangumi import register as register_bangumi
from .tools_browse import register as register_browse
from .tools_dynamic import register as register_dynamic
from .tools_live import register as register_live
from .tools_message import register as register_message
from .tools_video import register as register_video

INSTRUCTIONS = """你是接入 B 站（bilibili）的助手。工具分为九组：
1) 登录：bili_auth_status / bili_login_qr / bili_login_qr_poll / bili_import_cookie / bili_logout。
   首次使用先查登录态；未登录时生成二维码让用户用手机 B 站扫码，每 2~3 秒轮询一次。
2) 发现：bili_search / bili_search_suggest / bili_hot_search / bili_popular / bili_ranking /
   bili_home_recommend / bili_dynamic_feed。
3) 视频：bili_video_info / bili_play_urls / bili_subtitles / bili_ai_summary / bili_comments /
   bili_danmaku / bili_video_related / bili_video_online / bili_open_video。
4) 直播：bili_live_room / bili_live_stream / bili_live_danmaku。
5) 番剧影视：bili_bangumi_info / bili_bangumi_play_urls / bili_bangumi_follow_list。
6) 账号：bili_account_overview / bili_user_info / bili_user_videos / bili_user_seasons /
   bili_season_archives / bili_followings / bili_followers / bili_relation_status / bili_history /
   bili_watch_later / bili_favorite_folders / bili_favorite_list / bili_unread_messages。
7) 私信：bili_pm_sessions / bili_pm_messages / bili_pm_send / bili_pm_suggest_reply /
   bili_pm_auto_reply_status / bili_pm_auto_reply_config / bili_pm_auto_reply_start /
   bili_pm_auto_reply_stop。自动回复默认关闭，且必须配置白名单或关键词才会生效。
8) 互动：bili_like / bili_coin / bili_triple / bili_favorite / bili_favorite_folder_create /
   bili_favorite_folder_delete / bili_follow / bili_post_comment / bili_send_danmaku /
   bili_report_progress / bili_publish_dynamic。
9) 动态：bili_dynamic_detail / bili_dynamic_like / bili_dynamic_repost。

约定：
- 所有 video 参数都支持 BV 号、av 号、完整链接、b23.tv 短链。
- 只读工具通常无需登录；账号和写工具需要登录。
- 写工具默认被服务端禁用，用户需用 --allow-write 启动；被拒绝时不要反复重试。
- 播放/拉流直链有时效，且需要携带 Referer/User-Agent；不要把直链当作长期资源。
- 不要高频批量调用，以免触发 B 站风控（HTTP 412）。"""


class AppState:
    def __init__(self, config: Config):
        self.config = config
        self.client = BiliClient(config)
        self.engine = AutoReplyEngine(self.client, config)


def build_server(
    config: Config, host: str = "127.0.0.1", port: int = 8765, log_level: str = "INFO"
) -> tuple[FastMCP, AppState]:
    mcp = FastMCP(
        name="bilibili",
        instructions=INSTRUCTIONS,
        host=host,
        port=port,
        streamable_http_path="/mcp",
        log_level=log_level,
    )
    state = AppState(config)
    register_auth(mcp, state.client, config)
    register_browse(mcp, state.client)
    register_video(mcp, state.client, config)
    register_live(mcp, state.client)
    register_dynamic(mcp, state.client, config)
    register_bangumi(mcp, state.client)
    register_message(mcp, state.client, config, state.engine)
    register_account(mcp, state.client)
    register_actions(mcp, state.client, config)
    return mcp, state


class TokenAuthMiddleware:
    """可选的 Bearer Token 校验，用于局域网访问。"""

    def __init__(self, app: Any, token: str):
        self.app = app
        self.token = token

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and self.token:
            path = scope.get("path", "")
            if path != "/health":
                headers = {key.lower(): value for key, value in scope.get("headers", [])}
                auth = headers.get(b"authorization", b"").decode("latin-1")
                query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
                ok = auth == f"Bearer {self.token}" or query.get("token", [None])[0] == self.token
                if not ok:
                    await send(
                        {
                            "type": "http.response.start",
                            "status": 401,
                            "headers": [(b"content-type", b"application/json")],
                        }
                    )
                    await send(
                        {
                            "type": "http.response.body",
                            "body": b'{"error":"unauthorized","hint":"Authorization: Bearer <token>"}',
                        }
                    )
                    return
        await self.app(scope, receive, send)


def _health_response(auth_enabled: bool):
    async def health(request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "ok": True,
                "service": "bilibili-mcp",
                "version": __version__,
                "auth": auth_enabled,
            }
        )

    return health


def _lan_ip() -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except OSError:
        return "127.0.0.1"


def run(
    config: Config,
    transport: str = "stdio",
    host: str = "127.0.0.1",
    port: int = 8765,
    token: str = "",
    log_level: str = "INFO",
) -> None:
    mcp, _state = build_server(config, host=host, port=port, log_level=log_level)
    if transport == "stdio":
        mcp.run(transport="stdio")
        return

    app = mcp.streamable_http_app()
    app.router.routes.insert(0, Route("/health", _health_response(bool(token))))
    if token:
        app.add_middleware(TokenAuthMiddleware, token=token)

    print(
        f"[bili-mcp] HTTP MCP 已启动：http://{host}:{port}/mcp"
        + (f"（局域网可访问 http://{_lan_ip()}:{port}/mcp）" if host == "0.0.0.0" else ""),
        flush=True,
    )
    if token:
        print("[bili-mcp] 需要在请求头携带：Authorization: Bearer <token>", flush=True)
    uvicorn.run(app, host=host, port=port, log_level=log_level.lower())
