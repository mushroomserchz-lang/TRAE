"""私信工具：会话、消息、发送、AI 回复建议与自动回复控制。"""

from __future__ import annotations

from .auto_reply import AutoReplyEngine, AutoReplyError
from .client import BiliClient, BiliError
from .config import Config
from .pm import fetch_messages, fetch_sessions, send_message
from .store import load_settings, update_settings


def _require_write(config: Config) -> None:
    if not config.allow_write:
        raise BiliError(
            -403,
            "写操作已禁用：启动时加 --allow-write 或设置 BILI_MCP_ALLOW_WRITE=1 后重启。",
        )


def _public_settings(settings: dict) -> dict:
    data = dict(settings)
    openai = dict(data.get("openai") or {})
    openai["api_key_set"] = bool(openai.pop("api_key", ""))
    data["openai"] = openai
    return data


def register(
    mcp, client: BiliClient, config: Config, engine: AutoReplyEngine
) -> None:
    @mcp.tool()
    def bili_pm_sessions(limit: int = 30) -> dict:
        """查看私信会话列表（需要登录），包含未读数与最后一条消息。"""
        return {"items": fetch_sessions(client, limit)}

    @mcp.tool()
    def bili_pm_messages(talker_id: int, size: int = 20) -> dict:
        """查看与某个用户的私信记录（需要登录）。talker_id 来自 bili_pm_sessions。"""
        return {
            "talker_id": int(talker_id),
            "items": fetch_messages(client, talker_id, size),
        }

    @mcp.tool()
    def bili_pm_send(talker_id: int, text: str) -> dict:
        """发送私信（需要登录 + 写权限）。请勿高频发送，以免账号被限制。"""
        _require_write(config)
        return send_message(client, int(talker_id), text, config)

    @mcp.tool()
    def bili_pm_suggest_reply(talker_id: int, size: int = 10) -> dict:
        """让 AI 根据最近私信生成一条回复建议，但不会发送（需要登录 + AI 配置）。"""
        try:
            return engine.suggest(int(talker_id), size)
        except AutoReplyError as exc:
            raise BiliError(-500, str(exc)) from exc

    @mcp.tool()
    def bili_pm_auto_reply_status() -> dict:
        """查看自动回复设置与运行状态（API Key 只显示是否已配置）。"""
        return {
            "running": engine.running,
            "last_result": engine.last_result,
            "settings": _public_settings(load_settings(config)),
        }

    @mcp.tool()
    def bili_pm_auto_reply_config(
        enabled: bool | None = None,
        whitelist_mids: list[int] | None = None,
        keywords: list[str] | None = None,
        cooldown_seconds: int | None = None,
        max_per_hour: int | None = None,
        signature: str | None = None,
        poll_interval: int | None = None,
        memory_enabled: bool | None = None,
        memory_turns: int | None = None,
    ) -> dict:
        """修改自动回复策略。白名单与关键词至少配置一项，否则不会自动回复。"""
        patch = {"auto_reply": {}}
        policy = patch["auto_reply"]
        if enabled is not None:
            policy["enabled"] = bool(enabled)
        if whitelist_mids is not None:
            policy["whitelist_mids"] = [int(item) for item in whitelist_mids]
        if keywords is not None:
            policy["keywords"] = [str(item) for item in keywords]
        if cooldown_seconds is not None:
            policy["cooldown_seconds"] = max(60, int(cooldown_seconds))
        if max_per_hour is not None:
            policy["max_per_hour"] = max(1, int(max_per_hour))
        if signature is not None:
            policy["signature"] = str(signature)
        if poll_interval is not None:
            policy["poll_interval"] = max(15, int(poll_interval))
        if memory_enabled is not None:
            policy["memory_enabled"] = bool(memory_enabled)
        if memory_turns is not None:
            policy["memory_turns"] = max(1, min(30, int(memory_turns)))
        settings = update_settings(config, patch)
        return {"settings": _public_settings(settings)}

    @mcp.tool()
    def bili_pm_auto_reply_start() -> dict:
        """启动后台自动回复线程（需要写权限与已配置的 AI）。"""
        _require_write(config)
        return engine.start()

    @mcp.tool()
    def bili_pm_auto_reply_stop() -> dict:
        """停止后台自动回复线程。"""
        return engine.stop()
