"""移动端内置服务：网页仪表盘、REST API、SSE 活动流与纯 Python MCP。

不依赖 mcp/uvicorn/pydantic，可在 Android (Chaquopy) 中直接运行。
"""

from __future__ import annotations

import hashlib
import io
import json
import mimetypes
import queue
import secrets
import socket
import threading
import time
import uuid
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import requests

from . import __version__
from .auto_reply import AutoReplyEngine, AutoReplyError, generate_reply
from .client import API, LIVE_API, BiliClient, BiliError
from .config import Config
from .fmt import clean_html, compact, duration_text, fmt_search_video, ts_text
from .mobile_extra import build_extra_tools
from .pm import fetch_messages, fetch_sessions, send_message
from .store import load_settings, save_settings, update_settings
from .tools_live import _codec_urls
from .tools_video import QUALITY_NAMES

ACTIVITY_LIMIT = 300
MAX_SSE_CLIENTS = 12
_SERVER: ThreadingHTTPServer | None = None


def _now_text() -> str:
    return time.strftime("%H:%M:%S")


def _truncate(value, limit: int = 240) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[: limit - 1] + "…"


class ActivityLog:
    def __init__(self, path: Path):
        self.path = path
        self.items: deque[dict] = deque(maxlen=ACTIVITY_LIMIT)
        self.lock = threading.RLock()
        self.subscribers: set[queue.Queue] = set()
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()[-ACTIVITY_LIMIT:]
        except OSError:
            return
        for line in lines:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                self.items.append(item)

    def log(
        self,
        kind: str,
        title: str,
        detail: str = "",
        data: dict | None = None,
    ) -> dict:
        item = {
            "id": uuid.uuid4().hex[:12],
            "ts": int(time.time()),
            "time": _now_text(),
            "kind": kind,
            "title": title,
            "detail": detail or "",
            "data": data or {},
        }
        with self.lock:
            self.items.append(item)
            try:
                with self.path.open("a", encoding="utf-8") as fp:
                    fp.write(json.dumps(item, ensure_ascii=False) + "\n")
            except OSError:
                pass
            dead = []
            for subscriber in self.subscribers:
                try:
                    subscriber.put_nowait(item)
                except queue.Full:
                    dead.append(subscriber)
            for subscriber in dead:
                self.subscribers.discard(subscriber)
        return item

    def recent(self, limit: int = 80) -> list[dict]:
        with self.lock:
            return list(self.items)[-limit:]

    def subscribe(self) -> queue.Queue:
        subscriber: queue.Queue = queue.Queue(maxsize=80)
        with self.lock:
            if len(self.subscribers) >= MAX_SSE_CLIENTS:
                oldest = next(iter(self.subscribers))
                self.subscribers.discard(oldest)
            self.subscribers.add(subscriber)
        return subscriber

    def unsubscribe(self, subscriber: queue.Queue) -> None:
        with self.lock:
            self.subscribers.discard(subscriber)


def _lan_ip() -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except OSError:
        return "127.0.0.1"


def _qr_svg(url: str) -> str:
    try:
        import qrcode
        import qrcode.image.svg

        image = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage)
        buffer = io.BytesIO()
        image.save(buffer)
        return buffer.getvalue().decode("utf-8")
    except Exception:
        return ""


_IMAGE_HOSTS = (
    "hdslb.com",
    "bilibili.com",
    "bilivideo.com",
    "biliimg.com",
    "biliapi.net",
)


def _fetch_image(config: Config, url: str, user_agent: str) -> tuple[bytes, str] | None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return None
    host = (parsed.hostname or "").lower()
    if not any(host == item or host.endswith("." + item) for item in _IMAGE_HOSTS):
        return None
    cache_dir = config.data_dir / "image_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.md5(url.encode("utf-8")).hexdigest()
    cache_file = cache_dir / key
    content_type = mimetypes.guess_type(parsed.path)[0] or "image/jpeg"
    if cache_file.exists():
        try:
            return cache_file.read_bytes(), content_type
        except OSError:
            pass
    try:
        resp = requests.get(
            url,
            headers={
                "Referer": "https://www.bilibili.com/",
                "User-Agent": user_agent,
            },
            timeout=15,
        )
    except requests.RequestException:
        return None
    if resp.status_code >= 400 or not resp.content or len(resp.content) > 8 * 1024 * 1024:
        return None
    content_type = resp.headers.get("Content-Type") or content_type
    try:
        cache_file.write_bytes(resp.content)
    except OSError:
        pass
    return resp.content, content_type


def _video_info(client: BiliClient, video: str) -> dict:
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
    return compact(
        {
            "bvid": view.get("bvid"),
            "aid": view.get("aid"),
            "title": clean_html(view.get("title")),
            "description": desc[:800],
            "author": owner.get("name"),
            "mid": owner.get("mid"),
            "avatar": owner.get("face"),
            "cover": view.get("pic"),
            "url": f"https://www.bilibili.com/video/{view.get('bvid')}",
            "duration": view.get("duration"),
            "duration_text": duration_text(view.get("duration")),
            "published_at": ts_text(view.get("pubdate")),
            "views": stat.get("view"),
            "danmaku": stat.get("danmaku"),
            "likes": stat.get("like"),
            "coins": stat.get("coin"),
            "favorites": stat.get("favorite"),
            "replies": stat.get("reply"),
            "category": view.get("tname"),
            "pages": pages,
        }
    )


