"""发现类工具：搜索、热门、排行榜、首页推荐、关注动态。"""

from __future__ import annotations

from typing import Literal

from .client import API, BiliClient
from .fmt import clean_html, compact, fmt_search_video, fmt_user, ts_text


def register(mcp, client: BiliClient) -> None:
    @mcp.tool()
    def bili_search(
        keyword: str,
        kind: Literal["video", "user", "bangumi", "live", "article"] = "video",
        page: int = 1,
        page_size: int = 20,
        order: Literal["totalrank", "click", "pubdate", "dm", "stow"] = "totalrank",
    ) -> dict:
        """搜索 B 站内容。

        kind: video=视频, user=用户, bangumi=番剧, live=直播间, article=专栏。
        order 仅对视频有效：totalrank=综合, click=播放最多, pubdate=最新, dm=弹幕, stow=收藏。
        """
        mapping = {
            "video": "video",
            "user": "bili_user",
            "bangumi": "media_bangumi",
            "live": "live_room",
            "article": "article",
        }
        params = {
            "search_type": mapping[kind],
            "keyword": keyword,
            "page": max(1, int(page)),
            "page_size": max(1, min(50, int(page_size))),
        }
        if kind == "video":
            params["order"] = order
        data = client.request(
            "GET", f"{API}/x/web-interface/wbi/search/type", params=params, wbi=True
        )
        items = data.get("result") or []
        total = data.get("numResults")

        if kind == "video":
            formatted = [fmt_search_video(item) for item in items]
        elif kind == "user":
            formatted = [fmt_user(item) for item in items]
        elif kind == "bangumi":
            formatted = [
                compact(
                    {
                        "title": clean_html(item.get("title")),
                        "season_id": item.get("season_id"),
                        "media_id": item.get("media_id"),
                        "type": item.get("season_type_name"),
                        "cover": item.get("cover"),
                        "evaluate": clean_html(item.get("evaluate"))[:120],
                        "episodes": len(item.get("eps") or []),
                        "url": f"https://www.bilibili.com/bangumi/media/md{item.get('media_id')}"
                        if item.get("media_id")
                        else None,
                    }
                )
                for item in items
            ]
        elif kind == "live":
            formatted = [
                compact(
                    {
                        "room_id": item.get("roomid"),
                        "title": clean_html(item.get("title")),
                        "anchor": clean_html(item.get("uname")),
                        "online": item.get("online"),
                        "cover": item.get("cover"),
                        "url": f"https://live.bilibili.com/{item.get('roomid')}"
                        if item.get("roomid")
                        else None,
                    }
                )
                for item in items
            ]
        else:
            formatted = [
                compact(
                    {
                        "id": item.get("id"),
                        "title": clean_html(item.get("title")),
                        "author": clean_html(item.get("author")),
                        "summary": clean_html(item.get("desc"))[:150],
                        "views": item.get("view"),
                        "likes": item.get("like"),
                        "published_at": ts_text(item.get("publish_time")),
                        "url": f"https://www.bilibili.com/read/cv{item.get('id')}"
                        if item.get("id")
                        else None,
                    }
                )
                for item in items
            ]
        return {
            "keyword": keyword,
            "kind": kind,
            "page": int(page),
            "total": total,
            "items": formatted,
        }

    @mcp.tool()
    def bili_search_suggest(keyword: str) -> dict:
        """获取搜索联想词（输入补全），适合在正式搜索前确认关键词。"""
        payload = client.request(
            "GET",
            "https://s.search.bilibili.com/main/suggest",
            params={"term": keyword},
            raw=True,
        )
        result = payload.get("result") or {}
        return {
            "keyword": keyword,
            "items": [
                clean_html(item.get("value") or item.get("term"))
                for item in (result.get("tag") or [])[:15]
            ],
        }

    @mcp.tool()
    def bili_hot_search() -> dict:
        """获取 B 站当前热搜词。"""
        payload = client.request(
            "GET", "https://s.search.bilibili.com/main/hotword", raw=True
        )
        items = payload.get("list") or []
        return {
            "items": [
                compact(
                    {
                        "keyword": item.get("keyword"),
                        "name": item.get("show_name"),
                        "score": item.get("score"),
                        "url": item.get("url"),
                    }
                )
                for item in items[:30]
            ]
        }

    @mcp.tool()
    def bili_popular(page: int = 1, page_size: int = 20) -> dict:
        """获取综合热门视频列表（无需登录）。"""
        data = client.request(
            "GET",
            f"{API}/x/web-interface/popular",
            params={"pn": max(1, int(page)), "ps": max(1, min(50, int(page_size)))},
        )
        items = data.get("list") or []
        return {
            "page": int(page),
            "no_more": data.get("no_more"),
            "items": [
                {
                    **fmt_search_video(item),
                }
                for item in items
            ],
        }

    @mcp.tool()
    def bili_ranking(
        rid: int = 0,
        kind: Literal["all", "origin", "rookie"] = "all",
    ) -> dict:
        """获取排行榜。rid 为分区 ID（0=全站），kind: all=总榜, origin=原创, rookie=新人。"""
        data = client.request(
            "GET",
            f"{API}/x/web-interface/ranking/v2",
            params={"rid": int(rid), "type": kind},
        )
        items = data.get("list") or []
        return {
            "rid": int(rid),
            "kind": kind,
            "note": data.get("note"),
            "items": [fmt_search_video(item) for item in items],
        }

    @mcp.tool()
    def bili_home_recommend(page: int = 1, page_size: int = 12) -> dict:
        """获取 B 站首页推荐流（未登录可用，登录后更贴近个人兴趣）。"""
        params = {
            "ps": max(1, min(30, int(page_size))),
            "fresh_type": 3,
            "fresh_idx": max(1, int(page)),
            "fresh_idx_1h": max(1, int(page)),
            "brush": 0,
            "homepage_ver": 1,
            "feed_version": "V8",
        }
        data = client.request(
            "GET",
            f"{API}/x/web-interface/wbi/index/top/feed/rcmd",
            params=params,
            wbi=True,
        )
        items = []
        for item in data.get("item") or []:
            if not item.get("bvid"):
                continue
            reason = item.get("rcmd_reason")
            if isinstance(reason, dict):
                reason = reason.get("content")
            items.append(
                compact(
                    {
                        **fmt_search_video(item),
                        "reason": clean_html(reason),
                    }
                )
            )
        return {"page": int(page), "items": items}

    @mcp.tool()
    def bili_dynamic_feed(
        kind: Literal["all", "video", "article"] = "all",
        page: int = 1,
    ) -> dict:
        """查看关注动态（需要登录）。kind: all/video/article。"""
        data = client.request(
            "GET",
            f"{API}/x/polymer/web-dynamic/v1/feed/all",
            params={"type": kind, "page": max(1, int(page)), "offset": ""},
            need_login=True,
        )
        results = []
        for item in data.get("items") or []:
            modules = item.get("modules") or {}
            author = modules.get("module_author") or {}
            dynamic = modules.get("module_dynamic") or {}
            major = dynamic.get("major") or {}
            archive = major.get("archive") or {}
            stat = modules.get("module_stat") or {}
            results.append(
                compact(
                    {
                        "dynamic_id": item.get("id_str") or item.get("id"),
                        "type": item.get("type"),
                        "author": author.get("name"),
                        "mid": author.get("mid"),
                        "published_at": ts_text(author.get("pub_ts")),
                        "text": clean_html((dynamic.get("desc") or {}).get("text")),
                        "bvid": archive.get("bvid"),
                        "video_title": clean_html(archive.get("title")),
                        "comments": (stat.get("comment") or {}).get("count"),
                        "likes": (stat.get("like") or {}).get("count"),
                    }
                )
            )
        return {"kind": kind, "page": int(page), "has_more": data.get("has_more"), "items": results}
