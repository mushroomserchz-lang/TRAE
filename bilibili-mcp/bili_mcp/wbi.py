"""B 站 WBI 签名（2023 年起大部分 web 接口要求）。"""

from __future__ import annotations

import hashlib
import time
import urllib.parse

# 官方的字符重排表，用于从 img_key/sub_key 派生 mixin_key
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]


def key_from_url(url: str) -> str:
    """从 wbi_img 的 URL 中取出文件名（不含扩展名）。"""
    name = url.rsplit("/", 1)[-1]
    return name.split(".", 1)[0]


def mixin_key(img_key: str, sub_key: str) -> str:
    raw = img_key + sub_key
    return "".join(raw[i] for i in MIXIN_KEY_ENC_TAB)[:32]


def sign_params(params: dict, key: str, wts: int | None = None) -> dict:
    """返回带 wts / w_rid 的新参数字典。"""
    signed = {k: v for k, v in params.items() if v is not None}
    signed["wts"] = int(wts if wts is not None else time.time())
    # 过滤 value 中的特殊字符，且全部转成字符串
    cleaned = {
        k: "".join(ch for ch in str(v) if ch not in "!'()*")
        for k, v in signed.items()
    }
    query = urllib.parse.urlencode(sorted(cleaned.items()))
    cleaned["w_rid"] = hashlib.md5((query + key).encode("utf-8")).hexdigest()
    return cleaned