def _play_urls(
    client: BiliClient, config: Config, video: str, page: int, qn: int
) -> dict:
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
    videos = list(dash.get("video") or [])
    audios = list(dash.get("audio") or [])
    dolby = (dash.get("dolby") or {}).get("audio")
    if isinstance(dolby, list):
        audios.extend(dolby)
    elif dolby:
        audios.append(dolby)
    video_stream = None
    if videos:
        preferred = [item for item in videos if item.get("id") == int(qn)]
        best = max(preferred or videos, key=lambda item: item.get("bandwidth") or 0)
        video_stream = compact(
            {
                "quality": best.get("id"),
                "quality_name": QUALITY_NAMES.get(best.get("id")),
                "url": best.get("baseUrl") or best.get("base_url"),
                "codecs": best.get("codecs"),
                "width": best.get("width"),
                "height": best.get("height"),
            }
        )
    audio_stream = None
    if audios:
        best_audio = max(audios, key=lambda item: item.get("bandwidth") or 0)
        audio_stream = compact(
            {
                "url": best_audio.get("baseUrl") or best_audio.get("base_url"),
                "codecs": best_audio.get("codecs"),
            }
        )
    durl = data.get("durl") or []
    return {
        "bvid": ctx["bvid"],
        "cid": ctx["cid"],
        "page": ctx["page"],
        "part": ctx["part"],
        "quality": data.get("quality"),
        "accept_quality": [
            compact({"quality": item, "name": QUALITY_NAMES.get(item)})
            for item in data.get("accept_quality") or []
        ],
        "video": video_stream,
        "audio": audio_stream,
        "durl": compact(
            {
                "url": (durl[0] or {}).get("url"),
                "duration_text": duration_text(((durl[0] or {}).get("length") or 0) // 1000),
            }
        )
        if durl
        else None,
        "headers": {
            "Referer": "https://www.bilibili.com/",
            "User-Agent": config.user_agent,
        },
        "note": "播放地址有时效，播放时需带 Referer；未登录通常最高 720P。",
    }


def _live_stream(client: BiliClient, config: Config, room_id: int, qn: int) -> dict:
    info = client.request(
        "GET", f"{LIVE_API}/room/v1/Room/get_info", params={"room_id": int(room_id)}
    )
    if info.get("live_status") != 1:
        return {
            "room_id": info.get("room_id"),
            "title": clean_html(info.get("title")),
            "live": False,
            "reason": "当前未开播",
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
    variants = []
    for stream in play.get("stream") or []:
        for fmt in stream.get("format") or []:
            for codec in fmt.get("codec") or []:
                urls = _codec_urls(codec)
                if not urls:
                    continue
                variants.append(
                    compact(
                        {
                            "protocol": stream.get("protocol_name"),
                            "format": fmt.get("format_name"),
                            "codec": codec.get("codec_name"),
                            "quality": codec.get("current_qn"),
                            "url": urls[0],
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
            "User-Agent": config.user_agent,
        },
        "variants": variants,
    }


def _dash_from_pgc(client: BiliClient, config: Config, ep_id: int, qn: int) -> dict:
    payload = client.request(
        "GET",
        "https://api.bilibili.com/pgc/player/web/playurl",
        params={"ep_id": int(ep_id), "qn": int(qn), "fnval": 4048, "fourk": 1},
        raw=True,
    )
    if payload.get("code") != 0:
        raise BiliError(payload.get("code", -1), payload.get("message") or "番剧接口错误")
    data = payload.get("result") or {}
    dash = data.get("dash") or {}
    videos = list(dash.get("video") or [])
    audios = list(dash.get("audio") or [])
    video_stream = None
    if videos:
        best = max(videos, key=lambda item: item.get("bandwidth") or 0)
        video_stream = compact(
            {
                "quality": best.get("id"),
                "quality_name": QUALITY_NAMES.get(best.get("id")),
                "url": best.get("baseUrl") or best.get("base_url"),
            }
        )
    audio_stream = None
    if audios:
        best_audio = max(audios, key=lambda item: item.get("bandwidth") or 0)
        audio_stream = {
            "url": best_audio.get("baseUrl") or best_audio.get("base_url"),
        }
    return {
        "ep_id": int(ep_id),
        "video": video_stream,
        "audio": audio_stream,
        "is_preview": data.get("is_preview"),
        "headers": {
            "Referer": "https://www.bilibili.com/",
            "User-Agent": config.user_agent,
        },
        "available": bool(video_stream),
    }


def _search(client: BiliClient, keyword: str, page: int, page_size: int) -> dict:
    data = client.request(
        "GET",
        f"{API}/x/web-interface/wbi/search/type",
        params={
            "search_type": "video",
            "keyword": keyword,
            "page": max(1, int(page)),
            "page_size": max(1, min(30, int(page_size))),
        },
        wbi=True,
    )
    return {
        "keyword": keyword,
        "total": data.get("numResults"),
        "items": [fmt_search_video(item) for item in data.get("result") or []],
    }


def _feed(client: BiliClient, page: int = 1, page_size: int = 12) -> dict:
    params = {
        "ps": max(1, min(30, int(page_size))),
        "fresh_type": 3,
        "fresh_idx": max(1, int(page)),
        "fresh_idx_1h": max(1, int(page)),
        "brush": 0,
        "homepage_ver": 1,
        "feed_version": "V8",
    }
    try:
        data = client.request(
            "GET",
            f"{API}/x/web-interface/wbi/index/top/feed/rcmd",
            params=params,
            wbi=True,
        )
        items = [
            fmt_search_video(item) for item in data.get("item") or [] if item.get("bvid")
        ]
        if items:
            return {"items": items, "source": "recommend"}
    except BiliError:
        pass
    data = client.request(
        "GET", f"{API}/x/web-interface/popular", params={"pn": 1, "ps": int(page_size)}
    )
    return {
        "items": [fmt_search_video(item) for item in data.get("list") or []],
        "source": "popular",
    }


class MobileState:
    def __init__(self, config: Config):
        self.config = config
        self.settings = load_settings(config)
        token = (self.settings.get("mcp") or {}).get("token") or ""
        if not token:
            token = secrets.token_urlsafe(18)
            self.settings = update_settings(config, {"mcp": {"token": token}})
        self.client = BiliClient(config)
        self.activity = ActivityLog(config.data_dir / "activity.jsonl")
        self.engine = AutoReplyEngine(self.client, config, self._log_activity)
        self.current_video: dict = {}
        self.current_mirror: dict = {"view": "idle", "ts": int(time.time())}
        self.httpd: ThreadingHTTPServer | None = None
        if (self.settings.get("auto_reply") or {}).get("enabled"):
            self.engine.start()

    def _log_activity(self, kind: str, title: str, detail: str = "", data=None):
        self.activity.log(kind, title, detail, data)

    def reload_settings(self) -> dict:
        self.settings = load_settings(self.config)
        return self.settings

    def write_enabled(self) -> bool:
        return bool(
            (self.settings.get("bilibili") or {}).get("allow_write")
            or self.config.allow_write
        )

    def open_video(self, video: str, page: int = 1) -> dict:
        view = self.client.video_view(video)
        page = max(1, int(page))
        url = f"https://www.bilibili.com/video/{view['bvid']}?p={page}"
        info = {
            "bvid": view.get("bvid"),
            "title": clean_html(view.get("title")),
            "cover": view.get("pic"),
            "url": url,
            "page": page,
            "ts": int(time.time()),
        }
        self.current_video = info
        self.current_mirror = {
            "view": "video",
            "ts": int(time.time()),
            "video": {
                "bvid": info.get("bvid"),
                "title": info.get("title"),
                "cover": info.get("cover"),
                "url": info.get("url"),
            },
        }
        self.activity.log(
            "player", "AI 打开了视频", info["title"], {**info, "mirror": self.current_mirror}
        )
        return info

    def lan_url(self) -> str:
        port = int((self.settings.get("mcp") or {}).get("port") or 8765)
        return f"http://{_lan_ip()}:{port}"

    def bootstrap(self) -> dict:
        nav = {}
        try:
            nav = self.client.nav()
        except BiliError:
            pass
        settings = load_settings(self.config)
        openai = dict(settings.get("openai") or {})
        openai["api_key_set"] = bool(openai.pop("api_key", ""))
        settings = dict(settings)
        settings["openai"] = openai
        return {
            "version": __version__,
            "logged_in": bool(nav.get("isLogin")),
            "me": compact(
                {
                    "mid": nav.get("mid"),
                    "name": nav.get("uname"),
                    "face": nav.get("face"),
                    "level": (nav.get("level_info") or {}).get("current_level"),
                }
            ),
            "settings": settings,
            "write_enabled": self.write_enabled(),
            "auto_reply_running": self.engine.running,
            "mcp": {
                "url": f"http://127.0.0.1:{settings['mcp'].get('port', 8765)}/mcp",
                "lan_url": self.lan_url() + "/mcp",
                "token": settings["mcp"].get("token", ""),
            },
            "current_video": self.current_video,
            "mirror": self.current_mirror,
            "activity": self.activity.recent(40),
            "lan_url": self.lan_url(),
        }


def _base_tools(state: MobileState) -> list[dict]:
    def schema(props: dict, required: list[str] | None = None) -> dict:
        return {"type": "object", "properties": props, "required": required or []}

    def auth_status(args: dict) -> dict:
        nav = state.client.nav(force=True)
        return {
            "logged_in": bool(nav.get("isLogin")),
            "mid": nav.get("mid"),
            "name": nav.get("uname"),
            "level": (nav.get("level_info") or {}).get("current_level"),
            "coins": nav.get("money"),
        }

    def login_qr(args: dict) -> dict:
        data = state.client.qr_generate()
        return {
            "qrcode_key": data.get("qrcode_key"),
            "qr_url": data.get("url"),
            "next": "在应用设置页扫码，或调用 bili_login_qr_poll",
        }

    def login_poll(args: dict) -> dict:
        return state.client.qr_poll(args["qrcode_key"])

    def import_cookie(args: dict) -> dict:
        return state.client.import_cookies(args["cookie"])

    def feed(args: dict) -> dict:
        return _feed(state.client, args.get("page", 1), args.get("page_size", 12))

    def search(args: dict) -> dict:
        return _search(
            state.client,
            args["keyword"],
            args.get("page", 1),
            args.get("page_size", 20),
        )

    def video_info(args: dict) -> dict:
        return _video_info(state.client, args["video"])

    def play_urls(args: dict) -> dict:
        return _play_urls(
            state.client,
            state.config,
            args["video"],
            args.get("page", 1),
            args.get("qn", 80),
        )

    def comments(args: dict) -> dict:
        view = state.client.video_view(args["video"])
        data = state.client.request(
            "GET",
            f"{API}/x/v2/reply",
            params={
                "type": 1,
                "oid": view["aid"],
                "pn": max(1, int(args.get("page", 1))),
                "ps": max(1, min(30, int(args.get("page_size", 10)))),
                "sort": 2,
            },
        )
        items = []
        for reply in data.get("replies") or []:
            member = reply.get("member") or {}
            items.append(
                compact(
                    {
                        "uname": member.get("uname"),
                        "message": clean_html((reply.get("content") or {}).get("message")),
                        "like": reply.get("like"),
                    }
                )
            )
        return {
            "bvid": view["bvid"],
            "total": (data.get("page") or {}).get("count"),
            "items": items,
        }

    def live_room(args: dict) -> dict:
        info = state.client.request(
            "GET",
            f"{LIVE_API}/room/v1/Room/get_info",
            params={"room_id": int(args["room_id"])},
        )
        return compact(
            {
                "room_id": info.get("room_id"),
                "title": clean_html(info.get("title")),
                "status": "直播中" if info.get("live_status") == 1 else "未开播",
                "online": info.get("online"),
                "area": info.get("area_name"),
                "cover": info.get("user_cover"),
            }
        )

    def live_stream(args: dict) -> dict:
        return _live_stream(
            state.client, state.config, args["room_id"], args.get("qn", 10000)
        )

    def bangumi_info(args: dict) -> dict:
        params = {}
        if args.get("season_id"):
            params["season_id"] = int(args["season_id"])
        elif args.get("ep_id"):
            params["ep_id"] = int(args["ep_id"])
        else:
            raise BiliError(-2, "需要 season_id 或 ep_id")
        payload = state.client.request(
            "GET",
            "https://api.bilibili.com/pgc/view/web/season",
            params=params,
            raw=True,
        )
        if payload.get("code") != 0:
            raise BiliError(payload.get("code", -1), payload.get("message") or "接口错误")
        data = payload.get("result") or {}
        return compact(
            {
                "season_id": data.get("season_id"),
                "title": clean_html(data.get("title")),
                "cover": data.get("cover"),
                "evaluate": clean_html(data.get("evaluate"))[:300],
                "rating": (data.get("rating") or {}).get("score"),
                "total": data.get("total"),
                "url": f"https://www.bilibili.com/bangumi/play/ss{data.get('season_id')}",
                "episodes": [
                    compact(
                        {
                            "ep_id": ep.get("id"),
                            "title": clean_html(ep.get("title")),
                            "long_title": clean_html(ep.get("long_title")),
                            "url": ep.get("link"),
                        }
                    )
                    for ep in (data.get("episodes") or [])[:50]
                ],
            }
        )

    def bangumi_play(args: dict) -> dict:
        return _dash_from_pgc(
            state.client, state.config, args["ep_id"], args.get("qn", 80)
        )

    def pm_sessions(args: dict) -> dict:
        return {"items": fetch_sessions(state.client, args.get("limit", 30))}

    def pm_messages(args: dict) -> dict:
        return {
            "talker_id": int(args["talker_id"]),
            "items": fetch_messages(
                state.client, args["talker_id"], args.get("size", 20)
            ),
        }

    def pm_send(args: dict) -> dict:
        if not state.write_enabled():
            raise BiliError(-403, "写操作未开启，请在应用设置中打开")
        return send_message(
            state.client, args["talker_id"], args["text"], state.config
        )

    def pm_status(args: dict) -> dict:
        return {
            "running": state.engine.running,
            "last_result": state.engine.last_result,
            "write_enabled": state.write_enabled(),
        }

    def open_video(args: dict) -> dict:
        return state.open_video(args["video"], args.get("page", 1))

    def account_overview(args: dict) -> dict:
        nav = state.client.nav(force=True)
        if not nav.get("isLogin"):
            raise BiliError(-101, "账号未登录")
        stat = state.client.request(
            "GET", f"{API}/x/relation/stat", params={"vmid": nav.get("mid")}
        )
        return compact(
            {
                "mid": nav.get("mid"),
                "name": nav.get("uname"),
                "level": (nav.get("level_info") or {}).get("current_level"),
                "coins": nav.get("money"),
                "following": stat.get("following"),
                "followers": stat.get("follower"),
            }
        )

    return [
        {
            "name": "bili_auth_status",
            "description": "查看 B 站登录状态",
            "inputSchema": schema({}),
            "fn": auth_status,
        },
        {
            "name": "bili_login_qr",
            "description": "生成扫码登录二维码链接",
            "inputSchema": schema({}),
            "fn": login_qr,
        },
        {
            "name": "bili_login_qr_poll",
            "description": "轮询扫码登录结果",
            "inputSchema": schema(
                {"qrcode_key": {"type": "string"}}, ["qrcode_key"]
            ),
            "fn": login_poll,
        },
        {
            "name": "bili_import_cookie",
            "description": "导入 B 站 Cookie 登录",
            "inputSchema": schema({"cookie": {"type": "string"}}, ["cookie"]),
            "fn": import_cookie,
        },
        {
            "name": "bili_home_recommend",
            "description": "获取首页推荐视频",
            "inputSchema": schema(
                {
                    "page": {"type": "integer", "default": 1},
                    "page_size": {"type": "integer", "default": 12},
                }
            ),
            "fn": feed,
        },
        {
            "name": "bili_search",
            "description": "搜索 B 站视频",
            "inputSchema": schema(
                {
                    "keyword": {"type": "string"},
                    "page": {"type": "integer", "default": 1},
                    "page_size": {"type": "integer", "default": 20},
                },
                ["keyword"],
            ),
            "fn": search,
        },
        {
            "name": "bili_video_info",
            "description": "获取视频详情",
            "inputSchema": schema({"video": {"type": "string"}}, ["video"]),
            "fn": video_info,
        },
        {
            "name": "bili_play_urls",
            "description": "解析视频播放地址",
            "inputSchema": schema(
                {
                    "video": {"type": "string"},
                    "page": {"type": "integer", "default": 1},
                    "qn": {"type": "integer", "default": 80},
                },
                ["video"],
            ),
            "fn": play_urls,
        },
        {
            "name": "bili_comments",
            "description": "获取视频评论",
            "inputSchema": schema(
                {
                    "video": {"type": "string"},
                    "page": {"type": "integer", "default": 1},
                    "page_size": {"type": "integer", "default": 10},
                },
                ["video"],
            ),
            "fn": comments,
        },
        {
            "name": "bili_live_room",
            "description": "获取直播间信息",
            "inputSchema": schema({"room_id": {"type": "integer"}}, ["room_id"]),
            "fn": live_room,
        },
        {
            "name": "bili_live_stream",
            "description": "获取直播拉流地址",
            "inputSchema": schema(
                {
                    "room_id": {"type": "integer"},
                    "qn": {"type": "integer", "default": 10000},
                },
                ["room_id"],
            ),
            "fn": live_stream,
        },
        {
            "name": "bili_bangumi_info",
            "description": "获取番剧详情",
            "inputSchema": schema(
                {
                    "season_id": {"type": "integer"},
                    "ep_id": {"type": "integer"},
                }
            ),
            "fn": bangumi_info,
        },
        {
            "name": "bili_bangumi_play_urls",
            "description": "获取番剧播放地址",
            "inputSchema": schema(
                {
                    "ep_id": {"type": "integer"},
                    "qn": {"type": "integer", "default": 80},
                },
                ["ep_id"],
            ),
            "fn": bangumi_play,
        },
        {
            "name": "bili_pm_sessions",
            "description": "获取私信会话列表",
            "inputSchema": schema({"limit": {"type": "integer", "default": 30}}),
            "fn": pm_sessions,
        },
        {
            "name": "bili_pm_messages",
            "description": "获取与某人的私信记录",
            "inputSchema": schema(
                {
                    "talker_id": {"type": "integer"},
                    "size": {"type": "integer", "default": 20},
                },
                ["talker_id"],
            ),
            "fn": pm_messages,
        },
        {
            "name": "bili_pm_send",
            "description": "发送私信（需在应用中开启写操作）",
            "inputSchema": schema(
                {
                    "talker_id": {"type": "integer"},
                    "text": {"type": "string"},
                },
                ["talker_id", "text"],
            ),
            "fn": pm_send,
        },
        {
            "name": "bili_pm_auto_reply_status",
            "description": "查看私信自动回复状态",
            "inputSchema": schema({}),
            "fn": pm_status,
        },
        {
            "name": "bili_open_video",
            "description": "让应用跳转并打开视频（会同步到播放页）",
            "inputSchema": schema(
                {
                    "video": {"type": "string"},
                    "page": {"type": "integer", "default": 1},
                },
                ["video"],
            ),
            "fn": open_video,
        },
        {
            "name": "bili_account_overview",
            "description": "账号概览",
            "inputSchema": schema({}),
            "fn": account_overview,
        },
    ]


def _mcp_tools(state: MobileState) -> list[dict]:
    return _base_tools(state) + build_extra_tools(
        state,
        {
            "video_info": lambda video: _video_info(state.client, video),
            "play_urls": lambda video, page, qn: _play_urls(
                state.client, state.config, video, page, qn
            ),
            "search": lambda keyword, page, page_size: _search(
                state.client, keyword, page, page_size
            ),
            "feed": lambda page, page_size: _feed(
                state.client, page, page_size
            ),
            "live_stream": lambda room_id, qn: _live_stream(
                state.client, state.config, room_id, qn
            ),
            "dash_from_pgc": lambda ep_id, qn: _dash_from_pgc(
                state.client, state.config, ep_id, qn
            ),
        },
    )


def _mirror_for_tool(state: MobileState, name: str, args: dict, result) -> dict | None:
    """把一次 MCP 调用转换成 B 站页面镜像状态。"""
    if not isinstance(result, dict):
        return None
    now = int(time.time())

    def video_payload(info: dict, extra: dict | None = None) -> dict:
        payload = {
            "view": "video",
            "ts": now,
            "video": compact(
                {
                    "bvid": info.get("bvid"),
                    "aid": info.get("aid"),
                    "title": info.get("title"),
                    "author": info.get("author"),
                    "avatar": info.get("avatar"),
                    "cover": info.get("cover"),
                    "duration_text": info.get("duration_text"),
                    "published_at": info.get("published_at"),
                    "views": info.get("views"),
                    "danmaku": info.get("danmaku"),
                    "likes": info.get("likes"),
                    "coins": info.get("coins"),
                    "favorites": info.get("favorites"),
                    "replies": info.get("replies"),
                    "description": info.get("description"),
                    "url": info.get("url"),
                    "page": info.get("page") or 1,
                }
            ),
        }
        if extra:
            payload.update(extra)
        return payload

    if name == "bili_search":
        return {
            "view": "search",
            "ts": now,
            "keyword": args.get("keyword") or "",
            "items": (result.get("items") or [])[:18],
        }
    if name in ("bili_home_recommend", "bili_popular", "bili_ranking"):
        return {
            "view": "home",
            "ts": now,
            "source": name.replace("bili_", ""),
            "items": (result.get("items") or [])[:18],
        }
    if name in ("bili_video_info", "bili_play_urls", "bili_open_video"):
        info = result
        if name == "bili_play_urls" and not result.get("title"):
            try:
                info = _video_info(state.client, result.get("bvid") or args.get("video"))
            except Exception:
                info = state.current_video or result
        if name == "bili_open_video":
            info = state.current_video or result
        extra = {}
        if result.get("video") or result.get("audio"):
            extra["stream"] = compact(
                {
                    "quality": (result.get("video") or {}).get("quality"),
                    "quality_name": (result.get("video") or {}).get("quality_name"),
                }
            )
        return video_payload(info, extra)
    if name == "bili_comments":
        current = state.current_mirror if state.current_mirror.get("view") == "video" else {}
        if not current:
            try:
                current = video_payload(_video_info(state.client, args.get("video")))
            except Exception:
                return None
        current = dict(current)
        current["comments"] = (result.get("items") or [])[:5]
        return current
    if name == "bili_danmaku":
        current = state.current_mirror if state.current_mirror.get("view") == "video" else {}
        if not current:
            return None
        current = dict(current)
        current["danmaku_preview"] = (result.get("items") or [])[-8:]
        return current
    if name in ("bili_live_room", "bili_live_stream"):
        current = state.current_mirror if state.current_mirror.get("view") == "live" else {}
        merged = dict(current)
        merged.update({"view": "live", "ts": now})
        merged["room"] = {**(current.get("room") or {}), **{k: v for k, v in result.items() if k != "variants"}}
        if result.get("variants"):
            merged["variants"] = result["variants"][:4]
        return merged
    if name in ("bili_bangumi_info", "bili_bangumi_play_urls"):
        current = state.current_mirror if state.current_mirror.get("view") == "bangumi" else {}
        merged = dict(current)
        merged.update({"view": "bangumi", "ts": now})
        merged["bangumi"] = {**(current.get("bangumi") or {}), **result}
        return merged
    if name == "bili_pm_sessions":
        return {
            "view": "messages",
            "ts": now,
            "sessions": (result.get("items") or [])[:30],
        }
    if name == "bili_pm_messages":
        current = state.current_mirror if state.current_mirror.get("view") == "messages" else {}
        return {
            "view": "messages",
            "ts": now,
            "sessions": current.get("sessions") or [],
            "talker_id": result.get("talker_id"),
            "messages": (result.get("items") or [])[-30:],
        }
    if name == "bili_pm_send":
        current = dict(state.current_mirror) if state.current_mirror.get("view") == "messages" else {"view": "messages"}
        current["ts"] = now
        current["action"] = "已发送私信：" + str(result.get("text") or "")[:80]
        return current
    if name in ("bili_user_info", "bili_user_videos"):
        current = state.current_mirror if state.current_mirror.get("view") == "user" else {}
        return {
            "view": "user",
            "ts": now,
            "user": {**(current.get("user") or {}), **result},
        }
    if name in ("bili_dynamic_detail", "bili_dynamic_like", "bili_dynamic_repost"):
        return {"view": "dynamic", "ts": now, "dynamic": result}
    if name in (
        "bili_like",
        "bili_coin",
        "bili_triple",
        "bili_favorite",
        "bili_follow",
        "bili_post_comment",
        "bili_send_danmaku",
        "bili_report_progress",
        "bili_publish_dynamic",
    ):
        current = dict(state.current_mirror)
        if current.get("view") in ("video", "home", "idle", None):
            current["view"] = current.get("view") or "video"
        current["ts"] = now
        current["action"] = f"{name} 已执行"
        current["action_detail"] = _truncate(result, 120)
        return current
    return None


def _mcp_dispatch(state: MobileState, body: dict) -> tuple[int, dict | None]:
    method = body.get("method")
    request_id = body.get("id")
    params = body.get("params") or {}
    if method == "initialize":
        return 200, {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": params.get("protocolVersion") or "2025-06-18",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "bilibili-mobile", "version": __version__},
                "instructions": (
                    "B 站手机端 MCP。支持搜索、视频、直播、番剧、私信与打开视频。"
                    "写操作需在应用设置中开启；请低频调用，避免风控。"
                ),
            },
        }
    if method in ("notifications/initialized", "notifications/cancelled"):
        return 202, None
    if method == "ping":
        return 200, {"jsonrpc": "2.0", "id": request_id, "result": {}}
    if method == "tools/list":
        tools = [
            {
                "name": item["name"],
                "description": item["description"],
                "inputSchema": item["inputSchema"],
            }
            for item in _mcp_tools(state)
        ]
        return 200, {"jsonrpc": "2.0", "id": request_id, "result": {"tools": tools}}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        handler = next(
            (item["fn"] for item in _mcp_tools(state) if item["name"] == name), None
        )
        if not handler:
            return 200, {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32602, "message": f"未知工具：{name}"},
            }
        started = time.time()
        try:
            result = handler(args)
            mirror = _mirror_for_tool(state, name, args, result)
            if mirror:
                state.current_mirror = mirror
            state.activity.log(
                "tool",
                f"AI 调用 {name}",
                _truncate(result),
                {
                    "tool": name,
                    "args": args,
                    "ms": int((time.time() - started) * 1000),
                    "mirror": mirror,
                },
            )
            text = json.dumps(result, ensure_ascii=False, indent=2)
            content = [{"type": "text", "text": text}]
            structured = result if isinstance(result, dict) else {"result": result}
            return 200, {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "content": content,
                    "structuredContent": structured,
                    "isError": False,
                },
            }
        except Exception as exc:
            state.activity.log(
                "tool_error",
                f"AI 调用 {name} 失败",
                _truncate(str(exc)),
                {"tool": name, "args": args},
            )
            return 200, {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "content": [{"type": "text", "text": f"错误：{exc}"}],
                    "isError": True,
                },
            }
    return 200, {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": -32601, "message": f"不支持的方法：{method}"},
    }


