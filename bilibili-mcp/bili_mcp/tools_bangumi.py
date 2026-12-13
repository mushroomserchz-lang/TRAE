"""番剧 / 影视工具：详情、分集、播放地址、追番列表。"""

from __future__ import annotations

from typing import Literal

from .client import API, BiliClient, BiliError
from .fmt import clean_html, compact, duration_text, ts_text

PGC_SEASON = "https://api.bilibili.com/pgc/view/web/season"
PGC_PLAYURL = "https://api.bilibili.com/pgc/player/web/playurl"

QUALITY_NAMES = {
    16: "360P",
    32: "480P",
    64: "720P",
    74: "720P60",
    80: "1080P",
    112: "1080P+",
    116: "1080P60",
    120: "4K",
    125: "HDR",
    126: "杜比视界",
    127: "8K",
}


def _pgc(client: BiliClient, url: str, params: dict) -> dict:
    payload = client.request("GET", url, params=params, raw=True)
    if payload.get("code") != 0:
        raise BiliError(
            payload.get("code", -1), payload.get("message") or "番剧接口返回错误"
        )
    return payload.get("result") or payload.get("data") or {}


def _pick_dash(dash: dict, qn: int) -> dict:
    videos = list(dash.get("video") or [])
    audio = None
    audios = list(dash.get("audio") or [])
    dolby = (dash.get("dolby") or {}).get("audio")
    if isinstance(dolby, list):
        audios.extend(dolby)
    elif dolby:
        audios.append(dolby)
    if audios:
        best_audio = max(audios, key=lambda item: item.get("bandwidth") or 0)
        audio = compact(
            {
                "url": best_audio.get("baseUrl") or best_audio.get("base_url"),
                "codecs": best_audio.get("codecs"),
                "bandwidth": best_audio.get("bandwidth"),
            }
        )
    video = None
    if videos:
        preferred = [item for item in videos if item.get("id") == int(qn)]
        best = max(
            preferred or videos, key=lambda item: item.get("bandwidth") or 0
        )
        video = compact(
            {
                "quality": best.get("id"),
                "quality_name": QUALITY_NAMES.get(best.get("id")),
                "url": best.get("baseUrl") or best.get("base_url"),
                "backup_url": (best.get("backupUrl") or [None])[0],
                "codecs": best.get("codecs"),
                "width": best.get("width"),
                "height": best.get("height"),
                "frame_rate": best.get("frameRate") or best.get("frame_rate"),
                "bandwidth": best.get("bandwidth"),
            }
        )
    qualities = [
        compact(
            {
                "quality": item.get("id"),
                "name": QUALITY_NAMES.get(item.get("id")),
                "codecs": item.get("codecs"),
            }
        )
        for item in sorted(videos, key=lambda item: item.get("id") or 0, reverse=True)
    ]
    return {"video": video, "audio": audio, "qualities": qualities}


