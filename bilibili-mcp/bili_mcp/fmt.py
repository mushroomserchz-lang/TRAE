"""把 B 站接口的原始结构压缩成适合大模型阅读的字段。"""

from __future__ import annotations

import html
import re
from datetime import datetime

_TAG_RE = re.compile(r"<[^>]+>")


def clean_html(text: str | None) -> str:
    if not text:
        return ""
    return html.unescape(_TAG_RE.sub("", text)).strip()


def duration_text(seconds: int | float | None) -> str:
    try:
        total = int(seconds or 0)
    except (TypeError, ValueError):
        return ""
    if total <= 0:
        return ""
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def ts_text(timestamp: int | float | None) -> str:
    if not timestamp:
        return ""
    try:
        return datetime.fromtimestamp(int(timestamp)).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OSError, OverflowError):
        return ""


def compact(data: dict) -> dict:
    """去掉空值，避免输出里全是 null。"""
    return {
        k: v
        for k, v in data.items()
        if v is not None and v != "" and v != [] and v != {}
    }


def fmt_video(video: dict, *, with_desc: bool = False) -> dict:
    owner = video.get("owner") or {}
    stat = video.get("stat") or {}
    out = compact(
        {
            "bvid": video.get("bvid"),
            "aid": video.get("aid"),
            "title": clean_html(video.get("title")),
            "author": clean_html(owner.get("name") or video.get("author")),
            "mid": owner.get("mid") or video.get("mid"),
            "url": f"https://www.bilibili.com/video/{video['bvid']}"
            if video.get("bvid")
            else video.get("arcurl"),
            "cover": video.get("pic") or video.get("cover"),
            "duration": video.get("duration"),
            "duration_text": duration_text(video.get("duration")),
            "published_at": ts_text(video.get("pubdate") or video.get("created")),
            "views": stat.get("view", video.get("play")),
            "danmaku": stat.get("danmaku", video.get("video_review")),
            "likes": stat.get("like"),
            "coins": stat.get("coin"),
            "favorites": stat.get("favorite", video.get("favorites")),
            "replies": stat.get("reply", video.get("review")),
            "shares": stat.get("share"),
            "category": video.get("tname"),
        }
    )
    if with_desc:
        out["description"] = clean_html(video.get("desc"))
    return out


def fmt_search_video(item: dict) -> dict:
    if item.get("owner") or item.get("stat"):
        out = fmt_video(item)
        out["description"] = clean_html(item.get("desc") or item.get("description"))[:200]
        if item.get("tag"):
            out["tags"] = clean_html(item.get("tag"))[:120]
        return out
    out = fmt_video(
        {
            "bvid": item.get("bvid"),
            "aid": item.get("aid"),
            "title": item.get("title"),
            "author": item.get("author"),
            "mid": item.get("mid"),
            "pic": item.get("pic") or item.get("cover"),
            "duration": item.get("duration"),
            "pubdate": item.get("pubdate"),
            "play": item.get("play"),
            "video_review": item.get("video_review"),
            "favorites": item.get("favorites"),
            "review": item.get("review"),
            "tname": item.get("typename"),
            "arcurl": item.get("arcurl"),
        }
    )
    out["description"] = clean_html(item.get("description"))[:200]
    out["tags"] = clean_html(item.get("tag"))[:120]
    return out


def fmt_user(user: dict) -> dict:
    vip = user.get("vip") or {}
    official = user.get("official") or {}
    level = user.get("level_info") or user.get("level")
    if isinstance(level, dict):
        level_value = level.get("current_level")
    else:
        level_value = level
    return compact(
        {
            "mid": user.get("mid"),
            "name": clean_html(user.get("uname") or user.get("name")),
            "sign": clean_html(user.get("usign") or user.get("sign")),
            "avatar": user.get("upic") or user.get("face"),
            "level": level_value or user.get("level"),
            "fans": user.get("fans"),
            "following": user.get("friend") or user.get("following"),
            "videos": user.get("videos") or user.get("archive_count"),
            "likes": user.get("likes"),
            "is_vip": bool(vip.get("status")) if isinstance(vip, dict) else bool(vip),
            "official": clean_html(official.get("title") if isinstance(official, dict) else ""),
        }
    )
