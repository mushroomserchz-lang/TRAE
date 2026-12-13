"""B 站私信：会话、消息、发送与内容解析。"""

from __future__ import annotations

import json
import time
import uuid

from .client import VC_API, BiliClient, BiliError
from .fmt import clean_html, compact, ts_text
from .store import load_state, save_state

PM_REFERER = "https://message.bilibili.com/"


def _timestamp(value) -> int:
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        return 0
    if number > 10_000_000_000:
        return number // 1000
    return number


def parse_content(message: dict) -> str:
    """把私信 content 字段转成可读文本。"""
    raw = message.get("content")
    msg_type = message.get("msg_type")
    if isinstance(raw, dict):
        data = raw
    else:
        try:
            data = json.loads(raw or "{}")
        except (TypeError, ValueError):
            return str(raw or "")
    if not isinstance(data, dict):
        return str(raw or "")
    if msg_type == 1:
        return clean_html(data.get("content"))
    if msg_type == 2:
        return "[图片]"
    if msg_type == 3:
        return "[语音]"
    if msg_type == 5:
        return clean_html(data.get("content")) or "[表情]"
    if msg_type == 6:
        return "[视频]"
    if msg_type == 7:
        return "[撤回的消息]"
    if msg_type == 10:
        return clean_html(data.get("content")) or "[系统消息]"
    if msg_type == 13:
        return "[卡片消息]"
    return clean_html(data.get("content") or data.get("title")) or f"[消息 {msg_type}]"


def _device_id(config, talker_id: int) -> str:
    state = load_state(config)
    devices = state.setdefault("dev_ids", {})
    key = str(talker_id)
    if key not in devices:
        devices[key] = str(uuid.uuid4()).upper()
        save_state(config, state)
    return devices[key]


def fetch_sessions(client: BiliClient, limit: int = 30) -> list[dict]:
    data = client.request(
        "GET",
        f"{VC_API}/session_svr/v1/session_svr/get_sessions",
        params={
            "session_type": 1,
            "group_id": 0,
            "build": 0,
            "mobi_app": "web",
        },
        need_login=True,
        headers={"Referer": PM_REFERER, "Origin": PM_REFERER.rstrip("/")},
    )
    items = []
    for session in data.get("session_list") or []:
        info = session.get("account_info") or {}
        last = session.get("last_msg") or {}
        items.append(
            compact(
                {
                    "talker_id": session.get("talker_id"),
                    "name": clean_html(info.get("name")),
                    "avatar": info.get("face"),
                    "sign": clean_html(info.get("sign")),
                    "unread": session.get("unread_count") or 0,
                    "updated_at": ts_text(session.get("at_time")),
                    "updated_ts": _timestamp(session.get("at_time")),
                    "last_message": parse_content(last),
                    "last_sender_uid": last.get("sender_uid"),
                    "last_timestamp": _timestamp(last.get("timestamp")),
                }
            )
        )
    items.sort(key=lambda item: item.get("updated_ts") or 0, reverse=True)
    return items[: max(1, int(limit))]


def fetch_messages(
    client: BiliClient, talker_id: int, size: int = 20
) -> list[dict]:
    my_mid = int(client.nav().get("mid") or 0)
    data = client.request(
        "GET",
        f"{VC_API}/svr_sync/v1/svr_sync/fetch_session_msgs",
        params={
            "talker_id": int(talker_id),
            "session_type": 1,
            "size": max(1, min(200, int(size))),
            "build": 0,
            "mobi_app": "web",
        },
        need_login=True,
        headers={"Referer": PM_REFERER, "Origin": PM_REFERER.rstrip("/")},
    )
    items = []
    for message in data.get("messages") or []:
        sender = int(message.get("sender_uid") or 0)
        items.append(
            compact(
                {
                    "sender_uid": sender,
                    "receiver_id": message.get("receiver_id"),
                    "msg_type": message.get("msg_type"),
                    "text": parse_content(message),
                    "timestamp": _timestamp(message.get("timestamp")),
                    "time": ts_text(_timestamp(message.get("timestamp"))),
                    "is_me": sender == my_mid,
                    "msg_key": message.get("msg_key"),
                }
            )
        )
    items.sort(key=lambda item: item.get("timestamp") or 0)
    return items


def send_message(
    client: BiliClient, talker_id: int, text: str, config
) -> dict:
    content = (text or "").strip()
    if not content:
        raise BiliError(-2, "私信内容不能为空")
    if len(content) > 500:
        content = content[:500]
    my_mid = int(client.nav().get("mid") or 0)
    if int(talker_id) == my_mid:
        raise BiliError(-2, "不能给自己发送私信")
    payload = {
        "msg[sender_uid]": my_mid,
        "msg[receiver_id]": int(talker_id),
        "msg[receiver_type]": 1,
        "msg[msg_type]": 1,
        "msg[msg_status]": 0,
        "msg[content]": json.dumps({"content": content}, ensure_ascii=False),
        "msg[timestamp]": int(time.time() * 1000),
        "msg[dev_id]": _device_id(config, int(talker_id)),
        "csrf": client.csrf,
    }
    data = client.request(
        "POST",
        f"{VC_API}/web_im/v1/web_im/send_msg",
        data=payload,
        need_login=True,
        headers={"Referer": PM_REFERER, "Origin": PM_REFERER.rstrip("/")},
    )
    return {
        "talker_id": int(talker_id),
        "text": content,
        "msg_key": (data or {}).get("msg_key"),
        "success": True,
    }