def register(mcp, client: BiliClient) -> None:
    @mcp.tool()
    def bili_bangumi_info(season_id: int = 0, ep_id: int = 0) -> dict:
        """查看番剧/影视详情与分集列表。season_id 和 ep_id 至少提供一个。"""
        if not season_id and not ep_id:
            raise BiliError(-2, "请提供 season_id 或 ep_id")
        params = {"season_id": int(season_id)} if season_id else {"ep_id": int(ep_id)}
        data = _pgc(client, PGC_SEASON, params)
        episodes = []
        for ep in data.get("episodes") or []:
            episodes.append(
                compact(
                    {
                        "ep_id": ep.get("id") or ep.get("ep_id"),
                        "title": clean_html(ep.get("title")),
                        "long_title": clean_html(ep.get("long_title")),
                        "bvid": ep.get("bvid"),
                        "aid": ep.get("aid"),
                        "cid": ep.get("cid"),
                        "cover": ep.get("cover"),
                        "duration": ep.get("duration"),
                        "duration_text": duration_text(
                            (ep.get("duration") or 0) // 1000
                        ),
                        "published_at": ts_text(ep.get("pub_time")),
                        "badge": ep.get("badge"),
                        "url": ep.get("link")
                        or (
                            f"https://www.bilibili.com/bangumi/play/ep{ep.get('id')}"
                            if ep.get("id")
                            else None
                        ),
                    }
                )
            )
        rating = data.get("rating") or {}
        stat = data.get("stat") or {}
        publish = data.get("publish") or {}
        new_ep = data.get("new_ep") or {}
        return compact(
            {
                "season_id": data.get("season_id"),
                "media_id": data.get("media_id"),
                "title": clean_html(data.get("title")),
                "subtitle": clean_html(data.get("subtitle")),
                "cover": data.get("cover"),
                "evaluate": clean_html(data.get("evaluate"))[:500],
                "areas": [item.get("name") for item in data.get("areas") or []],
                "rating": compact(
                    {
                        "score": rating.get("score"),
                        "count": rating.get("count"),
                    }
                ),
                "stat": compact(
                    {
                        "views": stat.get("views"),
                        "favorites": stat.get("favorites"),
                        "likes": stat.get("likes"),
                        "danmaku": stat.get("danmaku"),
                        "coins": stat.get("coins"),
                        "share": stat.get("share"),
                        "replies": stat.get("reply"),
                    }
                ),
                "status": "已完结" if data.get("status") == 2 else "连载中",
                "total_episodes": data.get("total") or len(episodes),
                "new_episode": clean_html(new_ep.get("desc") or new_ep.get("index_show")),
                "published_at": publish.get("pub_time_show"),
                "is_finished": publish.get("is_finish"),
                "url": f"https://www.bilibili.com/bangumi/play/ss{data.get('season_id')}"
                if data.get("season_id")
                else None,
                "episodes": episodes,
            }
        )

    @mcp.tool()
    def bili_bangumi_play_urls(ep_id: int, qn: int = 80) -> dict:
        """解析番剧/影视单集的播放地址（DASH）。部分内容需要登录或大会员。

        qn: 16=360P, 32=480P, 64=720P, 80=1080P, 112=1080P+, 120=4K。
        """
        data = _pgc(
            client,
            PGC_PLAYURL,
            {"ep_id": int(ep_id), "qn": int(qn), "fnval": 4048, "fourk": 1},
        )
        dash = data.get("dash") or {}
        picked = _pick_dash(dash, qn)
        result = {
            "ep_id": int(ep_id),
            "quality": data.get("quality"),
            "accept_quality": data.get("accept_quality"),
            "accept_description": data.get("accept_description"),
            "is_preview": data.get("is_preview"),
            "has_paid": data.get("has_paid"),
            "can_watch_reason": data.get("can_watch_reason"),
            "headers": {
                "Referer": "https://www.bilibili.com/",
                "User-Agent": client.cfg.user_agent,
            },
            "video": picked["video"],
            "audio": picked["audio"],
            "available_video_qualities": picked["qualities"],
            "note": "番剧播放地址有时效；未登录/未开通大会员时可能只能试看。",
        }
        durls = data.get("durls") or data.get("durl") or []
        if durls:
            result["durl"] = compact(
                {
                    "url": (durls[0] or {}).get("url"),
                    "duration_text": duration_text(
                        ((durls[0] or {}).get("length") or 0) // 1000
                    ),
                }
            )
        result["available"] = bool(result.get("video") or result.get("durl"))
        if not result["available"]:
            result["reason"] = "没有可播放的地址，可能需要登录、大会员或该内容受地区限制"
        return result

    @mcp.tool()
    def bili_bangumi_follow_list(
        kind: Literal["bangumi", "cinema", "documentary", "guochuang", "tv"] = "bangumi",
        page: int = 1,
        page_size: int = 20,
    ) -> dict:
        """查看自己的追番/追剧列表（需要登录）。

        kind: bangumi=番剧, cinema=电影, documentary=纪录片, guochuang=国创, tv=电视剧。
        """
        type_map = {
            "bangumi": 1,
            "cinema": 2,
            "documentary": 3,
            "guochuang": 4,
            "tv": 5,
        }
        data = client.request(
            "GET",
            f"{API}/x/space/bangumi/follow/list",
            params={
                "type": type_map[kind],
                "follow_status": 0,
                "vmid": client.nav().get("mid"),
                "pn": max(1, int(page)),
                "ps": max(1, min(50, int(page_size))),
            },
            need_login=True,
        )
        items = []
        for item in data.get("list") or []:
            new_ep = item.get("new_ep") or {}
            items.append(
                compact(
                    {
                        "season_id": item.get("season_id"),
                        "title": clean_html(item.get("title")),
                        "cover": item.get("cover"),
                        "total_episodes": item.get("total_count"),
                        "is_finished": item.get("is_finish"),
                        "new_episode": clean_html(
                            new_ep.get("index_show") or new_ep.get("desc")
                        ),
                        "url": f"https://www.bilibili.com/bangumi/play/ss{item.get('season_id')}"
                        if item.get("season_id")
                        else None,
                    }
                )
            )
        return {"kind": kind, "total": data.get("total"), "items": items}
