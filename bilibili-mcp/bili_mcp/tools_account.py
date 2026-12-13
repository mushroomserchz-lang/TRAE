"""账号类工具：用户资料、投稿、关注列表、历史、稍后再看、收藏夹、未读消息。"""

from __future__ import annotations

from .client import API, BiliClient, BiliError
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
    def bili_user_seasons(mid: int, page: int = 1, page_size: int = 20) -> dict:
        """查看 UP 主的合集与系列（公开信息）。"""
        data = client.request(
            "GET",
            f"{API}/x/polymer/web-space/seasons_series_list",
            params={
                "mid": int(mid),
                "page_num": max(1, int(page)),
                "page_size": max(1, min(50, int(page_size))),
            },
        )
        lists = data.get("items_lists") or {}
        groups = []
        for kind, key in (("season", "seasons_list"), ("series", "series_list")):
            for item in lists.get(key) or []:
                meta = item.get("meta") or {}
                archives = [
                    fmt_search_video(archive) for archive in item.get("archives") or []
                ]
                groups.append(
                    compact(
                        {
                            "kind": kind,
                            "id": meta.get("season_id") or meta.get("series_id"),
                            "name": clean_html(meta.get("name") or meta.get("title")),
                            "cover": meta.get("cover"),
                            "description": clean_html(meta.get("description"))[:200],
                            "total": meta.get("total"),
                            "archives": archives,
                        }
                    )
                )
        page_info = lists.get("page") or {}
        return {"mid": int(mid), "total": page_info.get("total"), "items": groups}

    @mcp.tool()
    def bili_season_archives(
        mid: int,
        season_id: int = 0,
        series_id: int = 0,
        page: int = 1,
        page_size: int = 30,
    ) -> dict:
        """查看某个合集（season_id）或系列（series_id）下的全部视频。"""
        if not season_id and not series_id:
            raise BiliError(-2, "请提供 season_id 或 series_id")
        if season_id:
            url = f"{API}/x/polymer/web-space/seasons_archives_list"
            key = "season_id"
            value = int(season_id)
        else:
            url = f"{API}/x/polymer/web-space/series_archives_list"
            key = "series_id"
            value = int(series_id)
        data = client.request(
            "GET",
            url,
            params={
                "mid": int(mid),
                key: value,
                "sort_reverse": "false",
                "page_num": max(1, int(page)),
                "page_size": max(1, min(50, int(page_size))),
            },
        )
        items = []
        for archive in data.get("archives") or []:
            items.append(
                compact(
                    {
                        "bvid": archive.get("bvid"),
                        "aid": archive.get("aid"),
                        "title": clean_html(archive.get("title")),
                        "cover": archive.get("pic"),
                        "duration_text": duration_text(archive.get("duration")),
                        "views": (archive.get("stat") or {}).get("view"),
                        "danmaku": (archive.get("stat") or {}).get("danmaku"),
                        "published_at": ts_text(archive.get("pubdate")),
                        "url": f"https://www.bilibili.com/video/{archive.get('bvid')}"
                        if archive.get("bvid")
                        else None,
                    }
                )
            )
        page_info = data.get("page") or {}
        return {
            "mid": int(mid),
            "season_id": int(season_id) or None,
            "series_id": int(series_id) or None,
            "page": page_info.get("page_num") or int(page),
            "total": page_info.get("total"),
            "items": items,
        }

    @mcp.tool()
    def bili_followers(mid: int = 0, page: int = 1, page_size: int = 20) -> dict:
        """查看粉丝列表（需要登录）。mid=0 表示查看自己的粉丝。"""
        target = int(mid) or int(client.nav().get("mid") or 0)
        data = client.request(
            "GET",
            f"{API}/x/relation/followers",
            params={
                "vmid": target,
                "pn": max(1, int(page)),
                "ps": max(1, min(50, int(page_size))),
                "order": "desc",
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
                    }
                )
            )
        return {"mid": target, "total": data.get("total"), "items": items}

    @mcp.tool()
    def bili_relation_status(mid: int) -> dict:
        """查询自己与某个用户的关注关系（需要登录）。"""
        data = client.request(
            "GET",
            f"{API}/x/relation",
            params={"fid": int(mid)},
            need_login=True,
        )
        attribute = data.get("attribute")
        return {
            "mid": int(mid),
            "attribute": attribute,
            "following": attribute in (2, 6, 130),
            "mutual": attribute == 6,
            "blocked": attribute in (128, 130),
        }

    @mcp.tool()
    def bili_account_overview() -> dict:
        """账号概览：昵称、等级、硬币、粉丝/关注数、未读消息、写权限状态。"""
        nav = client.nav(force=True)
        if not nav.get("isLogin"):
            raise BiliError(-101, "账号未登录，请先扫码或导入 Cookie")
        mid = nav.get("mid")
        stat = client.request("GET", f"{API}/x/relation/stat", params={"vmid": mid})
        try:
            unread = client.request("GET", f"{API}/x/msgfeed/unread", need_login=True)
        except BiliError:
            unread = {}
        return {
            "mid": mid,
            "name": nav.get("uname"),
            "avatar": nav.get("face"),
            "level": (nav.get("level_info") or {}).get("current_level"),
            "coins": nav.get("money"),
            "vip": bool(nav.get("vipStatus")),
            "following": stat.get("following"),
            "followers": stat.get("follower"),
            "unread": unread,
            "write_enabled": client.cfg.allow_write,
        }

    @mcp.tool()
    def bili_unread_messages() -> dict:
        """查看消息中心未读数（需要登录）。"""
        data = client.request(
            "GET", f"{API}/x/msgfeed/unread", need_login=True
        )
        return {"unread": data}
