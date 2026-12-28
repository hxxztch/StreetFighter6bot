"""Single source for SF6 identities. Buckler IDs, localized names and artwork slugs differ."""

import re
import unicodedata
from functools import lru_cache
from typing import NamedTuple


class Character(NamedTuple):
    key: str
    zh: str
    slug: str
    ja: str = ""
    aliases: tuple = ()

    @property
    def buckler_id(self):
        return {"ehonda": "honda", "gouki_akuma": "gouki", "vega_mbison": "vega"}.get(
            self.slug, self.slug
        )

    def names(self):
        return tuple(dict.fromkeys((self.key, self.zh, self.slug, self.buckler_id, self.ja or self.zh, *self.aliases)))


# Official simplified Chinese display names in Buckler order. Retain old cache spellings on input.
PLAYABLE = (
    Character("Luke", "卢克", "luke", "ルーク", ("盧克",)),
    Character("Jamie", "杰米", "jamie", "ジェイミー", ("傑米", "杰咪", "醉拳")),
    Character("Manon", "曼侬", "manon", "マノン", ("曼儂", "曼农", "曼農")),
    Character("Kimberly", "金柏莉", "kimberly", "キンバリー", ("金佰莉", "金伯利", "金伯莉", "金柏利")),
    Character("Marisa", "玛丽莎", "marisa", "マリーザ", ("瑪麗莎", "玛莉莎", "马丽莎")),
    Character("Lily", "莉莉", "lily", "リリー"),
    Character("JP", "JP", "jp", "JP", ("J.P.",)),
    Character("Juri", "韩蛛俐", "juri", "ジュリ", ("韓蛛俐", "朱莉", "韩蛛莉", "韩朱莉", "蛛俐", "蛛莉", "Juri Han")),
    Character("Dee Jay", "迪 · 杰", "deejay", "ディージェイ", ("迪杰", "迪傑", "迪·杰", "迪·傑", "Dee-Jay", "DJ")),
    Character("Cammy", "嘉米", "cammy", "キャミィ", ("卡米", "嘉美", "Cammy White")),
    Character("Ryu", "隆", "ryu", "リュウ", ("白人",)),
    Character("E.Honda", "本田", "ehonda", "エドモンド本田", (
        "E. Honda", "Edmond Honda", "Honda", "埃德蒙本田", "埃德蒙 · 本田", "相扑", "相撲",
    )),
    Character("Blanka", "布兰卡", "blanka", "ブランカ", ("布蘭卡", "电人", "電人", "绿皮", "綠皮")),
    Character("Guile", "古烈", "guile", "ガイル", ("古列", "盖尔", "蓋爾", "大兵")),
    Character("Ken", "肯", "ken", "ケン", ("Ken Masters", "红人", "紅人")),
    Character("Chun-Li", "春丽", "chunli", "春麗", ("春麗", "Chun Li")),
    Character("Zangief", "桑吉尔夫", "zangief", "ザンギエフ", ("桑吉爾夫", "桑吉夫", "桑吉尔弗", "老桑", "大老桑")),
    Character("Dhalsim", "达尔西姆", "dhalsim", "ダルシム", ("達爾西姆", "达西姆", "瑜伽", "瑜珈")),
    Character("Rashid", "拉希德", "rashid", "ラシード", ("拉西德", "拉什德")),
    Character("A.K.I.", "阿鬼", "aki", "A.K.I.", ("A.K.I",)),
    Character("Ed", "爱德", "ed", "エド", ("愛德", "艾德")),
    Character("Akuma", "豪鬼", "gouki_akuma", "豪鬼", ("Gouki",)),
    Character("M.Bison", "维加", "vega_mbison", "ベガ", (
        "M. Bison", "Bison", "Vega", "维嘉", "維加", "維嘉", "拜森", "警察", "将军", "將軍",
    )),
    Character("Terry", "特瑞", "terry", "テリー", ("泰瑞", "Terry Bogard")),
    Character("Mai", "舞", "mai", "舞", ("不知火舞", "Mai Shiranui", "Shiranui Mai")),
    Character("Elena", "艾琳娜", "elena", "エレナ", ("埃琳娜", "艾莲娜", "艾蓮娜")),
    Character("Sagat", "沙加特", "sagat", "サガット", ("萨加特", "薩加特", "沙盖特", "泰拳王")),
    Character("C.Viper", "深红毒蛇", "cviper", "C.ヴァイパー", ("C. Viper", "深紅毒蛇", "Crimson Viper", "Viper", "毒蛇")),
    Character("Alex", "阿里克斯", "alex", "アレックス", ("阿历克斯", "亚历克斯", "亞歷克斯", "阿歷克斯", "艾利克斯")),
    Character("Ingrid", "英格丽德", "ingrid", "イングリッド", ("英格麗德", "英格莉德", "英格里德")),
    Character("Yasmine", "亚思敏", "yasmine", "ヤスミン", (
        "亞思敏", "亚斯敏", "亞斯敏", "亚丝敏", "亞絲敏", "雅思敏", "雅斯敏", "雅丝敏",
    )),
    Character("Arjun", "阿俊", "arjun", "アルジュン", ("阿琼", "阿瓊")),
)
# Appears on the character site before combat data is released.
ANNOUNCED = (Character("Tifa", "蒂法", "tifa", "ティファ", ("蒂法洛克哈特", "Tifa Lockhart")),)
ROSTER = {char.key: char for char in PLAYABLE + ANNOUNCED}

