"""登录与账号态相关工具。"""

from __future__ import annotations

import json
from typing import Any

from mcp.server.fastmcp import Image
from mcp.types import TextContent

from .client import BiliClient
from .config import Config


def _ascii_qr(data: str) -> str:
    try:
        import qrcode
    except ImportError:
        return ""
    qr = qrcode.QRCode(border=2)
    qr.add_data(data)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    lines = []
    for row in matrix:
        lines.append("".join("██" if cell else "  " for cell in row))
    return "\n".join(lines)


def _make_png(data: str, path) -> bool:
    try:
        import qrcode

        img = qrcode.make(data)
        img.save(path)
        return True
    except Exception:
        return False


def register(mcp, client: BiliClient, config: Config) -> None:
    @mcp.tool()
    def bili_auth_status() -> dict:
        """查看当前 B 站登录状态、账号信息与 Cookie 保存位置。

        首次使用建议先调用本工具；未登录时按返回的提示扫码。
        """
        nav = client.nav(force=True)
        if nav.get("isLogin"):
            return {
                "logged_in": True,
                "mid": nav.get("mid"),
                "name": nav.get("uname"),
                "level": (nav.get("level_info") or {}).get("current_level"),
                "coins": nav.get("money"),
                "vip": bool(nav.get("vipStatus")),
                "cookie_file": str(config.cookie_file),
                "write_enabled": config.allow_write,
            }
        return {
            "logged_in": False,
            "cookie_file": str(config.cookie_file),
            "write_enabled": config.allow_write,
            "hint": "调用 bili_login_qr 获取二维码，手机 B 站扫码后轮询 bili_login_qr_poll；也可以把浏览器 Cookie 用 bili_import_cookie 导入。",
        }

    @mcp.tool()
    def bili_login_qr(render_ascii: bool = False) -> Any:
        """生成 B 站网页扫码登录二维码（以图片形式返回，可直接扫描）。

        返回 qrcode_key；把二维码展示给用户，然后每 2~3 秒调用
        bili_login_qr_poll 直到 state=0。二维码约 3 分钟内有效。
        纯终端环境可传 render_ascii=true 获取字符画二维码。
        """
        data = client.qr_generate()
        url = data.get("url") or ""
        key = data.get("qrcode_key") or ""
        if not url or not key:
            raise RuntimeError("B 站未返回有效的二维码数据")
        png_path = config.qr_file
        png_ok = _make_png(url, png_path)
        result = {
            "qrcode_key": key,
            "qr_url": url,
            "png_path": str(png_path) if png_ok else None,
            "expires_in_seconds": 180,
            "next": f"请用 B 站手机客户端扫码，然后调用 bili_login_qr_poll(qrcode_key='{key}')",
        }
        if render_ascii:
            result["ascii_qr"] = _ascii_qr(url)
        if png_ok:
            return [
                Image(path=str(png_path)),
                TextContent(
                    type="text",
                    text=json.dumps(result, ensure_ascii=False, indent=2),
                ),
            ]
        return result

    @mcp.tool()
    def bili_login_qr_poll(qrcode_key: str) -> dict:
        """轮询扫码登录结果。

        返回 state：0=成功，86101=未扫码，86090=已扫码待确认，86038=已过期。
        成功后 Cookie 会自动保存到本地，后续工具无需再次登录。
        """
        return client.qr_poll(qrcode_key)

    @mcp.tool()
    def bili_import_cookie(cookie: str) -> dict:
        """导入浏览器 Cookie 完成登录（适合无法扫码的服务器环境）。

        参数 cookie 形如 "SESSDATA=xxx; bili_jct=xxx; DedeUserID=xxx"，
        也可以只传 SESSDATA 的值（但点赞/评论等写操作还需要 bili_jct）。
        """
        info = client.import_cookies(cookie)
        return {
            "logged_in": True,
            "mid": info.get("mid"),
            "name": info.get("name"),
            "message": "Cookie 已保存",
        }

    @mcp.tool()
    def bili_logout() -> dict:
        """清除本地保存的 B 站 Cookie，退出登录。"""
        client.logout()
        return {"logged_in": False, "message": "已清除本地登录态"}
