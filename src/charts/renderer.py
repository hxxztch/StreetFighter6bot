"""Shared, local-only renderer. All layout is in 1080-wide logical coordinates."""

import asyncio
import os
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import lru_cache
from io import BytesIO
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile

from PIL import Image, ImageDraw, ImageFont

from src.charts import artwork, output_path
from src.config import setting
from src.leaderboard import CST
from src.messaging import UserError

# A single worker bounds decoded-image memory and keeps all FreeType calls off the gateway.
_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sf6-charts")
W, HEADER = 1080, 288
INK, MUTED, LINE, SHADE = "#101C34", "#506079", "#DCE3EC", "#F0F4FA"
PAPER, RED, BLUE, TEAL = "#FFFFFF", "#CF3819", "#2255CB", "#007765"
FIRE, SKY, GOLD = "#FF6736", "#42E8FF", "#FFCE43"
COLORS = ("#2156CF", "#F25329", "#008778", "#7955CA", "#E9A322", "#CE4586", "#536680")
MEDALS = (GOLD, "#B8CBE2", "#F6AB74")


def px(v):
    return round(v * 4 / 3)


def _clean(value):
    return "".join(ch for ch in str(value)[:256] if unicodedata.category(ch)[0] != "C").strip()


@lru_cache(maxsize=1)
def _faces():
    custom = setting("SF6_FONT").strip()
    windows = Path(os.getenv("WINDIR", "C:/Windows")) / "Fonts"
    linux = Path("/usr/share/fonts")
    cjk = linux / "opentype/noto"
    mac = Path("/System/Library/Fonts/PingFang.ttc")
    common = [
        (windows / "msyh.ttc", 0),
        (cjk / "NotoSansCJK-Regular.ttc", 2),
        (linux / "truetype/wqy/wqy-zenhei.ttc", 0),
        (mac, 0),
    ]
    heavy = [(windows / "msyhbd.ttc", 0), (cjk / "NotoSansCJK-Bold.ttc", 2)]

    def first(options, fallback=None):
        return next(((p, i) for p, i in options if p.is_file()), fallback)

    regular = first([(Path(custom), 0)] if custom else common + heavy)
    if not regular:
        raise UserError("图片服务缺少中文字体，请配置 SF6_FONT。")
    bold = regular if custom else first(heavy, regular)
    latin = linux / "truetype/dejavu"
    return {
        "text": regular,
        "bold": bold,
        "score": first([(windows / "impact.ttf", 0), (latin / "DejaVuSansCondensed-Bold.ttf", 0)], bold),
        "italic": first([(windows / "seguibli.ttf", 0), (latin / "DejaVuSans-BoldOblique.ttf", 0)], bold),
        "num": first([(windows / "segoeuib.ttf", 0), (latin / "DejaVuSans-Bold.ttf", 0)], bold),
    }


@lru_cache(maxsize=64)
def font(style, size):
    path, index = _faces()[style]
    try:
        return ImageFont.truetype(str(path), px(size), index=index, layout_engine=ImageFont.Layout.BASIC)
    except (OSError, ValueError):
        raise UserError("图片服务无法加载字体，请检查 SF6_FONT。") from None


def check_assets():
    artwork.check_assets()
    for style in _faces():
        face = font(style, 30)
        if style in ("text", "bold") and bytes(face.getmask("街")) == bytes(face.getmask("霸")):
            raise UserError("所选字体不包含中文，请检查 SF6_FONT。")


def fit(value, style, size, width):
    text = _clean(value)
    face = font(style, size)
    if width:
        limit = px(width)
        while size > 27 and face.getlength(text) > limit:
            size = max(27, min(size - 1, int(size * limit / face.getlength(text))))
            face = font(style, size)
        if face.getlength(text) > limit:
            lo, hi = 0, len(text)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if face.getlength(text[:mid] + "…") <= limit:
                    lo = mid
                else:
                    hi = mid - 1
            text = text[:lo] + "…"
    return text, face


