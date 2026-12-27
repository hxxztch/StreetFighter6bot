"""SF6 frame data lookup backed by the extracted FAT data bundle."""

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

CHARACTER_ALIASES = {
    "Ryu": ["ryu", "隆"],
    "Ken": ["ken", "肯"],
    "Chun-Li": ["chunli", "chun-li", "春丽"],
    "Guile": ["guile", "古烈", "盖尔"],
    "Cammy": ["cammy", "嘉米"],
    "Juri": ["juri", "朱莉"],
    "Jamie": ["jamie", "杰米"],
    "Manon": ["manon", "曼侬"],
    "Marisa": ["marisa", "玛丽莎"],
    "JP": ["jp"],
    "Zangief": ["zangief", "桑吉尔夫", "老桑"],
    "Luke": ["luke", "卢克"],
    "Blanka": ["blanka", "布兰卡"],
    "Dhalsim": ["dhalsim", "达尔西姆"],
    "E.Honda": ["ehonda", "e.honda", "本田"],
    "Dee Jay": ["deejay", "dee-jay", "迪杰"],
    "Kimberly": ["kimberly", "金佰莉", "金伯利"],
    "Lily": ["lily", "莉莉"],
    "Rashid": ["rashid", "拉希德"],
    "A.K.I.": ["aki", "a.k.i.", "阿鬼"],
    "Ed": ["ed", "爱德"],
    "Akuma": ["akuma", "豪鬼"],
    "M.Bison": ["mbison", "m.bison", "维嘉", "拜森"],
    "Terry": ["terry", "特瑞"],
    "Mai": ["mai", "舞"],
    "Elena": ["elena", "艾琳娜"],
    "Sagat": ["sagat", "沙加特"],
    "C.Viper": ["cviper", "c.viper", "viper", "深红毒蛇"],
    "Alex": ["alex", "阿历克斯", "亚历克斯"],
}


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


# Short Chinese character names also occur in ordinary speech.
_CJK_NAMES = {
    "肯": r"(?<!不)肯(?!定|德基|尼亚|迪)",
    "隆": r"隆(?!重|起|冬)",
    "舞": r"(?<!跳)舞(?!台|蹈|会|曲|狮)",
}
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


@lru_cache(maxsize=1)
def _names():
    result = {}
    for character, aliases in CHARACTER_ALIASES.items():
        patterns = []
        for alias in (character, *aliases):
            if alias.isascii():
                # Do not read Ed in "started", Ken in "token", or Ryu in "shoryuken".
                name = r"[\s.-]*".join(re.split(r"[\s.-]+", alias.lower().strip(".")))
                patterns.append(r"(?<![a-z])" + name + r"(?=od\b|[^a-z]|$)")
            else:
                patterns.append(_CJK_NAMES.get(alias, re.escape(alias)))
        result[character] = re.compile("|".join(dict.fromkeys(patterns)))
    return result


def _mapping(value):
    return value if isinstance(value, dict) else {}


@lru_cache(maxsize=1)
def _move_owners():
    # Retain ambiguous names so a shorter substring cannot override them.
    by_name = {}
    for character, moves in _mapping(load_move_names_zh()).items():
        for move in _mapping(moves).values():
            label = _mapping(move).get("zh")
            if isinstance(label, str) and len(label) >= 3:
                by_name.setdefault(label, set()).add(character)
    return by_name


def find_characters(question: str):
    """Keep the order asked. Never infer a character from generic notation or a universal mechanic."""
    q = unicodedata.normalize("NFKC", question).lower()
    matches = []
    for key, pattern in _names().items():
        found = pattern.search(q)
        if found:
            matches.append((found.start(), key))
    if matches:
        return [key for _, key in sorted(matches)]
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
    commands = set(re.findall(r"(?<!\d)\d{1,6}(?:[lmh][pk]|pp?|kk?)(?![a-z])", query))
    for stance, strength, limb in re.findall(r"(蹲下?|下|站立?)([轻中重])([拳脚腿])", query):
        direction = "5" if stance.startswith("站") else "2"
        commands.add(
            direction + {"轻": "l", "中": "m", "重": "h"}[strength] + ("p" if limb == "拳" else "k")
        )
    return commands


def _format_number(value) -> str:
    if isinstance(value, (int, float)):
        if isinstance(value, float) and value == int(value):
            return str(int(value))
        return str(value)
    return str(value)


