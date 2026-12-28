"""Local, explicit session validation for the existing Buckler HTTP client."""

import asyncio
import os
import re
import webbrowser
from dataclasses import dataclass
from pathlib import Path

from src.buckler.client import AccessDenied, ProfileUnavailable, TemporaryFailure, valid_player_id
from src.buckler.browser import ENABLED
from src.buckler.session import BUCKLER, verify_profile
from src.buckler.session_store import identity, write_header
from src.config import BUCKLER_COOKIE_FILE, ensure_environment
from src.messaging import UserError

_URL = BUCKLER + "/zh-hans/profile/auth"
_NAME = re.compile(r"[!#$%&'*+\-.^_\x60|~a-zA-Z0-9]+")
_VALUE = re.compile(r"[\x21-\x7e]*")


def open_official():
    """Pass only the fixed public URL to Windows. Never attach to a running browser."""
    if hasattr(os, "startfile"):
        os.startfile("microsoft-edge:" + _URL)
    elif not webbrowser.open_new_tab(_URL):
        raise OSError("browser_unavailable")


def normalize(value):
    """Accept one explicitly supplied Cookie header. Reject raw request/response text."""
    if not isinstance(value, str) or len(value) > 65536 or "\r" in value or "\n" in value:
        raise ValueError("invalid_header")
    value = value.strip(" ")
    if value[:7].lower() == "cookie:":
        value = value[7:].strip(" ")
    parts = value[:-1] if value.endswith(";") else value
    pairs = {}
    for part in parts.split(";"):
        key, sep, item = part.strip(" ").partition("=")
        if not sep or not _NAME.fullmatch(key) or key in pairs or not _VALUE.fullmatch(item):
            raise ValueError("invalid_pair")
        pairs[key] = item
    result = "; ".join(f"{name}={item}" for name, item in pairs.items())
    if not any(pairs.values()) or len(result) > 65536:
        raise ValueError("empty_header")
    return result


@dataclass(frozen=True)
class Outcome:
    ok: bool
    message: str


def _failed(message):
    return Outcome(False, message)


async def validate_and_save(sid, supplied, *, target=None, verify=verify_profile, cancelled=None,
                            browser_marker=None):
    """Test exactly one profile in memory. Do not include the header or URLs in results."""
    if not valid_player_id(sid):
        return _failed("请输入能查看战绩的十位玩家 ID。")
    # A custom target is isolated. It must never change the live browser selection.
    if target is None and browser_marker is None:
        browser_marker = ENABLED
    browser_version = identity(browser_marker) if browser_marker is not None else None
    target = BUCKLER_COOKIE_FILE if target is None else Path(target)
    try:
        ensure_environment()
        original = identity(target)
        if not supplied:
            if not original or original[1] > 65536:
                return _failed("没有可用的本机会话，请提供已授权的 Buckler Cookie。")
            supplied = target.read_text(encoding="utf-8-sig").strip()
        header = normalize(supplied)
    except (ValueError, UnicodeError):
        return _failed("请只填写一行 Cookie，格式为 名称=值。请勿填写密码或完整请求。")
    except OSError:
        return _failed("无法读取本机会话，请检查文件权限。")

    try:
        accepted = await asyncio.wait_for(verify(sid, header), timeout=16)
    except AccessDenied as exc:
        if "403" in str(exc):
            return _failed("官网拒绝了机器人的访问（403）。请暂停重试，原会话已保留。")
        if "跳转" in str(exc):
            return _failed("官网要求跳转，客户端已停止。请在官网确认资料可用。")
        return _failed("官网要求重新登录。请确认账号已在官网登录，并提供有效的 Cookie。")
    except ProfileUnavailable:
        return _failed("未能匹配玩家资料，请核对十位 ID 和资料访问权限。")
    except TemporaryFailure as exc:
        if "限流" in str(exc):
            return _failed("官网正在限流。请稍后再验证，原会话已保留。")
        return _failed("战绩服务暂时不可用，请稍后再验证。")
    except asyncio.TimeoutError:
        return _failed("官网验证超时，登录文件未更新。")
    except UserError:
        return _failed("未能读取有效的官方资料页，请确认官网和服务配置。")
    except Exception:
        return _failed("验证未完成，原会话已保留。")
    if cancelled is not None and cancelled.is_set():
        return _failed("已取消验证。")
    if accepted is not True:
        return _failed("没有核实玩家身份，登录文件未更新。")

    try:
        if browser_marker is not None and identity(browser_marker) != browser_version:
            return _failed("战绩会话在验证期间已切换，本次不会覆盖。")
        if not write_header(target, header, original):
            return _failed("会话在验证期间已更新，本次不会覆盖。")
        if browser_marker is not None and browser_version is not None:
            if identity(browser_marker) != browser_version:
                return _failed("文件已验证，专用窗口会话刚刚更新，已保留新选择。")
            browser_marker.unlink()
    except OSError:
        return _failed("官网验证通过，但无法保存。请检查登录文件的写入权限。")
    return Outcome(True, "已通过官网实时验证并保存。现在可以在 QQ 重新查询战绩。")
