"""SF6 frame lookup using the offline Capcom snapshot and localized move index."""

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from src.ai import balance
from src.characters import CHARACTER_ALIASES, references


MOVE_HINTS_CN = {
    "升龙": ["shoryuken", "shoryu"],
    "波动": ["hadouken", "hadoken", "fireball"],
    "波掌": ["hashogeki"],
    "波掌击": ["hashogeki"],
    "旋风": ["tatsu", "tornado"],
    "龙尾": ["dragonlash kick"],
    "正蹬": ["kazekiri"],
    "迅雷": ["jinrai kick"],
    "急停": ["run stop", "stop"],
    "绿冲": ["drive rush", "rush"],
    "中段": ["overhead"],
    "投": ["throw", "grab"],
    "迸": ["drive impact"],
    "斗反": ["drive reversal", "reversal"],
    "蓝防": ["drive parry", "parry"],
    "确反": ["punish"],
    "剪刀脚": ["double knee press"],
    "螺旋打桩": ["screw piledriver"],
    "电钻": ["psycho crusher"],
    "天升脚": ["tensho kicks"],
    "百裂脚": ["hundred lightning kicks"],
    "老桑快车": ["siberian express"],
    "罗宋汤": ["borscht dynamite"],
}


STRENGTH_HINTS = {
    "轻": ("lp ", "lk "),
    "中": ("mp ", "mk "),
    "重": ("hp ", "hk "),
    "od": ("od ",),
}


@lru_cache(maxsize=1)
def load_frame_data() -> dict:
    path = Path(__file__).resolve().parents[2] / "data" / "sf6_frame_data.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


@lru_cache(maxsize=1)
def load_move_names_zh() -> dict:
    path = Path(__file__).resolve().parents[2] / "data" / "sf6_move_names_zh.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


_SIGNATURES = {
    "螺旋打桩": "Zangief",
    "罗宋汤": "Zangief",
    "剪刀脚": "M.Bison",
    "电钻": "M.Bison",
    "迅雷脚": "Ken",
    "迅雷腿": "Ken",
    "龙尾脚": "Ken",
    "龙尾腿": "Ken",
    "波掌击": "Ryu",
}


def _mapping(value):
    return value if isinstance(value, dict) else {}


@lru_cache(maxsize=1)
def _move_owners():
    # Retain ambiguous names so a shorter substring cannot override them.
    by_name = {}
    for character, moves in _mapping(load_move_names_zh()).items():
        if character not in CHARACTER_ALIASES:
            continue
        for move in _mapping(moves).values():
            label = _mapping(move).get("zh")
            if isinstance(label, str) and len(label) >= 3:
                label = unicodedata.normalize("NFKC", label).casefold()
                if not label.startswith(("站立", "蹲下", "跳跃", "垂直跳跃", "连打站立", "连打蹲下")):
                    by_name.setdefault(label, set()).add(character)
    return by_name


@lru_cache(maxsize=1)
def _embedded_names():
    singles = {alias for names in CHARACTER_ALIASES.values() for alias in names if len(alias) == 1}
    result = {alias: [] for alias in singles}
    for label in _move_owners():
        for pos, letter in enumerate(label):
            if letter in singles:
                result[letter].append((pos, label))
    return result


def _fighter_refs(query):
    # A fighter's short name may be part of a completely different fighter's move.
    # Ignore only that occurrence, so "隆怎么防幻醉舞" still selects Ryu.
    for start, end, key in references(query):
        if end - start == 1 and any(
            query.startswith(label, start - pos)
            for pos, label in _embedded_names().get(query[start], ())
            if start >= pos
        ):
            continue
        yield start, end, key