def _format_move(name: str, move: dict, zh_name: str = "") -> str:
    commands = [move.get(k) for k in ("plnCmd", "numCmd", "ezCmd") if move.get(k)]
    command_text = " / ".join(_format_number(c) for c in commands) if commands else "无指令"

    fields = []
    for key, label in (
        ("startup", "启动"),
        ("active", "持续"),
        ("recovery", "恢复"),
        ("total", "总帧"),
        ("onHit", "命中"),
        ("onBlock", "防御"),
        ("onPC", "打康"),
        ("onPP", "完美招架"),
        ("dmg", "伤害"),
        ("atkLvl", "攻击等级"),
        ("moveType", "类型"),
    ):
        if key in move:
            fields.append(f"{label} {_format_number(move[key])}")

    title = f"{zh_name} / {name}" if zh_name else name
    line = f"[{title}] 指令 {command_text}，" + "，".join(fields)
    extra = move.get("extraInfo")
    if isinstance(extra, list) and extra:
        line += "，备注 " + "，".join(str(x) for x in extra)
    return line


def _score_move(query, name, move, zh_name, commands):
    # An exact numeric command must beat its appearance inside a longer command or target combo.
    cmd = str(move.get("numCmd", "")).lower()
    if cmd in commands:
        return 100
    if commands and cmd.split(" ", 1)[0] in commands:
        return 40
    english = name.lower()
    score = 0
    if (zh_name and zh_name in query) or (english and english in query):
        score = 12
    for hint, terms in MOVE_HINTS_CN.items():
        if hint in query and any(term in english for term in terms):
            score = max(score, 8)
    if "中段" in query and move.get("atkLvl") == "M" and not english.startswith(("air ", "jump ")):
        details = str(move.get("extraInfo", "")).lower()
        if "overhead" in details:
            score = max(score, 8)
    if not score:
        return 0
    if any(hint in query and english.startswith(buttons) for hint, buttons in STRENGTH_HINTS.items()):
        score += 6
    if "电钻" in query and english.startswith(("od psycho", "hp psycho", "mp psycho", "lp psycho")):
        score += 4
    return score


def _character_lines(query, character, record, budget):
    record = _mapping(record)
    moves = _mapping(_mapping(record.get("moves")).get("normal"))
    zh_map = _mapping(_mapping(load_move_names_zh()).get(character))
    commands = _notation(query)
    scored = []
    for name, move in moves.items():
        if not isinstance(move, dict) or not isinstance(name, str):
            continue
        zh_name = _mapping(zh_map.get(name)).get("zh")
        if not isinstance(zh_name, str):
            zh_name = ""
        score = _score_move(query, name, move, zh_name, commands)
        if score:
            scored.append((score, name, move, zh_name))
    header = f"【FAT帧数数据库】角色：{character}"
    lines = [header]
    if any(term in query for term in ("血量", "体力", "前冲", "后撤", "步速", "投距", "跳跃", "最快")):
        stats = _mapping(record.get("stats"))
        fields = (
            "health",
            "fDash",
            "bDash",
            "fWalk",
            "bWalk",
            "fJump",
            "bJump",
            "nJump",
            "throwRange",
            "fastestNormal",
        )
        line = "角色数据 " + "，".join(f"{k}={stats[k]}" for k in fields if k in stats)
        if len(header) + len(line) + 1 <= budget:
            lines.append(line)
    size = len("\n".join(lines))
    scored.sort(key=lambda item: (-item[0], item[1]))
    for score, name, move, zh_name in scored[:12]:
        if scored[0][0] == 100 and score < 100:
            break
        line = _format_move(name, move, zh_name)
        if size + 1 + len(line) > budget:
            break
        lines.append(line)
        size += len(line) + 1
    return "\n".join(lines) if len(lines) > 1 else ""


def lookup_frame_data(question: str, max_chars: int = 12000) -> str:
    """Return only relevant complete rows. Budget comparisons fairly across named characters."""
    names = find_characters(question)
    if not names or max_chars <= 0:
        return ""
    data = _mapping(load_frame_data())
    query = unicodedata.normalize("NFKC", question).lower()
    budget = (max_chars - len(names) + 1) // len(names)
    parts = [_character_lines(query, name, data[name], budget) for name in names if name in data]
    return "\n".join(part for part in parts if part)
