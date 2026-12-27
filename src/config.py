"""Load the local project environment once. Importing this module has no disk side effects."""

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

from src.messaging import identifier

ROOT_DIR = Path(__file__).resolve().parents[1]


def _local_file():
    configured = os.getenv("SF6_ENV_FILE")
    if configured == "":
        return {}, False
    path = ROOT_DIR / (configured or ".env")
    try:
        if not path.is_file():
            return {}, configured is not None
        return dotenv_values(path, encoding="utf-8-sig", interpolate=False), False
    except (OSError, UnicodeError, ValueError):
        return {}, True


_file_values, _bad_env = _local_file()


def ensure_environment():
    if _bad_env:
        raise ValueError("无法读取环境文件，请检查 SF6_ENV_FILE 路径和 UTF-8 编码。")


def setting(name, default=""):
    """Read an explicit key without exporting project secrets into child environments."""
    value = os.environ.get(name, _file_values.get(name))
    return default if value is None else value


DATA_DIR = (ROOT_DIR / setting("SF6_DATA_DIR", "data")).resolve()
DATABASE_PATH = str(DATA_DIR / "sf6bot2.db")
CHART_OUTPUT_DIR = DATA_DIR / "charts"
CACHE_TTL = 3600
BUCKLER_BASE_URL = setting("BUCKLER_BASE_URL", "https://www.streetfighter.com/6/buckler").rstrip("/")


def cookie_path(value):
    """Accept legacy data/filename, bare filename and absolute paths."""
    path = Path(value.replace("\\", "/"))
    if path.is_absolute():
        return path
    if path.parts and path.parts[0].casefold() == "data":
        path = Path(*path.parts[1:])
    return DATA_DIR / path


BUCKLER_COOKIE_FILE = cookie_path(
    setting("SF6_COOKIE_PATH") or setting("BUCKLER_COOKIE_FILE") or "buckler_cookie.txt"
)
AI_API_KEY = setting("AI_API_KEY", "").strip()
AI_BASE_URL = setting("AI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
AI_MODEL = setting("AI_MODEL", "gpt-4o-mini")
AI_ENABLED = bool(AI_API_KEY)


def _ws_url(raw):
    try:
        if raw.startswith("["):
            urls = json.loads(raw)
            if not isinstance(urls, list) or len(urls) != 1 or not isinstance(urls[0], str):
                raise ValueError()
            raw = urls[0].strip()
        if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw):
            raise ValueError()
        parts = urlsplit(raw)
        local = parts.hostname in ("127.0.0.1", "localhost", "::1")
        if (
            not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
            or parts.port == 0
            or not (parts.scheme == "wss" or (local and parts.scheme == "ws"))
        ):
            raise ValueError()
    except (ValueError, TypeError):
        raise ValueError(
            "请为 ONEBOT_WS_URLS 指定一个本机 ws 或安全 wss 地址，不在地址中携带凭据。"
        ) from None
    return raw


@dataclass(frozen=True)
class Settings:
    transport: str
    app_id: str = field(default="", repr=False)
    secret: str = field(default="", repr=False)
    ws_url: str = field(default="", repr=False)
    token: str = field(default="", repr=False)
    expected_self: str = field(default="", repr=False)
    groups: frozenset = field(default_factory=frozenset, repr=False)
    full_messages: bool = False
    chat_history: str = "mentions"

    @classmethod
    def load(cls, transport=None):
        ensure_environment()
        app_id = setting("QQBOT_APP_ID", "").strip()
        secret = setting("QQBOT_APP_SECRET", "").strip()
        explicit = transport or setting("SF6_TRANSPORT", "").strip()
        kind = (explicit or "official").lower()
        raw_groups = setting("SF6_ALLOWED_GROUPS").strip()
        groups = frozenset(group.strip() for group in re.split("[,，]", raw_groups) if group.strip())
        if raw_groups and (
            not groups
            or any(not identifier(g) for g in groups)
            or (kind == "napcat" and any(not re.fullmatch("[1-9][0-9]{0,19}", g) for g in groups))
        ):
            raise ValueError("SF6_ALLOWED_GROUPS 应为当前入口可用的群标识，多个群使用逗号分隔。")
        history = setting("SF6_CHAT_HISTORY", "mentions")
        if history not in ("off", "mentions", "group"):
            raise ValueError("SF6_CHAT_HISTORY 可选 off、mentions 或 group。")
        if kind == "official":
            if not re.fullmatch("[0-9]+", app_id) or not secret:
                raise ValueError("官方模式需要 QQBOT_APP_ID 和 QQBOT_APP_SECRET。")
            return cls(
                kind,
                app_id=app_id,
                secret=secret,
                groups=groups,
                full_messages=setting("SF6_FULL_GROUP_MESSAGES") == "1",
                expected_self=setting("QQBOT_MEMBER_OPENID", "").strip(),
                chat_history=history,
            )
        if kind == "napcat":
            token = setting("ONEBOT_ACCESS_TOKEN", "").strip()
            if not re.fullmatch(r"[\x20-\x7E]+", token):
                raise ValueError("NapCat 模式需要 ONEBOT_ACCESS_TOKEN。")
            url = _ws_url(setting("ONEBOT_WS_URLS", "ws://127.0.0.1:3001").strip())
            return cls(
                kind,
                ws_url=url,
                token=token,
                groups=groups,
                expected_self=setting("ONEBOT_SELF_ID", "").strip(),
                chat_history=history,
            )
        raise ValueError("SF6_TRANSPORT 可选 official 或 napcat。")