_SEPARATORS = re.compile(r"[\s._·・‧‐‑–-]+")


def _normalize(name):
    return _SEPARATORS.sub("", unicodedata.normalize("NFKC", name).casefold())


# Retain existing lower-case shortcuts for callers that import these mappings directly.
CHARACTER_ALIASES = {
    char.key: tuple(dict.fromkeys(
        variant for name in char.names() for variant in (name, name.casefold(), _normalize(name))
    ))
    for char in PLAYABLE
}
CHAR_CN = {
    variant: char.zh
    for char in PLAYABLE
    for name in CHARACTER_ALIASES[char.key]
    for variant in (name, name.upper())
}
CHAR_CN.update({"Any": "总计", "All": "总计"})


def _index():
    result = {}
    for char in ROSTER.values():
        for name in char.names():
            key = _normalize(name)
            if result.setdefault(key, char) != char:
                raise ValueError(f"ambiguous SF6 alias {name}")
    return result


_INDEX = _index()


def resolve(name):
    """Exact lookup for data fields only. Never turn an unknown value into an asset path."""
    if isinstance(name, str) and name and len(name) <= 64:
        return _INDEX.get(_normalize(name))
    return None


def display_name(name):
    char = resolve(name)
    if char:
        return char.zh
    return CHAR_CN.get(name, name) if isinstance(name, str) else name


# Avoid treating common words as fighter names in a sentence.
_CONTEXT_ONLY = frozenset(
    "大兵 毒蛇 警察 将军 將軍 瑜伽 瑜珈 相扑 相撲 白人 红人 紅人 醉拳 电人 電人 绿皮 綠皮 泰拳王 DJ".casefold().split()
)
_GAME_CONTEXT = re.compile(
    r"街霸|街头霸王|sf6|帧|角色|版本|对策|对局|被防|确反|连段|压制|起身|怎么打|打谁|削弱|加强|改动|调整|"
    r"投技|[轻中重](?:拳|腿|脚|版)|剪刀脚|升龙|电钻|螺旋|绿冲|对战|打法|起手|打康|被罚|[1-9]\d{0,5}(?:[lmh]?[pk]|pp|kk)|\b(?:od|sa[123])\b"
)
_SHORT = {
    "肯": r"(?<!不)肯(?!定|德基|尼亚|迪|求|干|吃苦)",
    "隆": r"(?<!兴)(?<!克)隆(?!重|起|冬|隆|鼻|胸|盛)",
    "舞": r"(?<![跳鼓歌街伴热劲挥飞])舞(?!台|蹈|会|曲|狮|龙|者|剧|动|姿|厅|步)",
}


@lru_cache(maxsize=1)
def _patterns():
    result = []
    for char in ROSTER.values():
        for alias in char.names():
            alias = alias.casefold()
            if alias.isascii():
                parts = _SEPARATORS.split(alias.strip("."))
                token = r"[\s._·・‧‐‑–-]*".join(map(re.escape, parts))
                # Allow Ken5HP, KenOD and KenSA3, never token, shoryuken or started.
                token = r"(?<![a-z])" + token + r"(?=od(?![a-z])|sa[123]|[^a-z]|$)"
            elif re.search(r"[ァ-ヴ]", alias):
                token = r"(?<![ァ-ヴー])" + re.escape(alias) + r"(?![ァ-ヴー])"
            elif _normalize(alias) in ("迪杰", "迪傑"):
                token = r"迪[\s.·・‧-]*[杰傑]"
            else:
                token = _SHORT.get(alias, re.escape(alias))
            result.append((char.key, re.compile(token), alias in _CONTEXT_ONLY))
    return tuple(result)


def references(q):
    """Yield non-overlapping references in an NFKC, case-folded question."""
    in_game = bool(_GAME_CONTEXT.search(q))
    found = []
    for key, pattern, contextual in _patterns():
        if contextual and not in_game and not pattern.fullmatch(q.strip()):
            continue
        for match in pattern.finditer(q):
            found.append((match.start(), -match.end(), key))
    end = 0
    for start, negative_end, key in sorted(found):
        if start >= end:
            end = -negative_end
            yield start, end, key


def mentions(text):
    """Deduplicate names in question order, accepting Japanese and international variants."""
    q = unicodedata.normalize("NFKC", text).casefold()
    return list(dict.fromkeys(key for _, _, key in references(q)))