class Page:
    """Collect exact-sized rows first. Allocate just one canvas after the height is known."""

    def __init__(self, row, section, title, caption, *, fighters=()):
        self.ops = []
        self.portraits = []
        self.height = 0
        self.accent = (FIRE, SKY, GOLD)[row]
        head = self.block(HEADER)
        if row == 1 and fighters and not artwork.fighter(fighters[0]):
            fighters = ()
        self.banner, seats = artwork.banner(fighters, (px(W), px(HEADER)), self.accent)
        head.text(42, 55, "SF6", 48, self.accent, "italic")
        head.slash(150, 40, 6, 32, self.accent)
        head.text(176, 56, section, 31, PAPER, "bold", width=300)
        head.text(42, 142, title or "暂无昵称", 66, PAPER, "bold", width=395)
        head.text(45, 228, caption, 31, "#DAE4FA", "bold", width=360)
        for index, pos in seats:
            x = pos * 0.75
            if row == 2:
                head.slash(x - 47, 226, 75, 48, MEDALS[index], 18)
                head.text(x, 250, f"{index + 1:02}", 32, INK, "italic", "center")
            elif row == 1:
                head.slash(x - 141, 222, 264, 54, "#081126", 20)
                head.text(x - 113, 249, ("代表角色", "常见对手")[index], 25, SKY, "bold")
                head.text(x + 8, 249, fighters[index], 30, PAPER, "bold", width=112)

    def block(self, height, bg=None):
        layer = Block(self.ops, self.portraits, self.height)
        self.height += height
        if bg:
            layer.rect(0, 0, W, height, bg)
        return layer

    def heading(self, title, detail="", accent=BLUE):
        self.block(14, SHADE)
        block = self.block(86)
        block.slash(44, 27, 12, 33, accent)
        block.slash(62, 27, 6, 33, accent)
        block.text(88, 43, title, 37, INK, "bold", width=366)
        block.text(1036, 44, detail, 27, MUTED, width=560, align="right")
        block.rect(44, 84, 992, 2, LINE)

    def note(self, text):
        if text:
            block = self.block(64, "#FFF2DC")
            block.rect(0, 0, 9, 64, "#DE7A08")
            block.text(44, 32, text, 28, "#893A10", "bold", width=992)

    def empty(self, text):
        self.block(84).text(44, 42, text, 29, MUTED, width=992)

    def footer(self, stamp, caption="数据来自 Buckler"):
        foot = self.block(86, INK)
        foot.text(44, 43, caption, 26, "#E4EBF8", "bold", width=500)
        when = datetime.fromtimestamp(stamp, CST).strftime("%Y-%m-%d  %H:%M") if stamp else "暂无时间"
        foot.text(1036, 43, "数据时间  " + when, 26, "#D4DFF5", align="right", width=460)

    def paint(self):
        h = px(self.height)
        if h > 8192:
            raise UserError("图片过长，请减少单次展示的数据量。")
        image = Image.new("RGB", (px(W), h), PAPER)
        image.paste(self.banner, (0, 0))
        draw = ImageDraw.Draw(image)
        for op in self.ops:
            op(draw)
        for portrait, pos in self.portraits:
            image.paste(portrait, pos, portrait)
        return image