class MobileHandler(BaseHTTPRequestHandler):
    state: MobileState

    def log_message(self, fmt, *args):
        return

    # ------------------------------------------------------------------ 辅助
    def _settings(self) -> dict:
        return load_settings(self.state.config)

    def _is_local(self) -> bool:
        return self.client_address[0] in ("127.0.0.1", "::1")

    def _token(self) -> str:
        return str((self._settings().get("mcp") or {}).get("token") or "")

    def _authorized(self, mcp: bool = False) -> bool:
        token = self._token()
        if not token:
            return True
        if not mcp and self._is_local():
            return True
        auth = self.headers.get("Authorization", "")
        if auth == f"Bearer {token}":
            return True
        query = parse_qs(urlparse(self.path).query)
        return query.get("token", [None])[0] == token

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            data = json.loads(raw.decode("utf-8") or "{}")
            return data if isinstance(data, dict) else {}
        except (ValueError, OSError):
            return {}

    def _send_bytes(self, body: bytes, content_type: str, cache: str = "no-store") -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _query(self) -> dict:
        return {key: values[0] for key, values in parse_qs(urlparse(self.path).query).items()}

    # ------------------------------------------------------------------ 路由
    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            return self._send_json(200, {"ok": True, "service": "bilibili-mobile", "version": __version__})
        if path == "/":
            return self._serve_dashboard()
        if path == "/mcp":
            return self._send_json(405, {"error": "请使用 POST 调用 MCP"})
        if path == "/api/image":
            query = self._query()
            result = _fetch_image(
                self.state.config,
                unquote(query.get("url", "")),
                self.state.config.user_agent,
            )
            if not result:
                return self._send_json(404, {"error": "image not found"})
            body, content_type = result
            return self._send_bytes(body, content_type, "public, max-age=86400")
        if not self._authorized():
            return self._send_json(401, {"error": "unauthorized"})
        if path == "/api/bootstrap":
            return self._send_json(200, self.state.bootstrap())
        if path == "/api/mirror":
            return self._send_json(200, {"mirror": self.state.current_mirror})
        if path == "/api/events":
            return self._serve_events()
        if path == "/api/feed":
            query = self._query()
            try:
                return self._send_json(
                    200,
                    _feed(
                        self.state.client,
                        int(query.get("page", 1)),
                        int(query.get("page_size", 12)),
                    ),
                )
            except Exception as exc:
                return self._send_json(500, {"error": str(exc)})
        if path == "/api/search":
            query = self._query()
            try:
                return self._send_json(
                    200,
                    _search(
                        self.state.client,
                        query.get("q", ""),
                        int(query.get("page", 1)),
                        20,
                    ),
                )
            except Exception as exc:
                return self._send_json(500, {"error": str(exc)})
        if path == "/api/video":
            query = self._query()
            try:
                return self._send_json(
                    200, _video_info(self.state.client, query.get("video", ""))
                )
            except Exception as exc:
                return self._send_json(500, {"error": str(exc)})
        if path == "/api/play":
            query = self._query()
            try:
                info = _video_info(self.state.client, query.get("video", ""))
                streams = _play_urls(
                    self.state.client,
                    self.state.config,
                    query.get("video", ""),
                    int(query.get("page", 1)),
                    int(query.get("qn", 80)),
                )
                return self._send_json(200, {"info": info, "streams": streams})
            except Exception as exc:
                return self._send_json(500, {"error": str(exc)})
        if path == "/api/comments":
            query = self._query()
            try:
                view = self.state.client.video_view(query.get("video", ""))
                data = self.state.client.request(
                    "GET",
                    f"{API}/x/v2/reply",
                    params={
                        "type": 1,
                        "oid": view["aid"],
                        "pn": int(query.get("page", 1)),
                        "ps": 12,
                        "sort": 2,
                    },
                )
                items = [
                    compact(
                        {
                            "uname": (reply.get("member") or {}).get("uname"),
                            "message": clean_html(
                                (reply.get("content") or {}).get("message")
                            ),
                            "like": reply.get("like"),
                        }
                    )
                    for reply in data.get("replies") or []
                ]
                return self._send_json(200, {"items": items})
            except Exception as exc:
                return self._send_json(500, {"error": str(exc)})
        if path == "/api/messages/sessions":
            try:
                return self._send_json(
                    200, {"items": fetch_sessions(self.state.client, 40)}
                )
            except Exception as exc:
                return self._send_json(500, {"error": str(exc)})
        if path == "/api/messages":
            query = self._query()
            try:
                return self._send_json(
                    200,
                    {
                        "talker_id": int(query.get("talker_id", 0)),
                        "items": fetch_messages(
                            self.state.client,
                            int(query.get("talker_id", 0)),
                            int(query.get("size", 20)),
                        ),
                    },
                )
            except Exception as exc:
                return self._send_json(500, {"error": str(exc)})
        if path == "/api/activity":
            query = self._query()
            return self._send_json(
                200, {"items": self.state.activity.recent(int(query.get("limit", 80)))}
            )
        if path == "/api/login/qr":
            try:
                data = self.state.client.qr_generate()
                return self._send_json(
                    200,
                    {
                        "qrcode_key": data.get("qrcode_key"),
                        "url": data.get("url"),
                        "svg": _qr_svg(data.get("url") or ""),
                    },
                )
            except Exception as exc:
                return self._send_json(500, {"error": str(exc)})
        if path == "/api/login/poll":
            query = self._query()
            try:
                return self._send_json(
                    200, self.state.client.qr_poll(query.get("qrcode_key", ""))
                )
            except Exception as exc:
                return self._send_json(500, {"error": str(exc)})
        if path == "/api/live":
            query = self._query()
            try:
                return self._send_json(
                    200,
                    _live_stream(
                        self.state.client,
                        self.state.config,
                        int(query.get("room_id", 0)),
                        int(query.get("qn", 10000)),
                    ),
                )
            except Exception as exc:
                return self._send_json(500, {"error": str(exc)})
        return self._send_json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/mcp":
            if not self._authorized(mcp=True):
                return self._send_json(
                    401,
                    {
                        "error": "unauthorized",
                        "hint": "Authorization: Bearer <token>",
                    },
                )
            body = self._read_json()
            status, payload = _mcp_dispatch(self.state, body)
            if payload is None:
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return self._send_json(status, payload)
        if not self._authorized():
            return self._send_json(401, {"error": "unauthorized"})
        if path == "/api/messages/send":
            body = self._read_json()
            try:
                if not self.state.write_enabled():
                    raise BiliError(-403, "写操作未开启")
                result = send_message(
                    self.state.client,
                    int(body.get("talker_id") or 0),
                    body.get("text") or "",
                    self.state.config,
                )
                self.state.activity.log(
                    "message", "已发送私信", body.get("text") or "", result
                )
                return self._send_json(200, result)
            except Exception as exc:
                return self._send_json(500, {"error": str(exc)})
        if path == "/api/messages/suggest":
            body = self._read_json()
            try:
                settings = load_settings(self.state.config)
                messages = fetch_messages(
                    self.state.client, int(body.get("talker_id") or 0), 12
                )
                reply = generate_reply(messages, settings)
                return self._send_json(200, {"reply": reply})
            except Exception as exc:
                return self._send_json(500, {"error": str(exc)})
        if path == "/api/settings":
            body = self._read_json()
            try:
                settings = update_settings(self.state.config, body)
                self.state.settings = settings
                enabled = bool((settings.get("auto_reply") or {}).get("enabled"))
                if enabled and not self.state.engine.running:
                    self.state.engine.start()
                if not enabled and self.state.engine.running:
                    self.state.engine.stop()
                return self._send_json(200, {"ok": True})
            except Exception as exc:
                return self._send_json(500, {"error": str(exc)})
        if path == "/api/login/import":
            body = self._read_json()
            try:
                result = self.state.client.import_cookies(body.get("cookie") or "")
                return self._send_json(200, result)
            except Exception as exc:
                return self._send_json(500, {"error": str(exc)})
        if path == "/api/login/logout":
            self.state.client.logout()
            return self._send_json(200, {"ok": True})
        if path == "/api/open":
            body = self._read_json()
            try:
                result = self.state.open_video(
                    body.get("video") or body.get("url") or "",
                    int(body.get("page") or 1),
                )
                return self._send_json(200, result)
            except Exception as exc:
                return self._send_json(500, {"error": str(exc)})
        if path == "/api/ai/test":
            try:
                reply = generate_reply(
                    [{"text": "你好，请用一句话介绍你自己", "is_me": False}],
                    load_settings(self.state.config),
                )
                return self._send_json(200, {"ok": True, "reply": reply})
            except Exception as exc:
                return self._send_json(500, {"error": str(exc)})
        if path == "/api/auto_reply/start":
            return self._send_json(200, self.state.engine.start())
        if path == "/api/auto_reply/stop":
            return self._send_json(200, self.state.engine.stop())
        if path == "/api/auto_reply/test":
            body = self._read_json()
            try:
                result = self.state.engine.suggest(int(body.get("talker_id") or 0))
                return self._send_json(200, result)
            except Exception as exc:
                return self._send_json(500, {"error": str(exc)})
        return self._send_json(404, {"error": "not found"})

    # ------------------------------------------------------------------ 静态/SSE
    def _serve_dashboard(self):
        path = Path(__file__).with_name("web") / "dashboard.html"
        try:
            body = path.read_bytes()
        except OSError:
            return self._send_json(500, {"error": "dashboard.html 缺失"})
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _serve_events(self):
        subscriber = self.state.activity.subscribe()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        try:
            self.wfile.write(b"event: hello\ndata: {}\n\n")
            self.wfile.flush()
            while True:
                try:
                    item = subscriber.get(timeout=15)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                data = json.dumps(item, ensure_ascii=False)
                self.wfile.write(f"event: activity\ndata: {data}\n\n".encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.state.activity.unsubscribe(subscriber)


def run_server(data_dir: str, host: str | None = None, port: int | None = None) -> None:
    global _SERVER
    config = Config(data_dir=Path(data_dir))
    state = MobileState(config)
    settings = load_settings(config)
    if port is None:
        port = int((settings.get("mcp") or {}).get("port") or 8765)
    if host is None:
        allow_lan = (settings.get("mcp") or {}).get("allow_lan", True)
        host = "0.0.0.0" if allow_lan else "127.0.0.1"
    handler = type("Handler", (MobileHandler,), {"state": state})
    httpd = ThreadingHTTPServer((host, int(port)), handler)
    state.httpd = httpd
    _SERVER = httpd
    state.activity.log(
        "server",
        "MCP 服务已启动",
        f"http://{_lan_ip()}:{port}/mcp",
        {"port": port, "host": host},
    )
    httpd.serve_forever(poll_interval=0.5)


def stop_server() -> None:
    global _SERVER
    server = _SERVER
    if server is not None:
        threading.Thread(target=server.shutdown, daemon=True).start()
        _SERVER = None
