"""B 站直播弹幕：通过官方 WebSocket 采集一小段时间内的弹幕。"""

from __future__ import annotations

import json
import struct
import time
import zlib
from typing import Any

from .client import BiliClient, BiliError


def _pack(operation: int, body: bytes, version: int = 1) -> bytes:
    return struct.pack(">IHHII", 16 + len(body), 16, version, operation, 1) + body


def _decode_packet(raw: bytes) -> list[dict]:
    messages = []
    offset = 0
    while offset + 16 <= len(raw):
        try:
            length, header_len, version, operation, _seq = struct.unpack(
                ">IHHII", raw[offset : offset + 16]
            )
        except struct.error:
            break
        if length < 16 or offset + length > len(raw):
            break
        payload = raw[offset + header_len : offset + length]
        offset += length
        if operation == 5:
            if version == 2:
                try:
                    payload = zlib.decompress(payload)
                except zlib.error:
                    pass
            # 可能包含嵌套的多个数据包
            inner = 0
            while inner + 16 <= len(payload):
                try:
                    length2, header_len2, _v2, op2, _s2 = struct.unpack(
                        ">IHHII", payload[inner : inner + 16]
                    )
                except struct.error:
                    break
                if length2 < 16 or inner + length2 > len(payload):
                    break
                data = payload[inner + header_len2 : inner + length2]
                inner += length2
                if op2 != 5:
                    continue
                try:
                    message = json.loads(data.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(message, dict):
                    messages.append(message)
    return messages


def fetch_live_danmaku(
    client: BiliClient,
    room_id: int,
    duration: float = 5.0,
    limit: int = 50,
) -> dict:
    """连接直播间弹幕服务器，采集 duration 秒内的弹幕。"""
    try:
        import websocket
    except ImportError as exc:
        raise BiliError(-1, "缺少 websocket-client，请先安装") from exc

    info = client.request(
        "GET",
        "https://api.live.bilibili.com/xlive/web-room/v1/index/getDanmuInfo",
        params={"id": int(room_id), "type": 0},
        wbi=True,
    )
    hosts = info.get("host_list") or []
    token = info.get("token") or ""
    if not hosts or not token:
        raise BiliError(-1, "未获取到直播弹幕服务器地址")

    duration = max(3.0, min(10.0, float(duration)))
    cap = max(1, min(200, int(limit)))
    collected: list[dict] = []
    last_error: Exception | None = None

    for host_info in hosts[:3]:
        host = host_info.get("host")
        port = host_info.get("wss_port") or 443
        if not host:
            continue
        ws = None
        try:
            ws = websocket.create_connection(
                f"wss://{host}:{port}/sub",
                header={
                    "Origin": "https://live.bilibili.com",
                    "User-Agent": client.cfg.user_agent,
                },
                timeout=duration + 2,
                http_proxy_host=None,
                http_proxy_port=None,
                proxy_type=None,
            )
            auth = {
                "uid": 0,
                "roomid": int(room_id),
                "protover": 2,
                "platform": "web",
                "type": 2,
                "key": token,
            }
            ws.send(_pack(7, json.dumps(auth).encode("utf-8")))
            deadline = time.time() + duration
            while time.time() < deadline:
                try:
                    ws.settimeout(max(0.5, deadline - time.time()))
                    raw = ws.recv()
                except Exception:
                    break
                if isinstance(raw, str):
                    raw = raw.encode("utf-8", "ignore")
                for message in _decode_packet(raw):
                    command = str(message.get("cmd") or "")
                    if not command.startswith("DANMU_MSG"):
                        continue
                    info_list = message.get("info") or []
                    text = ""
                    user = ""
                    try:
                        text = str(info_list[1])
                        user = str(info_list[2][1])
                    except (IndexError, TypeError):
                        text = str(message.get("data") or "")
                    if not text:
                        continue
                    collected.append(
                        {
                            "user": user,
                            "text": text,
                            "time": int(time.time()),
                        }
                    )
                    if len(collected) >= cap:
                        break
                if len(collected) >= cap:
                    break
            if collected:
                break
        except Exception as exc:
            last_error = exc
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass

    if not collected and last_error is not None:
        raise BiliError(
            -1,
            "直播弹幕连接失败（可能是网络环境不支持 WebSocket）："
            + str(last_error)[:160],
        )
    return {
        "room_id": int(room_id),
        "count": len(collected),
        "duration_seconds": duration,
        "items": collected[:cap],
        "note": "直播弹幕为实时流，本工具会在连接后采集几秒钟。",
    }
