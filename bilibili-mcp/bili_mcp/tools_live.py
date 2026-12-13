"""直播相关工具：直播间信息、状态与真实拉流地址。"""

from __future__ import annotations

from .client import LIVE_API, BiliClient, BiliError
from .fmt import clean_html, compact, ts_text
from .live_danmaku import fetch_live_danmaku


def _codec_urls(codec: dict) -> list[str]:
    base = codec.get("base_url") or ""
    urls = []
    for info in codec.get("url_info") or []:
        host = info.get("host") or ""
        extra = info.get("extra") or ""
        if host and base:
            urls.append(f"{host}{base}{extra}")
    if not urls and base:
        urls.append(base)
    return urls


def register(mcp, client: BiliClient) -> None:
    @mcp.tool()
    def bili_live_room(room_id: int) -> dict:
        """查看直播间信息：标题、主播、分区、人气、开播状态。room_id 支持短号。"""
        info = client.request(
            "GET",
            f"{LIVE_API}/room/v1/Room/get_info",
            params={"room_id": int(room_id)},
        )
        anchor = {}
        try:
            anchor_data = client.request(
                "GET",
                f"{LIVE_API}/live_user/v1/UserInfo/get_anchor_in_room",
                params={"roomid": int(room_id)},
            )
            anchor = anchor_data.get("info") or {}
        except BiliError:
            pass
        status_map = {0: "未开播", 1: "直播中", 2: "轮播中"}
        return compact(
            {
                "room_id": info.get("room_id"),
                "short_id": info.get("short_id"),
                "title": clean_html(info.get("title")),
                "cover": info.get("user_cover") or info.get("keyframe"),
                "description": clean_html(info.get("description")),
                "status": status_map.get(info.get("live_status"), "未知"),
                "live_status": info.get("live_status"),
                "live_started_at": ts_text(info.get("live_time")),
                "online": info.get("online"),
                "attention": info.get("attention"),
                "area": info.get("area_name"),
                "parent_area": info.get("parent_area_name"),
                "anchor": compact(
                    {
                        "uid": anchor.get("uid") or info.get("uid"),
                        "name": clean_html(anchor.get("uname")),
                        "avatar": anchor.get("face"),
                        "level": (anchor.get("level") or {}).get("level")
                        if isinstance(anchor.get("level"), dict)
                        else anchor.get("level"),
                        "official": clean_html(
                            (anchor.get("official_verify") or {}).get("desc")
                        ),
                    }
                ),
                "url": f"https://live.bilibili.com/{info.get('room_id')}",
            }
        )

    @mcp.tool()
    def bili_live_stream(
        room_id: int,
        qn: int = 10000,
        protocol: str = "http_stream",
    ) -> dict:
        """获取直播间真实拉流地址（FLV/HLS），可交给播放器直接播放。

        qn: 10000=原画, 400=蓝光, 250=超清, 150=高清；protocol: http_stream 或 http_hls。
        未登录时通常只能拿到较低清晰度；地址有时效，播放需携带 Referer。
        """
        info = client.request(
            "GET",
            f"{LIVE_API}/room/v1/Room/get_info",
            params={"room_id": int(room_id)},
        )
        if info.get("live_status") != 1:
            return {
                "room_id": info.get("room_id"),
                "title": clean_html(info.get("title")),
                "live": False,
                "status": info.get("live_status"),
                "reason": "当前未开播，无法获取拉流地址",
            }
        data = client.request(
            "GET",
            f"{LIVE_API}/xlive/web-room/v2/index/getRoomPlayInfo",
            params={
                "room_id": int(room_id),
                "protocol": "0,1",
                "format": "0,1,2",
                "codec": "0,1",
                "qn": int(qn),
                "platform": "web",
                "ptype": 8,
                "dolby": 5,
                "panorama": 1,
            },
        )
        play = (data.get("playurl_info") or {}).get("playurl") or {}
        streams = play.get("stream") or []
        wanted = next(
            (item for item in streams if item.get("protocol_name") == protocol),
            streams[0] if streams else None,
        )
        variants = []
        if wanted:
            for fmt in wanted.get("format") or []:
                for codec in fmt.get("codec") or []:
                    urls = _codec_urls(codec)
                    if not urls:
                        continue
                    variants.append(
                        compact(
                            {
                                "protocol": wanted.get("protocol_name"),
                                "format": fmt.get("format_name"),
                                "codec": codec.get("codec_name"),
                                "quality": codec.get("current_qn"),
                                "accept_quality": codec.get("accept_qn"),
                                "url": urls[0],
                                "backup_urls": urls[1:4],
                            }
                        )
                    )
        variants.sort(key=lambda item: item.get("quality") or 0, reverse=True)
        return {
            "room_id": data.get("room_id"),
            "title": clean_html(info.get("title")),
            "live": True,
            "online": info.get("online"),
            "headers": {
                "Referer": "https://live.bilibili.com/",
                "User-Agent": client.cfg.user_agent,
            },
            "qualities": [
                compact({"quality": item.get("qn"), "name": item.get("desc")})
                for item in play.get("g_qn_desc") or []
            ],
            "variants": variants,
            "note": "拉流地址有时效；若播放失败可换用 variants 中的其他协议或备用地址。",
        }

    @mcp.tool()
    def bili_live_danmaku(room_id: int, duration: int = 5, limit: int = 50) -> dict:
        """实时采集直播间弹幕。会连接 B 站弹幕服务器并等待 duration 秒（3~10 秒）。"""
        return fetch_live_danmaku(client, room_id, duration, limit)
