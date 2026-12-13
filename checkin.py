#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TRAE CN 每日签到（领积分）。

接口（客户端逆向所得，仅用于个人自有账号的自动化）：
  POST https://api.trae.cn/trae/api/v2/ug/checkin_credits/status
  POST https://api.trae.cn/trae/api/v2/ug/checkin_credits/claim
鉴权：Authorization: Cloud-IDE-JWT <token>，设备头 x-device-id 决定
"本设备今日是否已签到"（did_checked_in），脚本使用固定设备号以保持稳定。

环境变量：
  TRAE_TOKEN      必填。浏览器抓包得到的 Cloud-IDE-JWT（可带前缀，也可只填 JWT）
  TRAE_DEVICE_ID  选填。15~19 位数字设备号；不填则由 token 哈希稳定派生
  TRAE_RETRIES    选填。网络错误/限流时的重试次数，默认 2
  TRAE_BASE       选填。接口基址，默认 https://api.trae.cn

退出码：0=已签到/签到成功；2=token 失效需更新；3=其他失败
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
TIMEOUT = 20


def _int_env(name, default):
    try:
        return max(0, int(os.environ.get(name, "") or default))
    except ValueError:
        return default


RETRIES = _int_env("TRAE_RETRIES", 2)
RETRY_WAIT = 30
# 9074=当前参与用户太多（限流）；9095=本设备今日已签到
RETRYABLE_CODES = {9074, 9095}
TOKEN_EXPIRED_CODES = {1001}


def log(message, level="info"):
    print(message, flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary:
        return
    try:
        with open(summary, "a", encoding="utf-8") as fp:
            if level == "error":
                fp.write("- 失败：%s\n" % message)
            else:
                fp.write("- %s\n" % message)
    except OSError:
        pass


def get_token():
    raw = (os.environ.get("TRAE_TOKEN") or "").strip()
    if not raw:
        log("缺少 TRAE_TOKEN 环境变量（GitHub Actions 中为 secrets.TRAE_TOKEN）", "error")
        return None
    if raw.lower().startswith("cloud-ide-jwt "):
        raw = raw[len("cloud-ide-jwt "):].strip()
    return raw or None


def get_device_id(token):
    given = (os.environ.get("TRAE_DEVICE_ID") or "").strip()
    if given:
        if not re.fullmatch(r"\d{15,19}", given):
            log("TRAE_DEVICE_ID 必须是 15~19 位数字，已忽略并使用自动派生值")
        else:
            return given
    # 由 token 稳定派生一个 15 位设备号：token 不变则设备号不变
    digest = hashlib.sha256(("trae-checkin:" + token).encode("utf-8")).hexdigest()
    number = int(digest[:16], 16) % 900_000_000_000_000
    return str(100_000_000_000_000 + number)


def post(path, token, device_id, body):
    payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(
        BASE + path,
        data=payload,
        method="POST",
        headers={
            "Authorization": "Cloud-IDE-JWT " + token,
            "Content-Type": "application/json",
            "x-device-id": device_id,
            "x-device-brand": "PC",
            "x-device-type": "PC",
            "x-os-version": "Windows 10",
            "x-app-version": "3.3.99",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Trae/3.3.99",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8", "replace")


def call(path, token, device_id):
    status, raw = post(path, token, device_id, {"req_source": 1})
    try:
        data = json.loads(raw)
    except ValueError:
        data = {}
    return status, data, raw.strip()[:500]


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
    if not token:
        return 2
    device_id = get_device_id(token)
    log("设备号：%s，接口：%s" % (device_id, BASE))

    status, data, raw = call(STATUS_PATH, token, device_id)
    if status in (401, 403) or code_of(data) in TOKEN_EXPIRED_CODES:
        log("登录态已失效（HTTP %s，code=%s），请在浏览器重新登录 trae.cn 后更新 TRAE_TOKEN"
            % (status, code_of(data)), "error")
        return 2
    if status != 200:
        log("查询签到状态失败：HTTP %s，响应 %s" % (status, raw), "error")
        return 3

    checked_in = find_flag(data, "checked_in")
    device_checked_in = find_flag(data, "did_checked_in")

    if checked_in is None:
        # 极少数版本 code=0 但字段结构变化，按已签到处理，避免重复领取
        log("签到状态响应无法解析出 checked_in：%s" % raw, "error")
        return 3

    if checked_in:
        log("今日已签到，无需重复领取（device_checked_in=%s）" % device_checked_in)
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
            log("签到成功：%s" % (brief(data) or raw))
            return 0
        if status in (401, 403) or code in TOKEN_EXPIRED_CODES:
            log("领取时登录态失效（HTTP %s，code=%s），请更新 TRAE_TOKEN" % (status, code), "error")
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
