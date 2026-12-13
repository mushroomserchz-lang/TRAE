"""视频相关工具：详情、播放地址、字幕、AI 总结、评论、弹幕、打开播放页。"""

from __future__ import annotations

import webbrowser
import xml.etree.ElementTree as ET
from typing import Literal

from .client import API, BiliClient, BiliError
from .config import Config
from .fmt import clean_html, compact, duration_text, fmt_search_video, ts_text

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


def _subtitle_text(body: list, limit: int) -> tuple[str, bool]:
    lines = []
    total = 0
    for item in body or []:
        try:
            start = float(item.get("from") or 0)
        except (TypeError, ValueError):
            start = 0.0
        minutes, seconds = divmod(int(start), 60)
        line = f"[{minutes:02d}:{seconds:02d}] {item.get('content') or ''}"
        lines.append(line)
        total += len(line) + 1
        if total > limit:
            return "\n".join(lines), True
    return "\n".join(lines), False


def register(mcp, client: BiliClient, config: Config) -> None:
    @mcp.tool()
    def bili_video_info(video: str) -> dict:
        """获取视频详情：标题、UP 主、简介、分 P、播放/点赞等统计。

        video 支持 BV 号、av 号、完整链接或 b23.tv 短链。
        """
        view = client.video_view(video, use_cache=False)
        owner = view.get("owner") or {}
        stat = view.get("stat") or {}
        pages = [
            compact(
                {
                    "cid": page.get("cid"),
                    "page": page.get("page"),
                    "part": page.get("part"),
                    "duration_text": duration_text(page.get("duration")),
                }
            )
            for page in view.get("pages") or []
        ]
        desc = clean_html(view.get("desc"))
        if len(desc) > 1000:
            desc = desc[:1000] + "…"
        return compact(
            {
                "bvid": view.get("bvid"),
                "aid": view.get("aid"),
                "title": clean_html(view.get("title")),
                "description": desc,
                "author": owner.get("name"),
                "mid": owner.get("mid"),
                "avatar": owner.get("face"),
                "url": f"https://www.bilibili.com/video/{view.get('bvid')}",
                "cover": view.get("pic"),
                "category": view.get("tname"),
                "duration": view.get("duration"),
                "duration_text": duration_text(view.get("duration")),
                "published_at": ts_text(view.get("pubdate")),
                "views": stat.get("view"),
                "danmaku": stat.get("danmaku"),
                "likes": stat.get("like"),
                "coins": stat.get("coin"),
                "favorites": stat.get("favorite"),
                "replies": stat.get("reply"),
                "shares": stat.get("share"),
                "pages": pages,
            }
        )

    @mcp.tool()
    def bili_video_related(video: str, limit: int = 10) -> dict:
        """获取相关推荐视频。"""
        view = client.video_view(video)
        data = client.request(
            "GET", f"{API}/x/web-interface/archive/related", params={"bvid": view["bvid"]}
        )
        return {
            "bvid": view["bvid"],
            "items": [fmt_search_video(item) for item in (data or [])[: max(1, limit)]],
        }

    @mcp.tool()
    def bili_play_urls(
        video: str,
        page: int = 1,
        qn: int = 80,
        audio_only: bool = False,
    ) -> dict:
        """解析视频的真实播放地址（DASH 视频流 + 音频流，可直接交给播放器）。

        qn 为期望清晰度：16=360P, 32=480P, 64=720P, 80=1080P, 112=1080P+,
        116=1080P60, 120=4K。未登录通常最高只有 720P。
        audio_only=True 时只返回音频流。返回的 URL 有时效，且下载/播放需带 Referer 头。
        """
        ctx = client.video_cid(video, page)
        data = client.request(
            "GET",
            f"{API}/x/player/wbi/playurl",
            params={
                "bvid": ctx["bvid"],
                "cid": ctx["cid"],
                "qn": int(qn),
                "fnval": 4048,
                "fourk": 1,
                "platform": "pc",
            },
            wbi=True,
        )
        dash = data.get("dash") or {}
        timelength = data.get("timelength")
        total_seconds = (
            timelength // 1000
            if isinstance(timelength, (int, float)) and timelength
            else ctx["duration"]
        )
        quality_map = dict(
            zip(
                data.get("accept_quality") or [],
                data.get("accept_description") or [],
            )
        )
        result = {
            "bvid": ctx["bvid"],
            "aid": ctx["aid"],
            "cid": ctx["cid"],
            "page": ctx["page"],
            "part": ctx["part"],
            "duration_text": duration_text(total_seconds),
            "headers": {
                "Referer": "https://www.bilibili.com/",
                "User-Agent": config.user_agent,
            },
            "note": "播放地址有时效（通常数小时），请勿长期缓存；部分清晰度需要登录或大会员。",
        }

        def pick_audio() -> dict | None:
            audios = list(dash.get("audio") or [])
            flac = (dash.get("flac") or {}).get("audio")
            if flac:
                audios.append(flac)
            dolby = (dash.get("dolby") or {}).get("audio")
            if isinstance(dolby, list):
                audios.extend(dolby)
            elif dolby:
                audios.append(dolby)
            if not audios:
                return None
            best = max(audios, key=lambda item: item.get("bandwidth") or 0)
            return compact(
                {
                    "url": best.get("baseUrl") or best.get("base_url"),
                    "backup_url": (best.get("backupUrl") or [None])[0],
                    "codecs": best.get("codecs"),
                    "bandwidth": best.get("bandwidth"),
                }
            )

        audio = pick_audio()
        result["audio"] = audio

        if not audio_only:
            videos = list(dash.get("video") or [])
            if videos:
                preferred = [item for item in videos if item.get("id") == int(qn)]
                pool = preferred or videos
                best = max(pool, key=lambda item: item.get("bandwidth") or 0)
                result["video"] = compact(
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
                result["available_video_qualities"] = [
                    compact(
                        {
                            "quality": item.get("id"),
                            "name": QUALITY_NAMES.get(item.get("id")),
                            "codecs": item.get("codecs"),
                        }
                    )
                    for item in sorted(
                        videos, key=lambda item: item.get("id") or 0, reverse=True
                    )
                ]
            durl = data.get("durl") or []
            if durl:
                result["durl"] = compact(
                    {
                        "url": durl[0].get("url"),
                        "length": durl[0].get("length"),
                        "duration_text": duration_text(
                            (durl[0].get("length") or 0) // 1000
                        ),
                    }
                )

        result["accept_quality"] = [
            compact({"quality": q, "name": quality_map.get(q), "zh": QUALITY_NAMES.get(q)})
            for q in data.get("accept_quality") or []
        ]
        result["current_quality"] = compact(
            {
                "quality": data.get("quality"),
                "name": QUALITY_NAMES.get(data.get("quality")),
            }
        )
        result["login_required"] = not client.is_logged_in() and qn > 64
        return result

    @mcp.tool()
    def bili_subtitles(
        video: str, page: int = 1, with_text: bool = True
    ) -> dict:
        """获取视频字幕列表；with_text=True 时同时抓取字幕正文。

        返回带时间戳的文本，方便总结视频内容。未登录时部分字幕可能不可用。
        """
        ctx = client.video_cid(video, page)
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
                    "ai_generated": bool(meta.get("ai_status")),
                }
            )
            if with_text and url:
                try:
                    payload = client.request("GET", url, raw=True)
                    text, truncated = _subtitle_text(
                        (payload or {}).get("body") or [], config.max_text_chars
                    )
                    entry["text"] = text
                    if truncated:
                        entry["truncated"] = True
                except BiliError as exc:
                    entry["text_error"] = str(exc)
            items.append(entry)
        return {
            "bvid": ctx["bvid"],
            "cid": ctx["cid"],
            "page": ctx["page"],
            "count": len(items),
            "items": items,
        }

    @mcp.tool()
    def bili_ai_summary(video: str, page: int = 1) -> dict:
        """获取 B 站官方 AI 视频总结与章节大纲（需要登录，部分视频无总结）。"""
        view = client.video_view(video)
        ctx = client.video_cid(video, page)
        try:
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
        except BiliError as exc:
            if exc.code in (-404, 404):
                return {"available": False, "reason": str(exc)}
            raise
        model = data.get("model_result") or {}
        outline = []
        for section in model.get("outline") or []:
            points = section.get("part_outline") or []
            outline.append(
                {
                    "title": section.get("title"),
                    "points": [
                        compact(
                            {
                                "timestamp": point.get("timestamp"),
                                "content": point.get("content"),
                            }
                        )
                        for point in points
                    ],
                }
            )
        return {
            "available": bool(model),
            "bvid": ctx["bvid"],
            "summary": model.get("summary"),
            "outline": outline,
            "status": data.get("status"),
        }

    @mcp.tool()
    def bili_comments(
        video: str,
        page: int = 1,
        page_size: int = 20,
        sort: Literal["hot", "time"] = "hot",
    ) -> dict:
        """获取视频评论（默认按热度）。"""
        view = client.video_view(video)
        data = client.request(
            "GET",
            f"{API}/x/v2/reply",
            params={
                "type": 1,
                "oid": view["aid"],
                "pn": max(1, int(page)),
                "ps": max(1, min(49, int(page_size))),
                "sort": 2 if sort == "hot" else 0,
            },
        )
        page_info = data.get("page") or {}
        items = []
        for reply in data.get("replies") or []:
            member = reply.get("member") or {}
            content = reply.get("content") or {}
            preview = []
            for sub in reply.get("replies") or []:
                sub_member = sub.get("member") or {}
                preview.append(
                    compact(
                        {
                            "uname": sub_member.get("uname"),
                            "message": clean_html((sub.get("content") or {}).get("message")),
                            "like": sub.get("like"),
                        }
                    )
                )
            items.append(
                compact(
                    {
                        "rpid": reply.get("rpid"),
                        "uname": member.get("uname"),
                        "mid": member.get("mid"),
                        "message": clean_html(content.get("message")),
                        "like": reply.get("like"),
                        "reply_count": reply.get("rcount"),
                        "published_at": ts_text(reply.get("ctime")),
                        "replies": preview[:3],
                    }
                )
            )
        return {
            "bvid": view["bvid"],
            "page": page_info.get("num"),
            "total": page_info.get("count"),
            "is_end": not bool(data.get("replies")),
            "items": items,
        }

    @mcp.tool()
    def bili_danmaku(video: str, page: int = 1, limit: int = 200) -> dict:
        """获取视频弹幕（按出现时间排序，最多 1000 条）。"""
        ctx = client.video_cid(video, page)
        content = client.get_bytes(
            f"{API}/x/v1/dm/list.so", params={"oid": ctx["cid"]}
        )
        try:
            root = ET.fromstring(content)
        except ET.ParseError as exc:
            raise BiliError(-1, f"弹幕解析失败：{exc}") from exc
        items = []
        for node in root.findall("d"):
            attrs = (node.get("p") or "").split(",")
            if len(attrs) < 4:
                continue
            try:
                start = float(attrs[0])
                mode = int(attrs[1])
                color = int(attrs[3])
            except ValueError:
                continue
            items.append(
                {
                    "time": round(start, 2),
                    "time_text": duration_text(start),
                    "mode": mode,
                    "color": f"#{color:06x}",
                    "text": (node.text or "").strip(),
                }
            )
        items.sort(key=lambda item: item["time"])
        cap = max(1, min(1000, int(limit)))
        return {
            "bvid": ctx["bvid"],
            "cid": ctx["cid"],
            "total": len(items),
            "returned": min(len(items), cap),
            "items": items[:cap],
        }

    @mcp.tool()
    def bili_video_online(video: str, page: int = 1) -> dict:
        """查看视频当前同时在看人数。"""
        ctx = client.video_cid(video, page)
        data = client.request(
            "GET",
            f"{API}/x/player/online/total",
            params={"bvid": ctx["bvid"], "cid": ctx["cid"]},
        )
        return {
            "bvid": ctx["bvid"],
            "cid": ctx["cid"],
            "total_online": data.get("total"),
            "count": data.get("count"),
            "sections": data.get("section_archive_items"),
        }

    @mcp.tool()
    def bili_open_video(video: str, page: int = 1) -> dict:
        """在运行 MCP 服务的机器上用默认浏览器打开视频页面（可直接观看）。

        如果希望在远程设备观看，请使用 bili_play_urls 拿到直链后交给播放器。
        """
        view = client.video_view(video)
        url = f"https://www.bilibili.com/video/{view['bvid']}?p={max(1, int(page))}"
        opened = False
        if config.open_browser:
            try:
                opened = bool(webbrowser.open(url))
            except Exception:
                opened = False
        return {
            "url": url,
            "opened": opened,
            "hint": ""
            if opened
            else "未能自动唤起浏览器（可能是无图形界面环境），请手动访问 url，或使用 bili_play_urls 获取播放直链。",
        }
