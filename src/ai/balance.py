"""Local, reviewed battle adjustments for the coach. No runtime HTTP access."""

import json
import re
from functools import lru_cache
from pathlib import Path

from src.characters import ANNOUNCED, PLAYABLE, ROSTER, mentions

_PATCH = re.compile(
    r"版本|这版|新版|当前版|改动|改了|调整|更新|平衡|加强|增强|削弱|削了|补丁|上修|下修|变动|"
    r"\b(?:buffs?|nerfs?|patch|update|balance)\b", re.I
)
_LIST = re.compile(r"角色(?:表|列表|名单|有谁|有哪些|有几|有多少)|(?:多少|几[位个]|哪些)(?:名|位|个)?角色|全角色|参战名单")
_SOURCE = Path(__file__).resolve().parents[2] / "data" / "sf6_battle_change.json"


@lru_cache(maxsize=1)
def load_changes():
    try:
        data = json.loads(_SOURCE.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", data["version"]):
            return {}
        if set(data["fighters"]) != {char.key for char in PLAYABLE}:
            return {}
        groups = [data["common"]]
        for char in PLAYABLE:
            item = data["fighters"][char.key]
            if item["zh"] != char.zh or item["slug"] != char.slug or not isinstance(item["summary"], str):
                return {}
            groups.append(item["changes"])
        if any(not isinstance(group, list) or not group for group in groups):
            return {}
        for group in groups:
            for change in group:
                if not all(isinstance(change[k], str) and change[k] for k in ("title", "note")):
                    return {}
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def patch_question(question):
    return bool(_PATCH.search(question))


def _details(changes):
    return [item["title"] + "　" + item["note"] for item in changes]


def context(question, names, budget=4800):
    """Include the requested fighters only, except for explicit roster or system questions."""
    patch = patch_question(question)
    roster = _LIST.search(question)
    explicit = mentions(question) if ANNOUNCED else ()
    future = [char for char in ANNOUNCED if char.key in explicit or roster]
    if not (patch or roster or future or names):
        return ""
    lines = [f"{c.zh}（{c.key}）已公布，在本次战斗版本中尚未参战。不可提供实战帧数或战绩。" for c in future]
    if roster:
        listed = "、".join(c.zh for c in PLAYABLE)
        lines.append(f"已参战 {len(PLAYABLE)} 名角色，包括{listed}。")
    if names:
        resolved = "、".join(f"{ROSTER[k].zh}（{k}）" for k in names)
        lines.append("问题对应的角色为" + resolved + "。用简中官方名回答，同一个角色的别名不要拆开。")
    data = load_changes()
    if not data:
        lines.append("本地官方调整资料缺失，不能确认本轮版本变化。")
    elif patch or roster:
        lines.insert(0, "【Capcom 战斗调整 " + data["version"] + "】以下为调整摘要，保留各项成立条件。")
        if patch:
            if not names or any(term in question for term in ("通用", "系统", "全局", "迸发", "招架", "后撤步")):
                lines.extend(_details(data["common"]))
            if names:
                for name in names:
                    item = data["fighters"][name]
                    lines.append("【" + item["zh"] + "】")
                    lines.extend(_details(item["changes"]))
            elif not future:
                lines.append("以下每人只列一个调整要点。")
                lines.extend(f"{v['zh']}　{v['summary']}" for v in data["fighters"].values())
    result = []
    used = 0
    for line in lines:
        if used + len(line) + bool(result) > budget:
            break
        result.append(line)
        used += len(line) + 1
    return "\n".join(result)