class Block:
    def __init__(self, ops, portraits, top):
        self.ops = ops
        self.portraits = portraits
        self.top = top

    def portrait(self, x, y, name, width):
        """Reserve room for a face only if we have a matching picture."""
        face = artwork.portrait(name, px(width))
        if face is None:
            return x
        self.portraits.append((face, (px(x), px(self.top + y) - face.height // 2)))
        return x + width + 10

    def text(self, x, y, value, size=30, color=INK, style="text", align="left", width=None):
        text, face = fit(value, style, size, width)
        if not text:
            return
        # Center on the font's cap height, not a particular glyph's descender.
        _, top, _, bottom = face.getbbox("国" if style in ("text", "bold") else "80")
        offset = {"left": 0, "center": 0.5, "right": 1}[align]
        pos = (round(px(x) - face.getlength(text) * offset), round(px(self.top + y) - (top + bottom) / 2))
        self.ops.append(lambda draw: draw.text(pos, text, font=face, fill=color))

    def rect(self, x, y, w, h, color):
        if w <= 0 or h <= 0:
            return
        box = (
            px(x),
            px(self.top + y),
            max(px(x), px(x + w) - 1),
            max(px(self.top + y), px(self.top + y + h) - 1),
        )
        self.ops.append(lambda draw: draw.rectangle(box, fill=color))

    def slash(self, x, y, w, h, color, slant=11):
        y += self.top
        points = [
            (px(a), px(b)) for a, b in ((x + slant, y), (x + w + slant, y), (x + w, y + h), (x, y + h))
        ]
        self.ops.append(lambda draw: draw.polygon(points, fill=color))

    def bar(self, x, y, w, h, fraction, color, track=LINE):
        self.rect(x, y, w, h, track)
        self.rect(x, y, min(1, max(0, fraction)) * w, h, color)


def player_page(data, row, title, fighters):
    caption = "CFN  " + data.player_id
    if data.platform:
        title += "  ·  " + data.platform
    page = Page(row, title, data.username, caption, fighters=fighters)
    page.note(data.note)
    return page


def distribution(page, items):
    if not items:
        page.empty("暂无使用记录")
        return
    n = min(4, len(items))
    total = sum(it["pct"] for it in items)
    block = page.block(78 + 53 * ((len(items) + n - 1) // n))
    x = 44
    for i, item in enumerate(items):
        delta = 992 * item["pct"] / max(1, total)
        block.rect(x, 20, delta - 2, 19, COLORS[i % len(COLORS)])
        x += delta
        col, row = i % n, i // n
        left = 44 + col * 1004 / n
        y = 82 + 53 * row
        label = item["label"].replace("斗爆技(OD)", "OD 技")
        block.rect(left, y - 9, 12, 18, COLORS[i % len(COLORS)])
        block.text(left + 23, y, label, 27, INK, width=116)
        text = "100%" if item["pct"] == 100 else f"{item['pct']:.1f}%"
        block.text(left + 1004 / n - 18, y, text, 27, INK, "num", align="right", width=93)


def matchups(page, items):
    if not items:
        page.empty("样本不足，暂无可比较的对手")
        return
    for item in items:
        block = page.block(63)
        left = block.portrait(44, 31, item["name"], 64)
        block.text(left, 31, item["name"], 30, INK, "bold", width=238 - left)
        block.bar(252, 25, 394, 13, item["rate"] / 100, BLUE if item["rate"] >= 50 else "#8395B4")
        block.rect(448, 20, 2, 23, INK)
        block.text(817, 31, item["detail"], 28, MUTED, "num", "right", 160)
        block.text(1036, 32, f"{item['rate']:.1f}%", 35, INK, "num", "right", 186)
    page.block(14)


def _save(page, feature, name, memory):
    if name is not None:
        # Also reject Windows drive names and alternate data streams when running on Unix.
        if (
            not isinstance(name, str)
            or PureWindowsPath(name).name != name
            or ":" in name
            or not name.lower().endswith(".png")
            or PureWindowsPath(name).is_reserved()
        ):
            raise ValueError("PNG filename required")
    with page.paint() as image:
        if memory:
            buf = BytesIO()
            image.save(buf, "PNG", compress_level=4)
            return buf.getvalue()
        folder = output_path.CHART_OUTPUT_DIR
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / name if name is not None else output_path.new_chart_path(feature)
        tmp = None
        try:
            with NamedTemporaryFile(dir=folder, suffix=".tmp", delete=False) as file:
                tmp = Path(file.name)
                image.save(file, "PNG", compress_level=4)
            os.replace(tmp, target)
        except BaseException:
            if name is None:
                target.unlink(missing_ok=True)
            raise
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)
        return target


async def render_page(feature, build, *args, name=None, memory=False):
    """In bot mode return PNG bytes, never touching a user's existing charts."""

    def job():
        return _save(build(*args), feature, name, memory)

    future = asyncio.get_running_loop().run_in_executor(_WORKER, job)
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        # A running native encoder cannot be cancelled. Reclaim only our own reservation.
        try:
            result = await asyncio.shield(future)
            if name is None and not memory:
                result.unlink(missing_ok=True)
        except Exception:
            pass
        raise
