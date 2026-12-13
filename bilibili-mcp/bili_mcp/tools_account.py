"""账号类工具：用户资料、投稿、关注列表、历史、稍后再看、收藏夹、未读消息。"""

from __future__ import annotations

from .client import API, BiliClient
from .fmt import clean_html, compact, duration_text, fmt_search_video, fmt_user, ts_text

# 空间接口的风控指纹参数，能显著降低 -352 的概率
SPACE_EXTRA = {
    "platform": "web",
    "web_location": 1550101,
    "dm_img_list": "[]",
    "dm_img_str": "V2ViR0wgMS4wIChPcGVuR0wgRVMgMi4wIENocm9taXVtKQ",
    "dm_cover_img_str": "QU5HTEUgKEludGVsLCBJbnRlbChSKSBVSEQgR3JhcGhpY3MgNjMwICgweDAwMDAzRTlCKSBEaXJlY3QzRDExIHZzXzVfMCBwc181XzApLCBvciBzaW1pbGFy",
    "dm_img_inter": '{"ds":[],"wh":[0,0,0],"of":[0,0,0]}',
}


def _space_params(**extra) -> dict:
    return {**SPACE_EXTRA, **extra}


def register(mcp, client: BiliClient) -> None:
    @mcp.tool()
    def bili_user_info(mid: int) -> dict:
        """查看 UP 主/用户资料：昵称、签名、等级、粉丝数、投稿数、认证信息。"""
        data = client.request(
            "GET",
            f"{API}/x/space/wbi/acc/info",
            params=_space_params(mid=int(mid)),
            wbi=True,
        )
        info = fmt_user(data)
        try:
            stat = client.request(
                "GET", f"{API}/x/relation/stat", params={"vmid": int(mid)}
            )
            info.update(
                compact(
                    {
                        "fans": stat.get("follower"),
                        "following": stat.get("following"),
                    }
                )
            )
        except Exception:
            pass
        return info

    @mcp.tool()
    def bili_user_videos(
        mid: int,
        page: int = 1,
        page_size: int = 20,
        keyword: str = "",
        order: str = "pubdate",
    ) -> dict:
        """查看某个 UP 主的投稿视频。order: pubdate=最新, click=播放最多, stow=收藏最多。"""
        data = client.request(
            "GET",
            f"{API}/x/space/wbi/arc/search",
            params=_space_params(
                mid=int(mid),
                pn=max(1, int(page)),
                ps=max(1, min(50, int(page_size))),
                keyword=keyword or None,
                order=order,
            ),
            wbi=True,
        )
        listing = (data.get("list") or {}) if isinstance(data, dict) else {}
        items = []
        for item in listing.get("vlist") or []:
            items.append(
                compact(
                    {
                        "bvid": item.get("bvid"),
                        "aid": item.get("aid"),
                        "title": clean_html(item.get("title")),
                        "cover": item.get("pic"),
                        "duration_text": duration_text(item.get("length")),
                        "views": item.get("play"),
                        "danmaku": item.get("video_review"),
                        "replies": item.get("comment"),
                        "published_at": ts_text(item.get("created")),
                        "url": f"https://www.bilibili.com/video/{item.get('bvid')}"
                        if item.get("bvid")
                        else None,
                    }
                )
            )
        page_info = data.get("page") or {}
        return {
            "mid": int(mid),
            "page": page_info.get("pn") or int(page),
            "total": page_info.get("count"),
            "items": items,
        }

    @mcp.tool()
    def bili_followings(mid: int = 0, page: int = 1, page_size: int = 20) -> dict:
        """查看关注列表（需要登录）。mid=0 表示查看自己的关注。"""
        target = int(mid) or int(client.nav().get("mid") or 0)
        data = client.request(
            "GET",
            f"{API}/x/relation/followings",
            params={
                "vmid": target,
                "pn": max(1, int(page)),
                "ps": max(1, min(50, int(page_size))),
                "order_type": "attention",
            },
            need_login=True,
        )
        items = []
        for user in data.get("list") or []:
            items.append(
                compact(
                    {
                        "mid": user.get("mid"),
                        "name": clean_html(user.get("uname")),
                        "sign": clean_html(user.get("sign")),
                        "avatar": user.get("face"),
                        "official": clean_html(
                            ((user.get("official_verify") or {}).get("desc"))
                        ),
                    }
                )
            )
        return {"mid": target, "total": data.get("total"), "items": items}

    @mcp.tool()
    def bili_history(page: int = 1, page_size: int = 20) -> dict:
        """查看自己的观看历史（需要登录）。page 从 1 开始，逐页游标拉取。"""
        pages = max(1, min(10, int(page)))
        cursor = {"max": 0, "view_at": 0, "business": ""}
        data: dict = {}
        for _ in range(pages):
            data = client.request(
                "GET",
                f"{API}/x/web-interface/history/cursor",
                params={**cursor, "ps": max(1, min(30, int(page_size)))},
                need_login=True,
            )
            cursor_info = data.get("cursor") or {}
            cursor = {
                "max": cursor_info.get("max", 0),
                "view_at": cursor_info.get("view_at", 0),
                "business": "",
            }
            if not data.get("list"):
                break
        items = []
        for item in data.get("list") or []:
            history = item.get("history") or {}
            if item.get("business") not in (None, "archive", "live", "article"):
                continue
            items.append(
                compact(
                    {
                        "title": clean_html(item.get("title")),
                        "author": clean_html(item.get("author_name")),
                        "bvid": history.get("bvid"),
                        "cid": history.get("cid"),
                        "page": history.get("page"),
                        "part": clean_html(item.get("part")),
                        "cover": item.get("cover"),
                        "duration_text": duration_text(item.get("duration")),
                        "progress_text": duration_text(item.get("progress")),
                        "progress_seconds": item.get("progress"),
                        "watched_at": ts_text(item.get("view_at")),
                        "business": item.get("business"),
                    }
                )
            )
        return {"page": pages, "items": items}

    @mcp.tool()
    def bili_watch_later() -> dict:
        """查看稍后再看列表（需要登录）。"""
        data = client.request(
            "GET", f"{API}/x/v2/history/toview", need_login=True
        )
        items = []
        for item in data.get("list") or []:
            items.append(
                compact(
                    {
                        **fmt_search_video(item),
                        "added_at": ts_text(item.get("add_at")),
                        "progress_seconds": item.get("progress"),
                    }
                )
            )
        return {"count": data.get("count"), "items": items}

    @mcp.tool()
    def bili_watch_later_add(video: str) -> dict:
        """把视频加入稍后再看（需要登录，写操作）。"""
        view = client.video_view(video)
        client.request(
            "POST",
            f"{API}/x/v2/history/toview/add",
            data={"aid": view["aid"], "csrf": client.csrf},
            need_login=True,
        )
        return {
            "bvid": view["bvid"],
            "title": clean_html(view.get("title")),
            "message": "已加入稍后再看",
        }

    @mcp.tool()
    def bili_watch_later_remove(video: str) -> dict:
        """把视频从稍后再看移除（需要登录，写操作）。"""
        view = client.video_view(video)
        client.request(
            "POST",
            f"{API}/x/v2/history/toview/del",
            data={"aid": view["aid"], "csrf": client.csrf},
            need_login=True,
        )
        return {"bvid": view["bvid"], "message": "已从稍后再看移除"}

    @mcp.tool()
    def bili_favorite_folders(mid: int = 0) -> dict:
        """列出收藏夹（需要登录）。mid=0 表示自己的收藏夹。"""
        target = int(mid) or int(client.nav().get("mid") or 0)
        data = client.request(
            "GET",
            f"{API}/x/v3/fav/folder/created/list-all",
            params={"up_mid": target},
            need_login=True,
        )
        items = [
            compact(
                {
                    "id": folder.get("id"),
                    "name": folder.get("name"),
                    "media_count": folder.get("media_count"),
                    "is_default": bool(folder.get("attr") == 0),
                }
            )
            for folder in data.get("list") or []
        ]
        return {"mid": target, "items": items}

    @mcp.tool()
    def bili_favorite_list(media_id: int, page: int = 1, page_size: int = 20) -> dict:
        """查看某个收藏夹里的视频（需要登录）。media_id 来自 bili_favorite_folders。"""
        data = client.request(
            "GET",
            f"{API}/x/v3/fav/resource/list",
            params={
                "media_id": int(media_id),
                "pn": max(1, int(page)),
                "ps": max(1, min(40, int(page_size))),
                "platform": "web",
            },
            need_login=True,
        )
        info = data.get("info") or {}
        items = []
        for media in data.get("medias") or []:
            upper = media.get("upper") or {}
            cnt = media.get("cnt_info") or {}
            items.append(
                compact(
                    {
                        "bvid": media.get("bvid"),
                        "aid": media.get("id"),
                        "title": clean_html(media.get("title")),
                        "cover": media.get("cover"),
                        "duration_text": duration_text(media.get("duration")),
                        "author": clean_html(upper.get("name")),
                        "mid": upper.get("mid"),
                        "views": cnt.get("play"),
                        "favorited_at": ts_text(media.get("fav_time")),
                        "url": f"https://www.bilibili.com/video/{media.get('bvid')}"
                        if media.get("bvid")
                        else None,
                    }
                )
            )
        return {
            "folder": clean_html(info.get("title")),
            "media_count": info.get("media_count"),
            "has_more": data.get("has_more"),
            "items": items,
        }

    @mcp.tool()
    def bili_unread_messages() -> dict:
        """查看消息中心未读数（需要登录）。"""
        data = client.request(
            "GET", f"{API}/x/msgfeed/unread", need_login=True
        )
        return {"unread": data}
