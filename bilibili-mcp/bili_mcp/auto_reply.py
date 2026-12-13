"""私信自动回复引擎：白名单/关键词触发、AI 生成、频率限制。"""

from __future__ import annotations

import threading
import time
from typing import Callable

import requests

from .client import BiliClient, BiliError
from .fmt import clean_html
from .pm import fetch_messages, fetch_sessions, send_message
from .store import load_settings, load_state, save_state


class AutoReplyError(RuntimeError):
    pass


def _log_noop(kind: str, title: str, detail: str = "", extra: dict | None = None) -> None:
    print(f"[{kind}] {title} {detail}")


def _chat_url(base_url: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise AutoReplyError("未配置 OpenAI base_url")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def generate_reply(
    messages: list[dict],
    settings: dict,
    memory: list[dict] | None = None,
    profile: dict | None = None,
    extra_prompt: str = "",
) -> str:
    openai = settings.get("openai") or {}
    api_key = (openai.get("api_key") or "").strip()
    if not api_key:
        raise AutoReplyError("未配置 OpenAI API Key")
    model = (openai.get("model") or "gpt-4o-mini").strip()
    system_prompt = (openai.get("system_prompt") or "").strip()
    name = clean_html((profile or {}).get("name"))
    if name:
        system_prompt += f"\n你正在和 B 站用户「{name}」私信。"
    if extra_prompt:
        system_prompt += "\n" + extra_prompt
    conversation = [{"role": "system", "content": system_prompt}]
    for item in (memory or [])[-20:]:
        text = (item.get("text") or "").strip()
        if not text:
            continue
        conversation.append(
            {
                "role": "assistant" if item.get("role") == "assistant" else "user",
                "content": text,
            }
        )
    for message in messages[-10:]:
        text = (message.get("text") or "").strip()
        if not text:
            continue
        role = "assistant" if message.get("is_me") else "user"
        conversation.append({"role": role, "content": text})
    if len(conversation) == 1 or conversation[-1]["role"] != "user":
        conversation.append({"role": "user", "content": "（对方发来一条新私信）"})
    try:
        resp = requests.post(
            _chat_url(openai.get("base_url") or ""),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "messages": conversation,
                "temperature": float(openai.get("temperature") or 0.6),
                "max_tokens": int(openai.get("max_tokens") or 300),
            },
            timeout=40,
        )
    except requests.RequestException as exc:
        raise AutoReplyError(f"AI 接口请求失败：{exc}") from exc
    if resp.status_code >= 400:
        raise AutoReplyError(f"AI 接口 HTTP {resp.status_code}：{resp.text[:200]}")
    try:
        payload = resp.json()
        content = payload["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise AutoReplyError(f"AI 返回格式异常：{resp.text[:200]}") from exc
    reply = clean_html(content).strip()
    if not reply:
        raise AutoReplyError("AI 返回了空内容")
    signature = ((settings.get("auto_reply") or {}).get("signature") or "").strip()
    if signature and signature not in reply:
        reply = f"{reply}\n{signature}"
    return reply[:500]


class AutoReplyEngine:
    def __init__(
        self,
        client: BiliClient,
        config,
        logger: Callable[[str, str, str, dict | None], None] | None = None,
    ):
        self.client = client
        self.config = config
        self.log = logger or _log_noop
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._tick_lock = threading.Lock()
        self.last_result: dict = {}

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self) -> dict:
        if self.running:
            return {"running": True, "message": "自动回复已在运行"}
        if self._thread is not None and self._thread.is_alive():
            self._stop.set()
            self._thread.join(timeout=2)
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="bili-auto-reply", daemon=True
        )
        self._thread.start()
        self.log("auto_reply", "自动回复已启动", "")
        return {"running": True, "message": "自动回复已启动"}

    def stop(self) -> dict:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=3)
        self._thread = None
        self.log("auto_reply", "自动回复已停止", "")
        return {"running": False, "message": "自动回复已停止"}

    def _loop(self) -> None:
        while not self._stop.is_set():
            settings = load_settings(self.config)
            interval = max(
                15,
                int((settings.get("auto_reply") or {}).get("poll_interval") or 30),
            )
            try:
                self.tick(settings)
            except Exception as exc:  # 后台线程不能退出
                self.log("auto_reply_error", "自动回复轮询失败", str(exc))
            self._stop.wait(interval)

    def _match(self, session: dict, text: str, settings: dict) -> bool:
        policy = settings.get("auto_reply") or {}
        whitelist = {
            int(item)
            for item in (policy.get("whitelist_mids") or [])
            if str(item).strip().lstrip("-").isdigit()
        }
        keywords = [
            str(item).strip().lower()
            for item in (policy.get("keywords") or [])
            if str(item).strip()
        ]
        talker = int(session.get("talker_id") or 0)
        if talker in whitelist:
            return True
        if keywords and any(word in (text or "").lower() for word in keywords):
            return True
        return False

    def tick(self, settings: dict | None = None) -> dict:
        if not self._tick_lock.acquire(blocking=False):
            return {"skipped": "上一轮尚未结束"}
        try:
            settings = settings or load_settings(self.config)
            policy = settings.get("auto_reply") or {}
            if not policy.get("enabled"):
                self.last_result = {"skipped": "自动回复未开启"}
                return self.last_result
            whitelist = [item for item in (policy.get("whitelist_mids") or []) if item]
            keywords = [item for item in (policy.get("keywords") or []) if item]
            if not whitelist and not keywords:
                self.last_result = {"skipped": "未配置白名单或关键词（安全限制）"}
                return self.last_result
            if not self.client.is_logged_in():
                self.last_result = {"skipped": "未登录"}
                return self.last_result

            state = load_state(self.config)
            replied = state.setdefault("replied", {})
            sent_history = [
                int(item) for item in state.get("sent", []) if str(item).isdigit()
            ]
            now = int(time.time())
            sent_history = [item for item in sent_history if item > now - 3600]
            cooldown = max(60, int(policy.get("cooldown_seconds") or 600))
            max_per_hour = max(1, int(policy.get("max_per_hour") or 20))
            handled = 0

            for session in fetch_sessions(self.client, 30):
                if int(session.get("unread") or 0) <= 0:
                    continue
                talker = int(session.get("talker_id") or 0)
                if not talker:
                    continue
                messages = fetch_messages(self.client, talker, 12)
                incoming = [item for item in messages if not item.get("is_me")]
                if not incoming:
                    continue
                latest = incoming[-1]
                latest_ts = int(latest.get("timestamp") or 0)
                if latest_ts <= int(replied.get(str(talker), 0)):
                    continue
                if not self._match(session, latest.get("text") or "", settings):
                    continue
                if now - int(replied.get(f"sent:{talker}", 0)) < cooldown:
                    continue
                if len(sent_history) >= max_per_hour:
                    self.log("auto_reply_skip", "达到每小时回复上限", f"talker={talker}")
                    break
                try:
                    memory_map = state.setdefault("memory", {})
                    memory = memory_map.get(str(talker), []) if policy.get("memory_enabled", True) else []
                    reply = generate_reply(
                        messages,
                        settings,
                        memory=memory,
                        profile={"name": session.get("name") or ""},
                    )
                    send_message(self.client, talker, reply, self.config)
                except (AutoReplyError, BiliError) as exc:
                    self.log(
                        "auto_reply_error",
                        f"回复 {session.get('name') or talker} 失败",
                        str(exc),
                        {"talker_id": talker},
                    )
                    continue
                replied[str(talker)] = latest_ts
                replied[f"sent:{talker}"] = now
                sent_history.append(now)
                state["sent"] = sent_history[-500:]
                if policy.get("memory_enabled", True):
                    turns = max(1, min(30, int(policy.get("memory_turns") or 10)))
                    memory_map = state.setdefault("memory", {})
                    memory = memory_map.setdefault(str(talker), [])
                    memory.append(
                        {
                            "role": "user",
                            "text": latest.get("text") or "",
                            "ts": latest_ts,
                        }
                    )
                    memory.append(
                        {"role": "assistant", "text": reply, "ts": now}
                    )
                    del memory[: -(turns * 2)]
                    if len(memory_map) > 100:
                        for key in list(memory_map.keys())[:-100]:
                            memory_map.pop(key, None)
                save_state(self.config, state)
                handled += 1
                self.log(
                    "auto_reply",
                    f"已回复 {session.get('name') or talker}",
                    reply[:200],
                    {"talker_id": talker, "reply": reply},
                )
            self.last_result = {"handled": handled, "checked_at": now}
            return self.last_result
        finally:
            self._tick_lock.release()

    def suggest(self, talker_id: int, size: int = 10) -> dict:
        settings = load_settings(self.config)
        messages = fetch_messages(self.client, talker_id, size)
        state = load_state(self.config)
        memory = (state.get("memory") or {}).get(str(int(talker_id)), [])
        reply = generate_reply(messages, settings, memory=memory)
        return {"talker_id": int(talker_id), "reply": reply}
