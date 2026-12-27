"""Offline SF6 artwork. Only names in the local roster can select a file."""

import csv
import hashlib
import logging
import unicodedata
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from src.messaging import UserError

ASSETS = Path(__file__).with_name("assets")
_LOG = logging.getLogger(__name__)
_NAVY = "#081126"
_PUNCTUATION = str.maketrans("", "", " .-_·")
_IMAGE_ERRORS = (OSError, ValueError, SyntaxError, Image.DecompressionBombError)

# Official page slug -> in-game names, including spellings used in older Buckler caches.
_NAMES = {
    "ryu": "隆",
    "luke": "卢克 盧克",
    "jamie": "杰米 傑米",
    "chunli": "春丽 春麗",
    "guile": "古烈 古列",
    "kimberly": "金佰莉 金伯莉",
    "juri": "朱莉 韩蛛俐 韓蛛俐 蛛俐",
    "ken": "肯",
    "blanka": "布兰卡 布蘭卡",
    "dhalsim": "达尔西姆 達爾西姆",
    "ehonda": "本田 埃德蒙本田 EdmondHonda Honda",
    "deejay": "迪杰 迪傑",
    "manon": "曼侬 曼儂",
    "marisa": "玛丽莎 瑪麗莎",
    "jp": "JP",
    "zangief": "桑吉尔夫 桑吉爾夫 桑吉夫",
    "lily": "莉莉",
    "cammy": "嘉米 卡米",
    "rashid": "拉希德",
    "aki": "阿鬼",
    "ed": "爱德 愛德 艾德",
    "gouki_akuma": "豪鬼 Akuma Gouki",
    "vega_mbison": "维加 维嘉 維加 維嘉 MBison Bison Vega",
    "terry": "特瑞 泰瑞",
    "mai": "舞 不知火舞 MaiShiranui",
    "elena": "艾琳娜 埃琳娜",
    "sagat": "沙加特 萨加特",
    "cviper": "深红毒蛇 深紅毒蛇 CrimsonViper",
    "alex": "阿里克斯 阿历克斯 亚历克斯 亞歷克斯",
    "ingrid": "英格丽德 英格麗德",
    "yasmine": "亚思敏 亚斯敏",
    "arjun": "阿俊",
    "tifa": "蒂法 蒂法洛克哈特 TifaLockhart",
}


def _key(value):
    return unicodedata.normalize("NFKC", value).casefold().translate(_PUNCTUATION)


_ALIASES = {_key(name): slug for slug, names in _NAMES.items() for name in (slug, *names.split())}


def fighter(name):
    return _ALIASES.get(_key(name)) if isinstance(name, str) and len(name) <= 64 else None


@lru_cache(maxsize=72)
def _unavailable(filename):
    _LOG.warning("chart_art_unavailable file=%s", filename)


@lru_cache(maxsize=2)
def _stage(path, size):
    base = Image.new("RGB", size, _NAVY)
    with Image.open(path) as src:
        if src.size != (1920, 1128):
            raise ValueError("stage size")
        layer = ImageOps.fit(src.convert("RGB"), size, Image.Resampling.LANCZOS)
    fade = Image.linear_gradient("L").transpose(Image.Transpose.ROTATE_90)
    fade = fade.point(lambda level: 34 + int(level * 0.65)).resize(size)
    return Image.composite(layer, base, fade)


@lru_cache(maxsize=12)
def _scaled(path, height, step=0):
    # Capcom's 575 px selection strips have a 340 px wide pane and a 235 px slant.
    with Image.open(path) as src:
        if step:
            if src.size != (575, 625):
                raise ValueError("portrait size")
            scale = (step - 6) / 340
            size = round(575 * scale), round(625 * scale)
            return src.convert("RGBA").resize(size, Image.Resampling.LANCZOS).crop((0, 0, size[0], height))
        if src.size not in ((800, 414), (800, 450)):
            raise ValueError("cover size")
        size = round(height * src.width / src.height), height
        return src.convert("RGB").resize(size, Image.Resampling.LANCZOS)