def find_characters(question: str):
    """Keep the order asked. Never infer a character from generic notation or a universal mechanic."""
    q = unicodedata.normalize("NFKC", question).lower()
    matches = list(dict.fromkeys(key for _, _, key in _fighter_refs(q)))
    if matches:
        return [key for key in matches if key in CHARACTER_ALIASES]
    inferred = {character for move, character in _SIGNATURES.items() if move in q}
    if not inferred and len(q) >= 3:
        by_name = _move_owners()
        names = [label for label in by_name if label in q]
        for label in names:
            if not any(label != other and label in other for other in names):
                inferred.update(by_name[label])
    return list(inferred) if len(inferred) == 1 else []


def _find_character(question: str) -> str:
    return next(iter(find_characters(question)), "")


def _notation(query):
    query = re.sub(r"\[([246])\]\s*(?=\d)", r"\1", query)
    commands = set(re.findall(r"(?<!\d)\d{1,6}(?:[lmh][pk]|pp?|kk?)(?![a-z])", query))
    for stance, strength, limb in re.findall(r"(蹲下?|下|站立?)([轻中重])([拳脚腿])", query):
        direction = "5" if stance.startswith("站") else "2"
        commands.add(
            direction + {"轻": "l", "中": "m", "重": "h"}[strength] + ("p" if limb == "拳" else "k")
        )
    return commands


def _format_move(name: str, move: dict, zh_name: str = "") -> str:
    commands = [move[k] for k in ("numCmd", "plnCmd") if move.get(k)]
    command_text = " / ".join(str(c) for c in commands) or "派生或特殊状态，未列独立输入"
    if move.get("condition"):
        command_text += " " + move["condition"]
    fields = []
    for key, label in (
        ("startup", "启动"), ("activeWindow", "有效帧区间"), ("active", "持续"),
        ("recovery", "恢复"), ("total", "总帧"), ("onHit", "命中"),
        ("onBlock", "防御"), ("dmg", "伤害"), ("cancel", "取消"), ("properties", "攻击属性"),
    ):
        if key not in move:
            continue
        value = str(move[key])
        if key == "recovery":
            value = value.replace(" frame(s) after landing", " 帧落地恢复")
            value = value.replace(" frames of recovery upon landing", " 帧落地恢复")
        elif key == "onHit" and value == "D":
            value = "击倒"
        fields.append(f"{label} {value}")
    if move.get("extraInfo"):
        fields.extend(move["extraInfo"])
    title = f"{zh_name} / {name}" if zh_name else name
    return f"[{title}] 指令 {command_text}，" + "，".join(fields)


def _variant(query, english, move):
    original = str(move.get("officialName", "")).lower()
    condition = str(move.get("condition", "")).lower()
    for applicable, terms in (
        ("charged" in original or "hold" in condition, ("蓄力", "长按", "hold", "charged")),
        ("jump" in condition or "aerial" in original, ("空中", "跳", "空版", "air", "jump")),
        (original.startswith("[chain combo]"), ("连锁", "风水", "chain combo")),
        ("rapid cancel" in original, ("连打", "rapid cancel")),
        ("denjin" in original, ("电刃", "炼气", "denjin")),
        ("psycho mine" in original, ("埋雷", "挂雷", "有雷", "psycho mine")),
        ("boosted" in original, ("强化", "boosted")),
        ("quick dash" in condition, ("奋迅", "跑", "quick dash")),
    ):
        if applicable:
            return 10 if any(term in query for term in terms) else -5
    if english.startswith("[") or "during " in condition or "after " in condition:
        return -3
    return 0


