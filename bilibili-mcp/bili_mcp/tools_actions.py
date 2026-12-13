"""互动/写操作工具。默认关闭，需 --allow-write 或 BILI_MCP_ALLOW_WRITE=1 开启。"""

from __future__ import annotations

from .client import API, VC_API, BiliClient, BiliError
from .config import Config
from .fmt import clean_html


def _require_write(config: Config) -> None:
    if not config.allow_write:
        raise BiliError(
            -403,
            "写操作已禁用：请在启动服务时加 --allow-write，或设置环境变量 "
            "BILI_MCP_ALLOW_WRITE=1 后重启。只读的浏览/搜索/播放工具不受影响。",
        )


def register(mcp, client: BiliClient, config: Config) -> None:
    @mcp.tool()
    def bili_like(video: str, like: bool = True) -> dict:
        """点赞或取消点赞视频（需要登录 + 写权限）。"""
        _require_write(config)
        view = client.video_view(video)
        client.request(
            "POST",
            f"{API}/x/web-interface/archive/like",
            data={"bvid": view["bvid"], "like": 1 if like else 2, "csrf": client.csrf},
            need_login=True,
        )
        return {
            "bvid": view["bvid"],
            "action": "点赞" if like else "取消点赞",
            "success": True,
        }

    @mcp.tool()
    def bili_coin(video: str, count: int = 1, also_like: bool = False) -> dict:
        """给视频投币（1~2 枚，需要登录 + 写权限）。"""
        _require_write(config)
        view = client.video_view(video)
        amount = max(1, min(2, int(count)))
        client.request(
            "POST",
            f"{API}/x/web-interface/coin/add",
            data={
                "bvid": view["bvid"],
                "multiply": amount,
                "select_like": 1 if also_like else 0,
                "csrf": client.csrf,
            },
            need_login=True,
        )
        return {
            "bvid": view["bvid"],
            "coins": amount,
            "also_like": also_like,
            "success": True,
        }

    @mcp.tool()
    def bili_triple(video: str) -> dict:
        """一键三连：点赞 + 投币 + 收藏（需要登录 + 写权限）。"""
        _require_write(config)
        view = client.video_view(video)
        data = client.request(
            "POST",
            f"{API}/x/web-interface/archive/like/triple",
            data={"bvid": view["bvid"], "csrf": client.csrf},
            need_login=True,
        )
        return {"bvid": view["bvid"], "result": data, "success": True}

    @mcp.tool()
    def bili_favorite(
        video: str,
        add: bool = True,
        folder_ids: list[int] | None = None,
    ) -> dict:
        """收藏或取消收藏视频（需要登录 + 写权限）。

        不传 folder_ids 时，收藏会自动选择「默认收藏夹」；取消收藏必须指定 folder_ids。
        """
        _require_write(config)
        view = client.video_view(video)
        ids = [int(item) for item in (folder_ids or [])]
        if add and not ids:
            folders = client.request(
                "GET",
                f"{API}/x/v3/fav/folder/created/list-all",
                params={"up_mid": client.nav().get("mid")},
                need_login=True,
            )
            candidates = folders.get("list") or []
            if not candidates:
                raise BiliError(-2, "账号下没有可用的收藏夹")
            default = next(
                (item for item in candidates if "默认" in (item.get("name") or "")),
                candidates[0],
            )
            ids = [int(default["id"])]
        if not add and not ids:
            raise BiliError(-2, "取消收藏需要指定 folder_ids（可先用 bili_favorite_folders 查询）")
        payload = {
            "rid": view["aid"],
            "type": 2,
            "csrf": client.csrf,
        }
        if add:
            payload["add_media_ids"] = ",".join(str(item) for item in ids)
        else:
            payload["del_media_ids"] = ",".join(str(item) for item in ids)
        client.request(
            "POST",
            f"{API}/x/v3/fav/resource/deal",
            data=payload,
            need_login=True,
        )
        return {
            "bvid": view["bvid"],
            "title": clean_html(view.get("title")),
            "folder_ids": ids,
            "action": "收藏" if add else "取消收藏",
            "success": True,
        }

    @mcp.tool()
    def bili_follow(mid: int, follow: bool = True) -> dict:
        """关注或取关某个用户（需要登录 + 写权限）。"""
        _require_write(config)
        client.request(
            "POST",
            f"{API}/x/relation/modify",
            data={
                "fid": int(mid),
                "act": 1 if follow else 2,
                "re_src": 11,
                "csrf": client.csrf,
            },
            need_login=True,
        )
        return {
            "mid": int(mid),
            "action": "关注" if follow else "取消关注",
            "success": True,
        }

    @mcp.tool()
    def bili_post_comment(video: str, message: str) -> dict:
        """在视频下发评论（需要登录 + 写权限）。"""
        _require_write(config)
        text = (message or "").strip()
        if not text:
            raise BiliError(-2, "评论内容不能为空")
        view = client.video_view(video)
        data = client.request(
            "POST",
            f"{API}/x/v2/reply/add",
            data={
                "oid": view["aid"],
                "type": 1,
                "message": text,
                "plat": 1,
                "csrf": client.csrf,
            },
            need_login=True,
        )
        return {
            "bvid": view["bvid"],
            "rpid": (data or {}).get("rpid"),
            "message": "评论已发布",
            "success": True,
        }

    @mcp.tool()
    def bili_send_danmaku(
        video: str,
        text: str,
        page: int = 1,
        progress_seconds: float = 1.0,
        color: int = 16777215,
        mode: int = 1,
    ) -> dict:
        """发送弹幕（需要登录 + 写权限）。mode: 1=滚动, 4=底部, 5=顶部。"""
        _require_write(config)
        content = (text or "").strip()
        if not content:
            raise BiliError(-2, "弹幕内容不能为空")
        if len(content) > 100:
            raise BiliError(-2, "弹幕最长 100 个字符")
        ctx = client.video_cid(video, page)
        data = client.request(
            "POST",
            f"{API}/x/v2/dm/post",
            data={
                "type": 1,
                "oid": ctx["cid"],
                "msg": content,
                "progress": int(max(0, float(progress_seconds)) * 1000),
                "color": int(color),
                "fontsize": 25,
                "pool": 0,
                "mode": int(mode),
                "plat": 1,
                "csrf": client.csrf,
            },
            need_login=True,
        )
        return {
            "bvid": ctx["bvid"],
            "cid": ctx["cid"],
            "dmid": (data or {}).get("dmid"),
            "message": "弹幕已发送",
            "success": True,
        }

    @mcp.tool()
    def bili_report_progress(
        video: str, progress_seconds: float, page: int = 1
    ) -> dict:
        """上报观看进度（会写入 B 站观看历史，需要登录 + 写权限）。"""
        _require_write(config)
        ctx = client.video_cid(video, page)
        client.request(
            "POST",
            f"{API}/x/v2/history/report",
            data={
                "aid": ctx["aid"],
                "cid": ctx["cid"],
                "progress": int(max(0, float(progress_seconds))),
                "platform": "web",
                "csrf": client.csrf,
            },
            need_login=True,
        )
        return {
            "bvid": ctx["bvid"],
            "cid": ctx["cid"],
            "progress_seconds": int(progress_seconds),
            "success": True,
        }

    @mcp.tool()
    def bili_favorite_folder_create(name: str, private: bool = False) -> dict:
        """新建收藏夹（需要登录 + 写权限）。private=True 表示私密收藏夹。"""
        _require_write(config)
        title = (name or "").strip()
        if not title:
            raise BiliError(-2, "收藏夹名称不能为空")
        if len(title) > 20:
            raise BiliError(-2, "收藏夹名称最长 20 个字符")
        data = client.request(
            "POST",
            f"{API}/x/v3/fav/folder/add",
            data={"title": title, "privacy": 1 if private else 0, "csrf": client.csrf},
            need_login=True,
        )
        return {
            "id": (data or {}).get("id"),
            "name": title,
            "private": private,
            "success": True,
        }

    @mcp.tool()
    def bili_favorite_folder_delete(media_id: int) -> dict:
        """删除收藏夹（需要登录 + 写权限，操作不可撤销）。"""
        _require_write(config)
        client.request(
            "POST",
            f"{API}/x/v3/fav/folder/del",
            data={"media_ids": str(int(media_id)), "csrf": client.csrf},
            need_login=True,
        )
        return {"media_id": int(media_id), "success": True}

    @mcp.tool()
    def bili_publish_dynamic(text: str) -> dict:
        """发布一条纯文字动态（需要登录 + 写权限）。长度 1~2000 字。"""
        _require_write(config)
        content = (text or "").strip()
        if not content:
            raise BiliError(-2, "动态内容不能为空")
        if len(content) > 2000:
            raise BiliError(-2, "动态正文最长 2000 字")
        data = client.request(
            "POST",
            f"{VC_API}/dynamic_svr/v1/dynamic_svr/create",
            data={
                "dynamic_id": 0,
                "type": 4,
                "rid": 0,
                "content": content,
                "ctrl": "",
                "csrf": client.csrf,
            },
            need_login=True,
        )
        return {
            "dynamic_id": (data or {}).get("dynamic_id")
            or (data or {}).get("dynamicId"),
            "message": "动态已发布",
            "success": True,
        }