def _load(slug, height, step=0):
    path = ASSETS / "characters" / (slug + (".png" if step else ".jpg"))
    try:
        return _scaled(path, height, step)
    except _IMAGE_ERRORS:
        _unavailable(path.name)
        return None


@lru_cache(maxsize=96)
def _face(path, width):
    # Cut inside the slanted edges of the selection portrait, above the nameplate.
    with Image.open(path) as src:
        if src.size != (575, 625):
            raise ValueError("portrait size")
        head = src.crop((184, 10, 524, 286)).convert("RGBA")
    alpha = Image.new("L", head.size)
    ImageDraw.Draw(alpha).polygon([(59, 0), (339, 0), (279, 275), (0, 275)], fill=255)
    head.putalpha(alpha)
    return head.resize((width, round(width * head.height / head.width)), Image.Resampling.LANCZOS)


def portrait(name, width):
    slug = fighter(name)
    if not slug:
        return None
    path = ASSETS / "characters" / (slug + ".png")
    try:
        return _face(path, width)
    except _IMAGE_ERRORS:
        _unavailable(path.name)
        return None


def _seam(image, x, slope, color):
    draw = ImageDraw.Draw(image)
    for shift, width in ((-22, 4), (-12, 12)):
        left = x + shift
        draw.polygon(
            [(left + slope, 0), (left + slope + width, 0),
             (left + width, image.height), (left, image.height)], fill=color
        )


def banner(names, size, accent):
    """Return a private canvas and (source position, label center) for each real pane."""
    width, height = size
    try:
        image = _stage(ASSETS / "stage.jpg", size).copy()
    except _IMAGE_ERRORS:
        _unavailable("stage.jpg")
        image = Image.new("RGB", size, _NAVY)

    lineup = [(i, slug) for i, slug in enumerate(map(fighter, names)) if slug]
    if len(lineup) == 1 and lineup[0][0] == 0:
        shot = _load(lineup[0][1], height)
        if shot is not None:
            # Keep the original signature and proportions. Clip only the left margin.
            edge = width - shot.width
            slope = round(shot.width * 0.13)
            mask = Image.new("L", shot.size, 255)
            ImageDraw.Draw(mask).polygon([(0, 0), (slope, 0), (0, height)], fill=0)
            image.paste(shot, (edge, 0), mask)
            _seam(image, edge, slope, accent)
            return image, []

    # With no data show an unlabelled cast, never an invented player or podium.
    panes = lineup or list(enumerate(("ryu", "chunli", "ken")))
    step = round(width * 0.55 / max(2, len(panes)))
    start = round(width * 0.506)
    if len(panes) == 1:
        start += step // 2
    slope = round(height * 235 / 625)
    _seam(image, start - slope, slope, accent)
    seats = []
    for slot, (index, slug) in enumerate(panes):
        portrait = _load(slug, height, step)
        if portrait is None:
            continue
        top = start + step * slot
        x = top - round(portrait.width * 235 / 575)
        image.paste(portrait, (x, 0), portrait)
        if lineup:
            seats.append((index, round(top + step * 0.5 - slope * 0.87)))
    return image, seats


def check_assets():
    """Manual --check only. Detect swapped, incomplete or accidentally omitted artwork."""
    try:
        with (ASSETS / "SOURCES.csv").open(encoding="utf-8-sig") as f:
            expected = {row["path"]: row["sha256"] for row in csv.DictReader(f)}
    except (OSError, UnicodeError, KeyError, csv.Error):
        raise UserError("请检查角色图清单 assets/SOURCES.csv。") from None
    # The manifest cannot direct the checker to a path outside our own roster.
    files = [f"characters/{slug}.{ext}" for slug in _NAMES for ext in ("jpg", "png")]
    for name in ["stage.jpg", *files]:
        try:
            valid = hashlib.sha256((ASSETS / name).read_bytes()).hexdigest() == expected.get(name)
        except OSError:
            valid = False
        if not valid:
            raise UserError(f"角色图缺失或与官网原图不符，请检查 assets/{name}。")
