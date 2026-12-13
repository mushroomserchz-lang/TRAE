"""B 站 HTTP 客户端：Cookie 持久化、WBI 签名、限速与风控重试。"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import requests

from .config import Config
from .wbi import key_from_url, mixin_key, sign_params

API = "https://api.bilibili.com"
PASSPORT = "https://passport.bilibili.com"
VC_API = "https://api.vc.bilibili.com"
LIVE_API = "https://api.live.bilibili.com"

QR_STATE_TEXT = {
    0: "登录成功",
    86101: "二维码未扫描",
    86090: "已扫描，等待手机端确认",
    86038: "二维码已过期，请重新生成",
}


class BiliError(RuntimeError):
    """带 B 站业务码的异常。"""

    def __init__(self, code: int, message: str, data: Any = None):
        self.code = code
        self.message = message
        self.data = data
        super().__init__(f"[{code}] {message}")


class BiliClient:
    def __init__(self, config: Config):
        self.cfg = config
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": config.user_agent,
                "Referer": "https://www.bilibili.com/",
                "Origin": "https://www.bilibili.com",
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "zh-CN,zh;q=0.9",
            }
        )
        self._lock = threading.RLock()
        self._last_request = 0.0
        self._buvid_block_until = 0.0
        self._wbi_key_cache: str | None = None
        self._wbi_expire = 0.0
        self._nav_cache: dict | None = None
        self._nav_expire = 0.0
        self._view_cache: dict[str, tuple[float, dict]] = {}
        self._load_cookies()
        if not self._cookie("b_nut"):
            self._set_cookie("b_nut", str(int(time.time())))

    # ------------------------------------------------------------------ 基础
    def _cookie(self, name: str) -> str | None:
        """安全读取 Cookie，兼容同名 Cookie 存在于多个域的情况。"""
        try:
            return self.session.cookies.get(name)
        except requests.cookies.CookieConflictError:
            for cookie in self.session.cookies:
                if cookie.name == name:
                    return cookie.value
            return None

    def _set_cookie(self, name: str, value: str) -> None:
        if not value:
            return
        self.session.cookies.set(name, value, domain=".bilibili.com", path="/")

    def _load_cookies(self) -> None:
        path = self.cfg.cookie_file
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(data, dict):
            for name, value in data.items():
                if isinstance(name, str) and isinstance(value, str):
                    self._set_cookie(name, value)

    def _save_cookies(self) -> None:
        data = {
            cookie.name: cookie.value
            for cookie in self.session.cookies
            if "bilibili" in (cookie.domain or "")
        }
        path = self.cfg.cookie_file
        try:
            path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            path.chmod(0o600)
        except OSError:
            pass

    def _throttle(self) -> None:
        gap = self.cfg.min_interval - (time.monotonic() - self._last_request)
        if gap > 0:
            time.sleep(gap)
        self._last_request = time.monotonic()

    # ------------------------------------------------------------------ 设备指纹
    def _ensure_buvid(self, force: bool = False) -> None:
        if not force and self._cookie("buvid3"):
            return
        if not force and time.monotonic() < self._buvid_block_until:
            return
        self._throttle()
        try:
            resp = self.session.get(
                f"{API}/x/frontend/finger/spi",
                timeout=min(self.cfg.timeout, 10),
            )
            payload = resp.json()
            data = payload.get("data") or {}
            if data.get("b_3"):
                self._set_cookie("buvid3", data["b_3"])
                self._set_cookie("buvid4", data.get("b_4") or "")
                self._save_cookies()
        except (requests.RequestException, ValueError):
            self._buvid_block_until = time.monotonic() + 60
        finally:
            self._last_request = time.monotonic()

    # ------------------------------------------------------------------ 登录态
    def refresh_login(self) -> None:
        self._nav_cache = None
        self._nav_expire = 0.0

    def nav(self, force: bool = False) -> dict:
        """返回 nav 的 data；未登录时 code=-101 但 data 仍包含 WBI key。"""
        now = time.monotonic()
        if not force and self._nav_cache is not None and now < self._nav_expire:
            return self._nav_cache
        payload = self.request("GET", f"{API}/x/web-interface/nav", raw=True)
        data = payload.get("data") or {}
        self._nav_cache = data
        self._nav_expire = now + 60
        return data

    def is_logged_in(self) -> bool:
        try:
            return bool(self.nav().get("isLogin"))
        except BiliError:
            return False

    @property
    def csrf(self) -> str:
        token = self._cookie("bili_jct")
        if not token:
            raise BiliError(-101, "缺少 bili_jct，请先登录后再执行该操作")
        return token

    def _wbi_key(self) -> str:
        now = time.monotonic()
        if self._wbi_key_cache and now < self._wbi_expire:
            return self._wbi_key_cache
        nav = self.nav()
        wbi_img = nav.get("wbi_img") or {}
        img_url = wbi_img.get("img_url") or ""
        sub_url = wbi_img.get("sub_url") or ""
        if not img_url or not sub_url:
            raise BiliError(-412, "获取 WBI 签名密钥失败，请稍后重试")
        key = mixin_key(key_from_url(img_url), key_from_url(sub_url))
        self._wbi_key_cache = key
        self._wbi_expire = now + 6 * 3600
        return key

    # ------------------------------------------------------------------ 请求
    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict | None = None,
        data: dict | None = None,
        wbi: bool = False,
        need_login: bool = False,
        raw: bool = False,
        timeout: float | None = None,
        headers: dict | None = None,
    ) -> Any:
        if need_login and not self.is_logged_in():
            raise BiliError(
                -101,
                "账号未登录：请先调用 bili_login_qr 扫码，或 bili_import_cookie 导入 Cookie",
            )
        with self._lock:
            self._ensure_buvid()
            query = dict(params or {})
            if wbi:
                query = sign_params(query, self._wbi_key())
            attempts = 3
            last_error: Exception | None = None
            for attempt in range(attempts):
                self._throttle()
                try:
                    resp = self.session.request(
                        method,
                        url,
                        params=query or None,
                        data=data,
                        timeout=timeout or self.cfg.timeout,
                        headers=headers,
                    )
                except requests.RequestException as exc:
                    last_error = exc
                    if attempt < attempts - 1:
                        time.sleep(1.2 * (attempt + 1))
                        continue
                    raise BiliError(-1, f"网络请求失败：{exc}") from exc
                finally:
                    self._last_request = time.monotonic()

                if resp.status_code == 412:
                    # 换一个 buvid 再试，仍失败则明确提示风控
                    self._ensure_buvid(force=True)
                    if attempt < attempts - 1:
                        time.sleep(1.5 * (attempt + 1))
                        continue
                    raise BiliError(
                        412, "请求被 B 站风控拦截（HTTP 412），请降低频率或稍后重试"
                    )
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < attempts - 1:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                if resp.status_code >= 400:
                    raise BiliError(
                        resp.status_code, f"HTTP {resp.status_code}：{resp.text[:200]}"
                    )
                try:
                    payload = resp.json()
                except ValueError:
                    raise BiliError(-1, f"接口返回非 JSON：{resp.text[:200]}")
                if raw:
                    return payload
                code = payload.get("code", 0)
                if code != 0:
                    raise BiliError(
                        code,
                        payload.get("message") or payload.get("msg") or "接口返回错误",
                        payload.get("data"),
                    )
                return payload.get("data")
            raise BiliError(-1, f"请求失败：{last_error}")

    def get_bytes(self, url: str, *, params: dict | None = None) -> bytes:
        with self._lock:
            self._ensure_buvid()
            self._throttle()
            try:
                resp = self.session.get(
                    url, params=params, timeout=self.cfg.timeout
                )
            except requests.RequestException as exc:
                raise BiliError(-1, f"网络请求失败：{exc}") from exc
            finally:
                self._last_request = time.monotonic()
            if resp.status_code >= 400:
                raise BiliError(
                    resp.status_code, f"HTTP {resp.status_code}：{resp.text[:200]}"
                )
            return resp.content

    # ------------------------------------------------------------------ 视频
    def resolve_video(self, video: str) -> dict:
        text = (video or "").strip()
        if not text:
            raise BiliError(-2, "缺少视频 ID（支持 BV 号、av 号、完整链接或 b23.tv 短链）")
        if "b23.tv" in text:
            match = re.search(r"https?://b23\.tv/[0-9A-Za-z]+", text)
            if match:
                try:
                    resp = self.session.get(
                        match.group(0), allow_redirects=True, timeout=10
                    )
                    text = resp.url or text
                except requests.RequestException:
                    pass
        match = re.search(r"BV[0-9A-Za-z]{10}", text)
        if match:
            return {"bvid": match.group(0)}
        match = re.search(r"av(\d+)", text, re.IGNORECASE)
        if match:
            return {"aid": int(match.group(1))}
        if text.isdigit():
            return {"aid": int(text)}
        raise BiliError(-2, f"无法识别视频 ID：{video}")

    def video_view(self, video: str | dict, *, use_cache: bool = True) -> dict:
        ident = video if isinstance(video, dict) else self.resolve_video(video)
        key = json.dumps(ident, sort_keys=True)
        now = time.monotonic()
        if use_cache:
            cached = self._view_cache.get(key)
            if cached and now < cached[0]:
                return cached[1]
        data = self.request("GET", f"{API}/x/web-interface/view", params=ident)
        if not isinstance(data, dict) or not data.get("bvid"):
            raise BiliError(-404, "未获取到视频信息")
        if use_cache:
            self._view_cache[key] = (now + 120, data)
        return data

    def video_cid(self, video: str, page: int = 1) -> dict:
        view = self.video_view(video)
        pages = view.get("pages") or []
        if not pages:
            raise BiliError(-404, "该视频没有可用的分 P")
        index = max(1, min(int(page or 1), len(pages)))
        part = pages[index - 1]
        return {
            "bvid": view["bvid"],
            "aid": view["aid"],
            "cid": part["cid"],
            "page": index,
            "part": part.get("part") or "",
            "duration": part.get("duration") or view.get("duration"),
            "view": view,
        }

    # ------------------------------------------------------------------ 扫码登录
    def qr_generate(self) -> dict:
        payload = self.request(
            "GET", f"{PASSPORT}/x/passport-login/web/qrcode/generate", raw=True
        )
        if payload.get("code") != 0:
            raise BiliError(
                payload.get("code", -1), payload.get("message") or "生成二维码失败"
            )
        return payload.get("data") or {}

    def qr_poll(self, qrcode_key: str) -> dict:
        payload = self.request(
            "GET",
            f"{PASSPORT}/x/passport-login/web/qrcode/poll",
            params={"qrcode_key": qrcode_key},
            raw=True,
        )
        if payload.get("code") != 0:
            raise BiliError(
                payload.get("code", -1), payload.get("message") or "轮询登录状态失败"
            )
        data = payload.get("data") or {}
        state = data.get("code")
        result = {
            "state": state,
            "state_text": QR_STATE_TEXT.get(state, "未知状态"),
            "logged_in": state == 0,
        }
        if state == 0:
            login_url = data.get("url") or ""
            if login_url:
                self._apply_login_url(login_url)
            self._save_cookies()
            self.refresh_login()
            nav = self.nav(force=True)
            result.update(
                {
                    "mid": nav.get("mid"),
                    "name": nav.get("uname"),
                    "message": "登录成功，Cookie 已保存",
                }
            )
        return result

    def _apply_login_url(self, login_url: str) -> None:
        """扫码成功后，从回调 URL 的 query 里兜底提取 Cookie。"""
        try:
            query = parse_qs(urlparse(login_url).query)
        except ValueError:
            return
        for key in ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid"):
            values = query.get(key)
            if values:
                self._set_cookie(key, unquote(values[0]))

    def import_cookies(self, raw: str) -> dict:
        text = (raw or "").strip()
        if not text:
            raise BiliError(-2, "Cookie 不能为空")
        pairs: dict[str, str] = {}
        if "=" not in text:
            pairs["SESSDATA"] = unquote(text)
        else:
            for chunk in re.split(r"[;\n]", text):
                if "=" not in chunk:
                    continue
                name, value = chunk.split("=", 1)
                name = name.strip()
                if name.lower() in {"domain", "path", "expires", "max-age", "secure", "httponly"}:
                    continue
                if name:
                    pairs[name] = unquote(value.strip())
        if not pairs:
            raise BiliError(-2, "未能从输入中解析出 Cookie")
        for name, value in pairs.items():
            self._set_cookie(name, value)
        self._save_cookies()
        self.refresh_login()
        nav = self.nav(force=True)
        if not nav.get("isLogin"):
            self.logout()
            raise BiliError(-101, "Cookie 已写入，但登录校验失败（可能已过期）")
        return {"mid": nav.get("mid"), "name": nav.get("uname")}

    def logout(self) -> None:
        try:
            self.cfg.cookie_file.unlink()
        except OSError:
            pass
        self.session.cookies.clear()
        self._set_cookie("b_nut", str(int(time.time())))
        self.refresh_login()
        self._wbi_key_cache = None
        self._wbi_expire = 0.0
