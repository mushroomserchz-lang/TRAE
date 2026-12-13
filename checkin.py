#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TRAE CN 每日签到（领积分），可在 GitHub Actions 等云端定时运行。

鉴权两种方式，任选其一：
  1. TRAE_SESSION：网页登录后的 X-Cloudide-Session Cookie（约 14 天有效）。
     脚本先用它调 /cloudide/api/v3/common/GetUserToken 换出 JWT，再签到。
     适合没有电脑、只能从手机浏览器导出 Cookie 的情况。
  2. TRAE_TOKEN：直接给 Cloud-IDE-JWT（可带 "Cloud-IDE-JWT " 前缀）。

签到接口：
  POST https://api.trae.cn/trae/api/v2/ug/checkin_credits/status
  POST https://api.trae.cn/trae/api/v2/ug/checkin_credits/claim

其他环境变量：
  TRAE_DEVICE_ID  选填。15~19 位数字设备号；不填则稳定派生
  TRAE_RETRIES    选填。网络错误/限流时的重试次数，默认 2
  TRAE_BASE       选填。接口基址，默认 https://api.trae.cn

退出码：0=已签到/签到成功；2=登录态失效需重新导出；3=其他失败
"""

import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("TRAE_BASE", "https://api.trae.cn").rstrip("/")
STATUS_PATH = "/trae/api/v2/ug/checkin_credits/status"
CLAIM_PATH = "/trae/api/v2/ug/checkin_credits/claim"
TOKEN_PATH = "/cloudide/api/v3/common/GetUserToken"
TIMEOUT = 20
UA = "VSCode 1.107.1 (TRAE SOLO CN)"


def _int_env(name, default):
    try:
        return max(0, int(os.environ.get(name, "") or default))
    except ValueError:
        return default


RETRIES = _int_env("TRAE_RETRIES", 2)
RETRY_WAIT = 30
# 9074=当前参与用户太多（限流）；9095=本设备今日已签到
RETRYABLE_CODES = {9074}
TOKEN_EXPIRED_CODES = {1001}


def log(message, level="info"):
    print(message, flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary:
        return
    try:
        with open(summary, "a", encoding="utf-8") as fp:
            fp.write("- %s%s\n" % ("失败：" if level == "error" else "", message))
    except OSError:
        pass


def post(path, headers, body):
    payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(BASE + path, data=payload, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8", "replace")


def get_session():
    raw = (os.environ.get("TRAE_SESSION") or "").strip()
    if not raw:
        return None
    if raw.lower().startswith("x-cloudide-session=") or ";" in raw:
        return raw
    return "X-Cloudide-Session=" + raw


def get_token():
    raw = (os.environ.get("TRAE_TOKEN") or "").strip()
    if raw.lower().startswith("cloud-ide-jwt "):
        raw = raw[len("cloud-ide-jwt "):].strip()
    return raw or None


def exchange_token(session):
    status, text = post(TOKEN_PATH, {
        "Cookie": session,
        "Content-Type": "application/json",
        "Accept": "application/json, text/plain, */*",
        "Origin": "https://www.trae.cn",
        "Referer": "https://www.trae.cn/",
        "User-Agent": UA,
    }, {})
    try:
        data = json.loads(text)
    except ValueError:
        log("GetUserToken 返回非 JSON：HTTP %s，%s" % (status, text[:200]), "error")
        return None
    token = (data.get("Result") or {}).get("Token")
    if status != 200 or not token:
        message = (data.get("ResponseMetadata") or {}).get("Error") or data.get("message") or text[:200]
        log("网页会话换取 JWT 失败（HTTP %s）：%s" % (status, message), "error")
        return None
    return token


def get_device_id(seed):
    given = (os.environ.get("TRAE_DEVICE_ID") or "").strip()
    if given:
        if re.fullmatch(r"\d{15,19}", given):
            return given
        log("TRAE_DEVICE_ID 必须是 15~19 位数字，已忽略并使用自动派生值")
    digest = hashlib.sha256(("trae-checkin:" + seed).encode("utf-8")).hexdigest()
    return str(100_000_000_000_000 + int(digest[:16], 16) % 900_000_000_000_000)


def call(path, token, device_id):
    status, text = post(path, {
        "Authorization": "Cloud-IDE-JWT " + token,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-User-Region": "cn",
        "x-device-id": device_id,
        "x-device-brand": "PC",
        "x-device-type": "PC",
        "x-os-version": "Windows 10",
        "x-app-version": "3.3.99",
        "User-Agent": UA,
    }, {"req_source": 1})
    try:
        data = json.loads(text)
    except ValueError:
        data = {}
    return status, data, text.strip()[:300]


def find_flag(data, key):
    """在响应 JSON 中递归查找布尔字段（兼容 data 包裹等结构）。"""
    if isinstance(data, dict):
        value = data.get(key)
        if isinstance(value, bool):
            return value
        for item in data.values():
            found = find_flag(item, key)
            if found is not None:
                return found
    elif isinstance(data, list):
        for item in data:
            found = find_flag(item, key)
            if found is not None:
                return found
    return None


def code_of(data):
    for key in ("code", "err_code", "status_code"):
        value = data.get(key) if isinstance(data, dict) else None
        if isinstance(value, int):
            return value
    return None


def brief(data):
    if isinstance(data, dict):
        for key in ("message", "msg", "err_msg", "status_msg"):
            if isinstance(data.get(key), str) and data[key]:
                return data[key]
    return ""


def main():
    token = get_token()
    session = None
    if token:
        log("使用 TRAE_TOKEN 直接签到")
        seed = token
    else:
        session = get_session()
        if not session:
            log("缺少 TRAE_SESSION 或 TRAE_TOKEN 环境变量", "error")
            return 2
        log("使用 TRAE_SESSION 换取 JWT …")
        token = exchange_token(session)
        if not token:
            log("网页会话可能已过期：请在 trae.cn 重新登录并导出新的 X-Cloudide-Session", "error")
            return 2
        seed = session

    device_id = get_device_id(seed)
    log("设备号：%s，接口：%s" % (device_id, BASE))

    status, data, raw = call(STATUS_PATH, token, device_id)
    code = code_of(data)
    if status in (401, 403) or code in TOKEN_EXPIRED_CODES:
        log("登录态已失效（HTTP %s，code=%s），请更新 TRAE_SESSION / TRAE_TOKEN" % (status, code), "error")
        return 2
    if status != 200:
        log("查询签到状态失败：HTTP %s，响应 %s" % (status, raw), "error")
        return 3

    checked_in = find_flag(data, "checked_in")
    device_checked_in = find_flag(data, "did_checked_in")
    if checked_in is None:
        log("签到状态响应无法解析出 checked_in：%s" % raw, "error")
        return 3
    if data.get("enable") is False:
        log("该账号当前未开放签到活动（enable=false）")
        return 0
    if checked_in:
        suffix = "" if device_checked_in is None else "（device_checked_in=%s）" % device_checked_in
        log("今日已签到，无需重复领取%s" % suffix)
        return 0
    if device_checked_in:
        log("该设备号今日已领取过积分（did_checked_in=true），请更换 TRAE_DEVICE_ID", "error")
        return 3

    attempt = 0
    while True:
        attempt += 1
        status, data, raw = call(CLAIM_PATH, token, device_id)
        code = code_of(data)
        if status == 200 and (code is None or code == 0):
            credits = data.get("credits")
            extra = data.get("extra_credits")
            reward = ""
            if isinstance(credits, (int, float)):
                reward = "，获得 %s 积分" % credits
                if isinstance(extra, (int, float)) and extra:
                    reward += "（额外 %s）" % extra
            log("签到成功%s：%s" % (reward, brief(data) or raw))
            return 0
        if status in (401, 403) or code in TOKEN_EXPIRED_CODES:
            log("领取时登录态失效（HTTP %s，code=%s），请更新 TRAE_SESSION / TRAE_TOKEN" % (status, code), "error")
            return 2
        if (code in RETRYABLE_CODES or status >= 500) and attempt <= RETRIES:
            wait = RETRY_WAIT * attempt
            log("领取失败（HTTP %s，code=%s，%s），%ss 后第 %s 次重试"
                % (status, code, brief(data) or raw, wait, attempt))
            time.sleep(wait)
            continue
        log("签到失败：HTTP %s，code=%s，响应 %s" % (status, code, raw), "error")
        return 3


if __name__ == "__main__":
    try:
        sys.exit(main())
    except urllib.error.URLError as err:
        log("网络错误：%s" % err, "error")
        sys.exit(3)