def _score_move(query, name, move, zh_name, commands):
    cmd = str(move.get("numCmd", "")).lower()
    english = name.lower()
    variant = _variant(query, english, move)
    if commands.intersection(cmd.split(" / ")):
        return 100 + variant
    if commands and cmd.split(" ", 1)[0] in commands:
        return 40
    official = unicodedata.normalize("NFKC", str(move.get("officialName", ""))).lower()
    score = 0
    if (english and english in query) or (official and official in query):
        score = 30
    elif zh_name and unicodedata.normalize("NFKC", zh_name).casefold() in query:
        score = 16
    elif official:
        base = re.sub(r"^(?:od |[lmh] |sa[123] |ca )+", "", official)
        if len(base) >= 4 and base in query:
            score = 12
    for hint, terms in MOVE_HINTS_CN.items():
        if hint in query and any(term in english for term in terms):
            score = max(score, 8)
    if "中段" in query and re.search(r"\bMid\b(?!-air)", str(move.get("properties", ""))):
        if "jump" not in official and "jump" not in str(move.get("condition", "")).lower():
            score = max(score, 8)
    if not score:
        return 0
    if any(hint in query and english.startswith(buttons) for hint, buttons in STRENGTH_HINTS.items()):
        score += 7
    if "电钻" in query and english.startswith(("od psycho", "hp psycho", "mp psycho", "lp psycho")):
        score += 4
    return max(score + variant, 1)


def _character_lines(query, character, record, budget):
    record = _mapping(record)
    moves = _mapping(_mapping(record.get("moves")).get("normal"))
    zh_map = _mapping(_mapping(load_move_names_zh()).get(character))
    changes = balance.load_changes()
    version = record.get("version")
    if not isinstance(version, str) or not version or (changes and changes["version"] != version):
        return ""
    commands = _notation(query)
    scored = []
    for name, move in moves.items():
        if not isinstance(move, dict) or not isinstance(name, str):
            continue
        zh_name = _mapping(zh_map.get(name)).get("zh", move.get("zh"))
        if not isinstance(zh_name, str):
            zh_name = ""
        score = _score_move(query, name, move, zh_name, commands)
        if score:
            scored.append((score, name, move, zh_name))
    lines = [f"【Capcom 官网帧表 {version}】角色：{character}"]
    if any(term in query for term in ("血量", "体力", "前冲", "后撤", "步速", "投距", "跳跃", "最快")):
        for field, source in (("stats", "官方帧表"), ("supplement", "FAT #76 补充资料，未按本次更新复核")):
            stats = _mapping(record.get(field))
            if stats:
                line = source + " " + "，".join(f"{key}={v}" for key, v in stats.items())
                if len("\n".join(lines + [line])) <= budget:
                    lines.append(line)
    size = len("\n".join(lines))
    scored.sort(key=lambda item: -item[0])
    for score, name, move, zh_name in scored[:12]:
        if scored[0][0] >= 100 and score < (scored[0][0] if len(commands) == 1 else 100):
            break
        line = _format_move(name, move, zh_name)
        if size + 1 + len(line) > budget:
            break
        lines.append(line)
        size += len(line) + 1
    return "\n".join(lines) if len(lines) > 1 else ""


def _per_fighter_queries(query, names):
    """Keep a shared move in 'Ken and Ryu 2MK', split 'Ken 2MK vs Ryu 5HP'."""
    if len(names) < 2:
        return {}
    refs = list(_fighter_refs(query))
    fragments = {}
    waiting = []
    for index, (_, end, key) in enumerate(refs):
        if key not in names:
            continue
        waiting.append(key)
        stop = refs[index + 1][0] if index + 1 < len(refs) else len(query)
        part = query[end:stop]
        if _notation(part):
            for fighter in waiting:
                fragments[fighter] = fragments.get(fighter, "") + " " + part
            waiting.clear()
    return fragments if len(fragments) > 1 else {}


def lookup_frame_data(question: str, max_chars: int = 12000) -> str:
    """Return complete rows only, dividing the budget across requested fighters."""
    names = find_characters(question)
    if not names or max_chars <= 0:
        return ""
    data = _mapping(load_frame_data())
    query = unicodedata.normalize("NFKC", question).casefold()
    queries = _per_fighter_queries(query, names)
    budget = (max_chars - len(names) + 1) // len(names)
    parts = [
        _character_lines(queries.get(name, query), name, data[name], budget)
        for name in names if name in data
    ]
    return "\n".join(part for part in parts if part)
