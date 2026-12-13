"""移动端 MCP 的扩展工具集（与桌面版保持同一套能力）。"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from .client import API, LIVE_API, VC_API, BiliError
from .fmt import clean_html, compact, duration_text, fmt_search_video, fmt_user, ts_text
from .live_danmaku import fetch_live_danmaku
from .pm import fetch_messages, fetch_sessions, send_message
from .store import load_settings, update_settings
from .tools_account import SPACE_EXTRA
from .tools_dynamic import _fmt_dynamic


def _schema(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or []}


def _need_write(state) -> None:
    if not state.write_enabled():
        raise BiliError(-403, "写操作未开启，请在应用设置中打开")


def _space(**extra) -> dict:
    return {**SPACE_EXTRA, **extra}


def build_extra_tools(state, helpers: dict) -> list[dict]:
    client = state.client
    config = state.config
    video_info = helpers["video_info"]
    play_urls = helpers["play_urls"]
    search = helpers["search"]
    feed = helpers["feed"]
    live_stream = helpers["live_stream"]
    dash_from_pgc = helpers["dash_from_pgc"]

    def logout(args: dict) -> dict:
        client.logout()
        return {"logged_in": False, "message": "已退出登录"}

    def search_suggest(args: dict) -> dict:
        payload = client.request(
            "GET",
            "https://s.search.bilibili.com/main/suggest",
            params={"term": args["keyword"]},
            raw=True,
        )
        result = payload.get("result") or {}
        return {
            "keyword": args["keyword"],
            "items": [
                clean_html(item.get("value") or item.get("term"))
                for item in (result.get("tag") or [])[:15]
            ],
        }

    def hot_search(args: dict) -> dict:
        payload = client.request(
            "GET", "https://s.search.bilibili.com/main/hotword", raw=True
        )
        return {
            "items": [
                compact(
                    {
                        "keyword": item.get("keyword"),
                        "name": item.get("show_name"),
                        "url": item.get("url"),
                    }
                )
                for item in (payload.get("list") or [])[:30]
            ]
        }

    def popular(args: dict) -> dict:
        data = client.request(
            "GET",
            f"{API}/x/web-interface/popular",
            params={
                "pn": max(1, int(args.get("page", 1))),
                "ps": max(1, min(50, int(args.get("page_size", 20)))),
            },
        )
        return {
            "items": [fmt_search_video(item) for item in data.get("list") or []],
            "no_more": data.get("no_more"),
        }

    def ranking(args: dict) -> dict:
        data = client.request(
            "GET",
            f"{API}/x/web-interface/ranking/v2",
            params={"rid": int(args.get("rid", 0)), "type": args.get("kind", "all")},
        )
        return {
            "items": [fmt_search_video(item) for item in data.get("list") or []],
            "note": data.get("note"),
        }

    def dynamic_feed(args: dict) -> dict:
        data = client.request(
            "GET",
            f"{API}/x/polymer/web-dynamic/v1/feed/all",
            params={
                "type": args.get("kind", "all"),
                "page": max(1, int(args.get("page", 1))),
                "offset": "",
            },
            need_login=True,
        )
        return {
            "items": [_fmt_dynamic(item) for item in data.get("items") or []],
            "has_more": data.get("has_more"),
        }

    def video_related(args: dict) -> dict:
        view = client.video_view(args["video"])
        data = client.request(
            "GET",
            f"{API}/x/web-interface/archive/related",
            params={"bvid": view["bvid"]},
        )
        return {
            "bvid": view["bvid"],
            "items": [
                fmt_search_video(item)
                for item in (data or [])[: max(1, int(args.get("limit", 10)))]
            ],
        }

    def subtitles(args: dict) -> dict:
        ctx = client.video_cid(args["video"], args.get("page", 1))
        data = client.request(
            "GET",
            f"{API}/x/player/wbi/v2",
            params={"bvid": ctx["bvid"], "cid": ctx["cid"]},
            wbi=True,
        )
        subtitle = data.get("subtitle") or {}
        items = []
        for meta in subtitle.get("subtitles") or []:
            url = meta.get("subtitle_url") or ""
            if url.startswith("//"):
                url = "https:" + url
            entry = compact(
                {
                    "lan": meta.get("lan"),
                    "language": meta.get("lan_doc"),
                    "url": url,
                }
            )
            if args.get("with_text", True) and url:
                try:
                    payload = client.request("GET", url, raw=True)
                    lines = []
                    for item in (payload or {}).get("body") or []:
                        try:
                            start = int(float(item.get("from") or 0))
                        except (TypeError, ValueError):
                            start = 0
                        minutes, seconds = divmod(start, 60)
                        lines.append(
                            f"[{minutes:02d}:{seconds:02d}] {item.get('content') or ''}"
                        )
                    text = "\n".join(lines)
                    entry["text"] = text[:12000]
                    if len(text) > 12000:
                        entry["truncated"] = True
                except BiliError as exc:
                    entry["error"] = str(exc)
            items.append(entry)
        return {"bvid": ctx["bvid"], "count": len(items), "items": items}

    def ai_summary(args: dict) -> dict:
        view = client.video_view(args["video"])
        ctx = client.video_cid(args["video"], args.get("page", 1))
        data = client.request(
            "GET",
            f"{API}/x/web-interface/view/conclusion/get",
            params={
                "bvid": ctx["bvid"],
                "cid": ctx["cid"],
                "up_mid": (view.get("owner") or {}).get("mid"),
            },
            wbi=True,
            need_login=True,
        )
        model = data.get("model_result") or {}
        return {
            "available": bool(model),
            "summary": model.get("summary"),
            "outline": [
                {
                    "title": section.get("title"),
                    "points": [
                        compact(
                            {
                                "timestamp": point.get("timestamp"),
                                "content": point.get("content"),
                            }
                        )
                        for point in section.get("part_outline") or []
                    ],
                }
                for section in model.get("outline") or []
            ],
        }

    def video_danmaku(args: dict) -> dict:
        ctx = client.video_cid(args["video"], args.get("page", 1))
        content = client.get_bytes(
            f"{API}/x/v1/dm/list.so", params={"oid": ctx["cid"]}
        )
        root = ET.fromstring(content)
        items = []
        for node in root.findall("d"):
            attrs = (node.get("p") or "").split(",")
            if len(attrs) < 4:
                continue
            try:
                start = float(attrs[0])
                color = int(attrs[3])
            except ValueError:
                continue
            items.append(
                {
                    "time": round(start, 2),
                    "time_text": duration_text(start),
                    "color": f"#{color:06x}",
                    "text": (node.text or "").strip(),
                }
            )
        items.sort(key=lambda item: item["time"])
        limit = max(1, min(1000, int(args.get("limit", 200))))
        return {"total": len(items), "items": items[:limit]}

    def video_online(args: dict) -> dict:
        ctx = client.video_cid(args["video"], args.get("page", 1))
        data = client.request(
            "GET",
            f"{API}/x/player/online/total",
            params={"bvid": ctx["bvid"], "cid": ctx["cid"]},
        )
        return {
            "bvid": ctx["bvid"],
            "total_online": data.get("total"),
            "count": data.get("count"),
        }

    def bangumi_follow_list(args: dict) -> dict:
        type_map = {
            "bangumi": 1,
            "cinema": 2,
            "documentary": 3,
            "guochuang": 4,
            "tv": 5,
        }
        kind = args.get("kind", "bangumi")
        data = client.request(
            "GET",
            f"{API}/x/space/bangumi/follow/list",
            params={
                "type": type_map.get(kind, 1),
                "follow_status": 0,
                "vmid": client.nav().get("mid"),
                "pn": max(1, int(args.get("page", 1))),
                "ps": max(1, min(50, int(args.get("page_size", 20)))),
            },
            need_login=True,
        )
        return {
            "kind": kind,
            "total": data.get("total"),
            "items": [
                compact(
                    {
                        "season_id": item.get("season_id"),
                        "title": clean_html(item.get("title")),
                        "cover": item.get("cover"),
                        "total_episodes": item.get("total_count"),
                        "new_episode": clean_html(
                            (item.get("new_ep") or {}).get("index_show")
                        ),
                    }
                )
                for item in data.get("list") or []
            ],
        }

    def user_info(args: dict) -> dict:
        data = client.request(
            "GET",
            f"{API}/x/space/wbi/acc/info",
            params=_space(mid=int(args["mid"])),
            wbi=True,
        )
        info = fmt_user(data)
        try:
            stat = client.request(
                "GET", f"{API}/x/relation/stat", params={"vmid": int(args["mid"])}
            )
            info["fans"] = stat.get("follower")
            info["following"] = stat.get("following")
        except BiliError:
            pass
        return info

    def user_videos(args: dict) -> dict:
        data = client.request(
            "GET",
            f"{API}/x/space/wbi/arc/search",
            params=_space(
                mid=int(args["mid"]),
                pn=max(1, int(args.get("page", 1))),
                ps=max(1, min(50, int(args.get("page_size", 20)))),
                keyword=args.get("keyword") or None,
                order=args.get("order", "pubdate"),
            ),
            wbi=True,
        )
        listing = (data.get("list") or {}) if isinstance(data, dict) else {}
        return {
            "mid": int(args["mid"]),
            "total": (data.get("page") or {}).get("count"),
            "items": [
                compact(
                    {
                        "bvid": item.get("bvid"),
                        "title": clean_html(item.get("title")),
                        "cover": item.get("pic"),
                        "duration_text": duration_text(item.get("length")),
                        "views": item.get("play"),
                        "published_at": ts_text(item.get("created")),
                    }
                )
                for item in listing.get("vlist") or []
            ],
        }

    def user_seasons(args: dict) -> dict:
        data = client.request(
            "GET",
            f"{API}/x/polymer/web-space/seasons_series_list",
            params={
                "mid": int(args["mid"]),
                "page_num": max(1, int(args.get("page", 1))),
                "page_size": max(1, min(50, int(args.get("page_size", 20)))),
            },
        )
        lists = data.get("items_lists") or {}
        groups = []
        for kind, key in (("season", "seasons_list"), ("series", "series_list")):
            for item in lists.get(key) or []:
                meta = item.get("meta") or {}
                groups.append(
                    compact(
                        {
                            "kind": kind,
                            "id": meta.get("season_id") or meta.get("series_id"),
                            "name": clean_html(meta.get("name") or meta.get("title")),
                            "cover": meta.get("cover"),
                            "total": meta.get("total"),
                            "archives": [
                                fmt_search_video(archive)
                                for archive in item.get("archives") or []
                            ],
                        }
                    )
                )
        return {"items": groups}

    def season_archives(args: dict) -> dict:
        season_id = int(args.get("season_id") or 0)
        series_id = int(args.get("series_id") or 0)
        if not season_id and not series_id:
            raise BiliError(-2, "需要 season_id 或 series_id")
        if season_id:
            url = f"{API}/x/polymer/web-space/seasons_archives_list"
            key, value = "season_id", season_id
        else:
            url = f"{API}/x/polymer/web-space/series_archives_list"
            key, value = "series_id", series_id
        data = client.request(
            "GET",
            url,
            params={
                "mid": int(args["mid"]),
                key: value,
                "sort_reverse": "false",
                "page_num": max(1, int(args.get("page", 1))),
                "page_size": max(1, min(50, int(args.get("page_size", 30)))),
            },
        )
        return {
            "total": (data.get("page") or {}).get("total"),
            "items": [
                compact(
                    {
                        "bvid": item.get("bvid"),
                        "title": clean_html(item.get("title")),
                        "cover": item.get("pic"),
                        "duration_text": duration_text(item.get("duration")),
                        "views": (item.get("stat") or {}).get("view"),
                    }
                )
                for item in data.get("archives") or []
            ],
        }

    def followings(args: dict) -> dict:
        target = int(args.get("mid") or 0) or int(client.nav().get("mid") or 0)
        data = client.request(
            "GET",
            f"{API}/x/relation/followings",
            params={
                "vmid": target,
                "pn": max(1, int(args.get("page", 1))),
                "ps": max(1, min(50, int(args.get("page_size", 20)))),
                "order_type": "attention",
            },
            need_login=True,
        )
        return {
            "total": data.get("total"),
            "items": [
                compact(
                    {
                        "mid": user.get("mid"),
                        "name": clean_html(user.get("uname")),
                        "sign": clean_html(user.get("sign")),
                        "avatar": user.get("face"),
                    }
                )
                for user in data.get("list") or []
            ],
        }

    def followers(args: dict) -> dict:
        target = int(args.get("mid") or 0) or int(client.nav().get("mid") or 0)
        data = client.request(
            "GET",
            f"{API}/x/relation/followers",
            params={
                "vmid": target,
                "pn": max(1, int(args.get("page", 1))),
                "ps": max(1, min(50, int(args.get("page_size", 20)))),
                "order": "desc",
            },
            need_login=True,
        )
        return {
            "total": data.get("total"),
            "items": [
                compact(
                    {
                        "mid": user.get("mid"),
                        "name": clean_html(user.get("uname")),
                        "avatar": user.get("face"),
                    }
                )
                for user in data.get("list") or []
            ],
        }

    def relation_status(args: dict) -> dict:
        data = client.request(
            "GET",
            f"{API}/x/relation",
            params={"fid": int(args["mid"])},
            need_login=True,
        )
        attribute = data.get("attribute")
        return {
            "mid": int(args["mid"]),
            "attribute": attribute,
            "following": attribute in (2, 6, 130),
            "mutual": attribute == 6,
            "blocked": attribute in (128, 130),
        }

    def history(args: dict) -> dict:
        page = max(1, min(10, int(args.get("page", 1))))
        cursor = {"max": 0, "view_at": 0, "business": ""}
        data = {}
        for _ in range(page):
            data = client.request(
                "GET",
                f"{API}/x/web-interface/history/cursor",
                params={
                    **cursor,
                    "ps": max(1, min(30, int(args.get("page_size", 20)))),
                },
                need_login=True,
            )
            info = data.get("cursor") or {}
            cursor = {
                "max": info.get("max", 0),
                "view_at": info.get("view_at", 0),
                "business": "",
            }
        return {
            "items": [
                compact(
                    {
                        "title": clean_html(item.get("title")),
                        "author": clean_html(item.get("author_name")),
                        "bvid": (item.get("history") or {}).get("bvid"),
                        "cover": item.get("cover"),
                        "progress_seconds": item.get("progress"),
                        "watched_at": ts_text(item.get("view_at")),
                    }
                )
                for item in data.get("list") or []
                if item.get("business") in (None, "archive", "live", "article")
            ]
        }

    def watch_later(args: dict) -> dict:
        data = client.request(
            "GET", f"{API}/x/v2/history/toview", need_login=True
        )
        return {
            "count": data.get("count"),
            "items": [
                compact(
                    {
                        "bvid": item.get("bvid"),
                        "title": clean_html(item.get("title")),
                        "cover": item.get("cover"),
                        "duration_text": duration_text(item.get("duration")),
                        "progress_seconds": item.get("progress"),
                    }
                )
                for item in data.get("list") or []
            ],
        }

    def watch_later_add(args: dict) -> dict:
        _need_write(state)
        view = client.video_view(args["video"])
        client.request(
            "POST",
            f"{API}/x/v2/history/toview/add",
            data={"aid": view["aid"], "csrf": client.csrf},
            need_login=True,
        )
        return {"bvid": view["bvid"], "message": "已加入稍后再看"}

    def watch_later_remove(args: dict) -> dict:
        _need_write(state)
        view = client.video_view(args["video"])
        client.request(
            "POST",
            f"{API}/x/v2/history/toview/del",
            data={"aid": view["aid"], "csrf": client.csrf},
            need_login=True,
        )
        return {"bvid": view["bvid"], "message": "已移除稍后再看"}

    def favorite_folders(args: dict) -> dict:
        target = int(args.get("mid") or 0) or int(client.nav().get("mid") or 0)
        data = client.request(
            "GET",
            f"{API}/x/v3/fav/folder/created/list-all",
            params={"up_mid": target},
            need_login=True,
        )
        return {
            "items": [
                compact(
                    {
                        "id": folder.get("id"),
                        "name": folder.get("name"),
                        "media_count": folder.get("media_count"),
                    }
                )
                for folder in data.get("list") or []
            ]
        }

    def favorite_list(args: dict) -> dict:
        data = client.request(
            "GET",
            f"{API}/x/v3/fav/resource/list",
            params={
                "media_id": int(args["media_id"]),
                "pn": max(1, int(args.get("page", 1))),
                "ps": max(1, min(40, int(args.get("page_size", 20)))),
                "platform": "web",
            },
            need_login=True,
        )
        return {
            "folder": clean_html((data.get("info") or {}).get("title")),
            "has_more": data.get("has_more"),
            "items": [
                compact(
                    {
                        "bvid": item.get("bvid"),
                        "title": clean_html(item.get("title")),
                        "cover": item.get("cover"),
                        "duration_text": duration_text(item.get("duration")),
                        "author": clean_html((item.get("upper") or {}).get("name")),
                    }
                )
                for item in data.get("medias") or []
            ],
        }

    def unread_messages(args: dict) -> dict:
        return {"unread": client.request("GET", f"{API}/x/msgfeed/unread", need_login=True)}

    def pm_suggest(args: dict) -> dict:
        return state.engine.suggest(int(args["talker_id"]), int(args.get("size", 10)))

    def pm_config(args: dict) -> dict:
        patch = {"auto_reply": {}}
        policy = patch["auto_reply"]
        for key in (
            "enabled",
            "whitelist_mids",
            "keywords",
            "cooldown_seconds",
            "max_per_hour",
            "signature",
            "poll_interval",
            "memory_enabled",
            "memory_turns",
        ):
            if key in args and args[key] is not None:
                policy[key] = args[key]
        settings = update_settings(config, patch)
        enabled = bool((settings.get("auto_reply") or {}).get("enabled"))
        if enabled and not state.engine.running:
            state.engine.start()
        if not enabled and state.engine.running:
            state.engine.stop()
        return {"ok": True, "auto_reply": settings.get("auto_reply")}

    def pm_start(args: dict) -> dict:
        _need_write(state)
        return state.engine.start()

    def pm_stop(args: dict) -> dict:
        return state.engine.stop()

    def like(args: dict) -> dict:
        _need_write(state)
        view = client.video_view(args["video"])
        client.request(
            "POST",
            f"{API}/x/web-interface/archive/like",
            data={
                "bvid": view["bvid"],
                "like": 1 if args.get("like", True) else 2,
                "csrf": client.csrf,
            },
            need_login=True,
        )
        return {"bvid": view["bvid"], "success": True}

    def coin(args: dict) -> dict:
        _need_write(state)
        view = client.video_view(args["video"])
        client.request(
            "POST",
            f"{API}/x/web-interface/coin/add",
            data={
                "bvid": view["bvid"],
                "multiply": max(1, min(2, int(args.get("count", 1)))),
                "select_like": 1 if args.get("also_like") else 0,
                "csrf": client.csrf,
            },
            need_login=True,
        )
        return {"bvid": view["bvid"], "success": True}

    def triple(args: dict) -> dict:
        _need_write(state)
        view = client.video_view(args["video"])
        data = client.request(
            "POST",
            f"{API}/x/web-interface/archive/like/triple",
            data={"bvid": view["bvid"], "csrf": client.csrf},
            need_login=True,
        )
        return {"bvid": view["bvid"], "result": data, "success": True}

    def favorite(args: dict) -> dict:
        _need_write(state)
        view = client.video_view(args["video"])
        ids = [int(item) for item in (args.get("folder_ids") or [])]
        add = bool(args.get("add", True))
        if add and not ids:
            folders = client.request(
                "GET",
                f"{API}/x/v3/fav/folder/created/list-all",
                params={"up_mid": client.nav().get("mid")},
                need_login=True,
            )
            candidates = folders.get("list") or []
            if not candidates:
                raise BiliError(-2, "没有可用的收藏夹")
            default = next(
                (item for item in candidates if "默认" in (item.get("name") or "")),
                candidates[0],
            )
            ids = [int(default["id"])]
        if not add and not ids:
            raise BiliError(-2, "取消收藏需要 folder_ids")
        payload = {"rid": view["aid"], "type": 2, "csrf": client.csrf}
        if add:
            payload["add_media_ids"] = ",".join(str(item) for item in ids)
        else:
            payload["del_media_ids"] = ",".join(str(item) for item in ids)
        client.request(
            "POST", f"{API}/x/v3/fav/resource/deal", data=payload, need_login=True
        )
        return {"bvid": view["bvid"], "folder_ids": ids, "success": True}

    def favorite_folder_create(args: dict) -> dict:
        _need_write(state)
        data = client.request(
            "POST",
            f"{API}/x/v3/fav/folder/add",
            data={
                "title": str(args["name"])[:20],
                "privacy": 1 if args.get("private") else 0,
                "csrf": client.csrf,
            },
            need_login=True,
        )
        return {"id": (data or {}).get("id"), "success": True}

    def favorite_folder_delete(args: dict) -> dict:
        _need_write(state)
        client.request(
            "POST",
            f"{API}/x/v3/fav/folder/del",
            data={"media_ids": str(int(args["media_id"])), "csrf": client.csrf},
            need_login=True,
        )
        return {"media_id": int(args["media_id"]), "success": True}

    def follow(args: dict) -> dict:
        _need_write(state)
        client.request(
            "POST",
            f"{API}/x/relation/modify",
            data={
                "fid": int(args["mid"]),
                "act": 1 if args.get("follow", True) else 2,
                "re_src": 11,
                "csrf": client.csrf,
            },
            need_login=True,
        )
        return {"mid": int(args["mid"]), "success": True}

    def post_comment(args: dict) -> dict:
        _need_write(state)
        view = client.video_view(args["video"])
        data = client.request(
            "POST",
            f"{API}/x/v2/reply/add",
            data={
                "oid": view["aid"],
                "type": 1,
                "message": str(args["message"]),
                "plat": 1,
                "csrf": client.csrf,
            },
            need_login=True,
        )
        return {"bvid": view["bvid"], "rpid": (data or {}).get("rpid"), "success": True}

    def send_danmaku(args: dict) -> dict:
        _need_write(state)
        ctx = client.video_cid(args["video"], args.get("page", 1))
        data = client.request(
            "POST",
            f"{API}/x/v2/dm/post",
            data={
                "type": 1,
                "oid": ctx["cid"],
                "msg": str(args["text"])[:100],
                "progress": int(max(0, float(args.get("progress_seconds", 1))) * 1000),
                "color": int(args.get("color", 16777215)),
                "fontsize": 25,
                "pool": 0,
                "mode": int(args.get("mode", 1)),
                "plat": 1,
                "csrf": client.csrf,
            },
            need_login=True,
        )
        return {"bvid": ctx["bvid"], "dmid": (data or {}).get("dmid"), "success": True}

    def report_progress(args: dict) -> dict:
        _need_write(state)
        ctx = client.video_cid(args["video"], args.get("page", 1))
        client.request(
            "POST",
            f"{API}/x/v2/history/report",
            data={
                "aid": ctx["aid"],
                "cid": ctx["cid"],
                "progress": int(max(0, float(args.get("progress_seconds", 0)))),
                "platform": "web",
                "csrf": client.csrf,
            },
            need_login=True,
        )
        return {"bvid": ctx["bvid"], "success": True}

    def publish_dynamic(args: dict) -> dict:
        _need_write(state)
        content = str(args["text"]).strip()[:2000]
        if not content:
            raise BiliError(-2, "动态内容不能为空")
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
        return {"dynamic_id": (data or {}).get("dynamic_id"), "success": True}

    def live_danmaku(args: dict) -> dict:
        return fetch_live_danmaku(
            client,
            int(args["room_id"]),
            float(args.get("duration", 5)),
            int(args.get("limit", 50)),
        )

    def dynamic_detail(args: dict) -> dict:
        payload = client.request(
            "GET",
            f"{API}/x/polymer/web-dynamic/v1/detail",
            params={"id": str(args["dynamic_id"])},
            raw=True,
        )
        if payload.get("code") != 0:
            raise BiliError(payload.get("code", -1), payload.get("message") or "获取动态失败")
        return _fmt_dynamic((payload.get("data") or {}).get("item") or {})

    def dynamic_like(args: dict) -> dict:
        _need_write(state)
        client.request(
            "POST",
            f"{API}/x/dynamic/feed/dyn/thumb",
            data={
                "dyn_id_str": str(args["dynamic_id"]),
                "up": 1 if args.get("like", True) else 2,
                "csrf": client.csrf,
            },
            need_login=True,
        )
        return {"dynamic_id": str(args["dynamic_id"]), "success": True}

    def dynamic_repost(args: dict) -> dict:
        _need_write(state)
        client.request(
            "POST",
            f"{VC_API}/dynamic_repost/v1/dynamic_repost/repost",
            data={
                "dynamic_id": str(args["dynamic_id"]),
                "content": str(args.get("text") or ""),
                "csrf": client.csrf,
            },
            need_login=True,
        )
        return {"dynamic_id": str(args["dynamic_id"]), "success": True}

    tools = [
        ("bili_logout", "退出 B 站登录", _schema({}), logout),
        ("bili_search_suggest", "搜索联想词", _schema({"keyword": {"type": "string"}}, ["keyword"]), search_suggest),
        ("bili_hot_search", "B 站热搜", _schema({}), hot_search),
        ("bili_popular", "热门视频", _schema({"page": {"type": "integer", "default": 1}, "page_size": {"type": "integer", "default": 20}}), popular),
        ("bili_ranking", "排行榜", _schema({"rid": {"type": "integer", "default": 0}, "kind": {"type": "string", "default": "all"}}), ranking),
        ("bili_dynamic_feed", "关注动态", _schema({"kind": {"type": "string", "default": "all"}, "page": {"type": "integer", "default": 1}}), dynamic_feed),
        ("bili_video_related", "相关推荐", _schema({"video": {"type": "string"}, "limit": {"type": "integer", "default": 10}}, ["video"]), video_related),
        ("bili_subtitles", "视频字幕", _schema({"video": {"type": "string"}, "page": {"type": "integer", "default": 1}, "with_text": {"type": "boolean", "default": True}}, ["video"]), subtitles),
        ("bili_ai_summary", "AI 视频总结", _schema({"video": {"type": "string"}, "page": {"type": "integer", "default": 1}}, ["video"]), ai_summary),
        ("bili_danmaku", "视频弹幕", _schema({"video": {"type": "string"}, "page": {"type": "integer", "default": 1}, "limit": {"type": "integer", "default": 200}}, ["video"]), video_danmaku),
        ("bili_video_online", "视频在看人数", _schema({"video": {"type": "string"}, "page": {"type": "integer", "default": 1}}, ["video"]), video_online),
        ("bili_bangumi_follow_list", "追番列表", _schema({"kind": {"type": "string", "default": "bangumi"}, "page": {"type": "integer", "default": 1}}, []), bangumi_follow_list),
        ("bili_user_info", "用户资料", _schema({"mid": {"type": "integer"}}, ["mid"]), user_info),
        ("bili_user_videos", "用户投稿", _schema({"mid": {"type": "integer"}, "page": {"type": "integer", "default": 1}, "page_size": {"type": "integer", "default": 20}, "keyword": {"type": "string"}, "order": {"type": "string", "default": "pubdate"}}, ["mid"]), user_videos),
        ("bili_user_seasons", "用户合集/系列", _schema({"mid": {"type": "integer"}, "page": {"type": "integer", "default": 1}}, ["mid"]), user_seasons),
        ("bili_season_archives", "合集视频", _schema({"mid": {"type": "integer"}, "season_id": {"type": "integer"}, "series_id": {"type": "integer"}, "page": {"type": "integer", "default": 1}}, ["mid"]), season_archives),
        ("bili_followings", "关注列表", _schema({"mid": {"type": "integer", "default": 0}, "page": {"type": "integer", "default": 1}}, []), followings),
        ("bili_followers", "粉丝列表", _schema({"mid": {"type": "integer", "default": 0}, "page": {"type": "integer", "default": 1}}, []), followers),
        ("bili_relation_status", "关注关系", _schema({"mid": {"type": "integer"}}, ["mid"]), relation_status),
        ("bili_history", "观看历史", _schema({"page": {"type": "integer", "default": 1}}, []), history),
        ("bili_watch_later", "稍后再看", _schema({}), watch_later),
        ("bili_watch_later_add", "加入稍后再看", _schema({"video": {"type": "string"}}, ["video"]), watch_later_add),
        ("bili_watch_later_remove", "移除稍后再看", _schema({"video": {"type": "string"}}, ["video"]), watch_later_remove),
        ("bili_favorite_folders", "收藏夹列表", _schema({"mid": {"type": "integer", "default": 0}}, []), favorite_folders),
        ("bili_favorite_list", "收藏夹内容", _schema({"media_id": {"type": "integer"}, "page": {"type": "integer", "default": 1}}, ["media_id"]), favorite_list),
        ("bili_unread_messages", "未读消息", _schema({}), unread_messages),
        ("bili_pm_suggest_reply", "AI 私信建议", _schema({"talker_id": {"type": "integer"}, "size": {"type": "integer", "default": 10}}, ["talker_id"]), pm_suggest),
        ("bili_pm_auto_reply_config", "修改自动回复策略", _schema({"enabled": {"type": "boolean"}, "whitelist_mids": {"type": "array", "items": {"type": "integer"}}, "keywords": {"type": "array", "items": {"type": "string"}}, "cooldown_seconds": {"type": "integer"}, "max_per_hour": {"type": "integer"}, "signature": {"type": "string"}, "memory_enabled": {"type": "boolean"}, "memory_turns": {"type": "integer"}}, []), pm_config),
        ("bili_pm_auto_reply_start", "启动自动回复", _schema({}), pm_start),
        ("bili_pm_auto_reply_stop", "停止自动回复", _schema({}), pm_stop),
        ("bili_like", "点赞视频", _schema({"video": {"type": "string"}, "like": {"type": "boolean", "default": True}}, ["video"]), like),
        ("bili_coin", "投币", _schema({"video": {"type": "string"}, "count": {"type": "integer", "default": 1}, "also_like": {"type": "boolean", "default": False}}, ["video"]), coin),
        ("bili_triple", "一键三连", _schema({"video": {"type": "string"}}, ["video"]), triple),
        ("bili_favorite", "收藏视频", _schema({"video": {"type": "string"}, "add": {"type": "boolean", "default": True}, "folder_ids": {"type": "array", "items": {"type": "integer"}}}, ["video"]), favorite),
        ("bili_favorite_folder_create", "新建收藏夹", _schema({"name": {"type": "string"}, "private": {"type": "boolean", "default": False}}, ["name"]), favorite_folder_create),
        ("bili_favorite_folder_delete", "删除收藏夹", _schema({"media_id": {"type": "integer"}}, ["media_id"]), favorite_folder_delete),
        ("bili_follow", "关注/取关", _schema({"mid": {"type": "integer"}, "follow": {"type": "boolean", "default": True}}, ["mid"]), follow),
        ("bili_post_comment", "发表评论", _schema({"video": {"type": "string"}, "message": {"type": "string"}}, ["video", "message"]), post_comment),
        ("bili_send_danmaku", "发送弹幕", _schema({"video": {"type": "string"}, "text": {"type": "string"}, "page": {"type": "integer", "default": 1}, "progress_seconds": {"type": "number", "default": 1}, "color": {"type": "integer", "default": 16777215}, "mode": {"type": "integer", "default": 1}}, ["video", "text"]), send_danmaku),
        ("bili_report_progress", "上报观看进度", _schema({"video": {"type": "string"}, "progress_seconds": {"type": "number"}, "page": {"type": "integer", "default": 1}}, ["video", "progress_seconds"]), report_progress),
        ("bili_publish_dynamic", "发布文字动态", _schema({"text": {"type": "string"}}, ["text"]), publish_dynamic),
        ("bili_live_danmaku", "实时直播弹幕", _schema({"room_id": {"type": "integer"}, "duration": {"type": "integer", "default": 5}, "limit": {"type": "integer", "default": 50}}, ["room_id"]), live_danmaku),
        ("bili_dynamic_detail", "动态详情", _schema({"dynamic_id": {"type": "string"}}, ["dynamic_id"]), dynamic_detail),
        ("bili_dynamic_like", "点赞动态", _schema({"dynamic_id": {"type": "string"}, "like": {"type": "boolean", "default": True}}, ["dynamic_id"]), dynamic_like),
        ("bili_dynamic_repost", "转发动态", _schema({"dynamic_id": {"type": "string"}, "text": {"type": "string"}}, ["dynamic_id"]), dynamic_repost),
    ]
    return [
        {
            "name": name,
            "description": desc,
            "inputSchema": props,
            "fn": fn,
        }
        for name, desc, props, fn in tools
    ]
