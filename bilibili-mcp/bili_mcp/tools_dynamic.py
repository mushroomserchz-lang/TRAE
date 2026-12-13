"""动态工具：详情、点赞、转发。"""

from __future__ import annotations

from .client import API, VC_API, BiliClient, BiliError
from .config import Config
from .fmt import clean_html, compact, ts_text


def _require_write(config: Config) -> None:
    if not config.allow_write:
        raise BiliError(
            -403,
            "写操作已禁用：启动时加 --allow-write 或设置 BILI_MCP_ALLOW_WRITE=1 后重启。",
        )


def _fmt_dynamic(item: dict) -> dict:
    modules = item.get("modules") or {}
    author = modules.get("module_author") or {}
    dynamic = modules.get("module_dynamic") or {}
    major = dynamic.get("major") or {}
    archive = major.get("archive") or {}
    stat = modules.get("module_stat") or {}
    images = []
    draw = major.get("draw") or {}
    for pic in draw.get("items") or []:
        images.append(pic.get("src"))
    return compact(
        {
            "dynamic_id": item.get("id_str") or item.get("id"),
            "type": item.get("type"),
            "author": author.get("name"),
            "mid": author.get("mid"),
            "published_at": ts_text(author.get("pub_ts")),
            "text": clean_html((dynamic.get("desc") or {}).get("text")),
            "bvid": archive.get("bvid"),
            "video_title": clean_html(archive.get("title")),
            "images": images,
            "comments": (stat.get("comment") or {}).get("count"),
            "likes": (stat.get("like") or {}).get("count"),
            "forwards": (stat.get("forward") or {}).get("count"),
        }
    )


def register(mcp, client: BiliClient, config: Config) -> None:
    @mcp.tool()
    def bili_dynamic_detail(dynamic_id: str) -> dict:
        """查看一条动态的详情。dynamic_id 可以是数字或字符串。"""
        payload = client.request(
            "GET",
            f"{API}/x/polymer/web-dynamic/v1/detail",
            params={"id": str(dynamic_id)},
            raw=True,
        )
        if payload.get("code") != 0:
            raise BiliError(
                payload.get("code", -1), payload.get("message") or "获取动态失败"
            )
        item = (payload.get("data") or {}).get("item") or {}
        return _fmt_dynamic(item)

    @mcp.tool()
    def bili_dynamic_like(dynamic_id: str, like: bool = True) -> dict:
        """点赞或取消点赞动态（需要登录 + 写权限）。"""
        _require_write(config)
        client.request(
            "POST",
            f"{API}/x/dynamic/feed/dyn/thumb",
            data={
                "dyn_id_str": str(dynamic_id),
                "up": 1 if like else 2,
                "csrf": client.csrf,
            },
            need_login=True,
        )
        return {
            "dynamic_id": str(dynamic_id),
            "action": "点赞" if like else "取消点赞",
            "success": True,
        }

    @mcp.tool()
    def bili_dynamic_repost(dynamic_id: str, text: str = "") -> dict:
        """转发动态（需要登录 + 写权限），可附带转发语。"""
        _require_write(config)
        content = (text or "").strip()
        client.request(
            "POST",
            f"{VC_API}/dynamic_repost/v1/dynamic_repost/repost",
            data={
                "dynamic_id": str(dynamic_id),
                "content": content,
                "csrf": client.csrf,
            },
            need_login=True,
        )
        return {
            "dynamic_id": str(dynamic_id),
            "text": content,
            "message": "转发成功",
            "success": True,
        }
