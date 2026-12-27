"""Comparison card for player habits, not a skill score."""

from src.analyzer.card_analyzer import analyze_card
from src.buckler.ranks import rank_name
from src.charts.renderer import (
    BLUE,
    FIRE,
    INK,
    MUTED,
    RED,
    SHADE,
    TEAL,
    distribution,
    font,
    matchups,
    player_page,
    render_page,
)


def _identity(page, stats, historical):
    row = page.block(137)
    rank = rank_name(stats["main_rank"])
    for x, label, value, limit in (
        (44, "代表角色", stats["main_char"], 245),
        (330, "历史最佳段位" if historical else "段位分", rank, 370),
        (750, "技术统计场次", f"{stats['games']:,} 场" if stats["games"] else "—", 288),
    ):
        row.text(x, 37, label, 27, MUTED)
        row.text(x, 91, value, 42, INK, "bold", width=limit)
    x = 44
    line = None
    for tag in stats["tags"]:
        width = round(font("bold", 27).getlength(tag) * 0.75) + 34
        if line is None or x + width > 1036:
            line = page.block(61)
            x = 44
        line.rect(x, 0, width, 49, "#E8F0FF")
        line.text(x + 16, 24, tag, 27, "#194DAF", "bold", width=width - 30)
        x += width + 14
    page.block(12)


def _metrics(page, title, items, accent):
    page.heading(title, "中间色带为经验参考区间", accent)
    head = page.block(59)
    head.text(44, 30, "指标", 26, MUTED)
    for x, label in ((413, "场均值"), (671, "参考区间"), (1034, "比较")):
        head.text(x, 30, label, 26, MUTED, align="right")
    head.text(825, 30, "相对位置", 26, MUTED, align="center")
    for idx, item in enumerate(items):
        row = page.block(59, SHADE if idx % 2 else None)
        name = item["label"].replace("迸发(DI)", "迸发 DI")
        row.text(44, 29, name, 30, INK, width=206)
        value = item["value"]
        label = "—" if value is None else f"{value:g}{item['unit']}"
        row.text(413, 29, label, 32, INK, "num", "right", 159)
        row.text(671, 29, item["ref"], 28, MUTED, "text", "right", 230)
        status = item["status"]
        color = {"偏高": RED, "偏低": BLUE, "正常": TEAL}.get(status, MUTED)
        row.rect(722, 25, 208, 9, "#CFD9E7")
        row.rect(790, 20, 70, 19, "#A8C5F3")
        if value is not None:
            ratio = (value - item["min"]) / (item["max"] - item["min"])
            mark = 790 + max(-0.93, min(1.93, ratio)) * 70
            row.rect(mark - 5, 14, 10, 31, color)
        row.text(1034, 29, status, 28, color, "bold", "right")
    page.block(13)


def _streaks(page, values):
    page.heading("连胜与连败", f"近 {values['sample']} 场  ·  其中排位 {values['ranked_sample']} 场")
    head = page.block(60)
    for x, label in ((44, "范围"), (320, "最长连胜"), (564, "最长连败"), (890, "最近走势")):
        head.text(x, 30, label, 26, MUTED, "text", "center" if x > 44 else "left")
    for scope, label in [("all", "全部"), ("ranked", "排位")]:
        row = page.block(66)
        row.text(44, 33, label, 30, INK, "bold")
        now = values[scope + "_cur"]
        for x, key, color in [(320, "_max_win", TEAL), (564, "_max_lose", RED)]:
            row.text(x, 33, values[scope + key] if now else "—", 35, color, "num", "center")
        win = values[scope + "_cur_type"] == "win"
        current = str(now) + (" 连胜" if win else " 连败") if now else "暂无"
        row.text(890, 33, current, 30, (TEAL if win else RED) if now else MUTED, "bold", "center")
    page.block(15)


def card(data, characters):
    stats = analyze_card(data, characters)
    opponent = stats["vs_list"][0]["name"] if stats["vs_list"] else None
    page = player_page(data, 1, "攻防分析", (stats["main_char"], opponent))
    _identity(page, stats, data.rank_history)
    if stats["games"]:
        _metrics(page, "进攻倾向", stats["offense_items"], FIRE)
        _metrics(page, "防守倾向", stats["defense_items"], BLUE)
        page.block(68, SHADE).text(
            44, 34, "区间来自经验值，高低表示与参考值的差异，不代表技术好坏。", 26, MUTED, width=990
        )
    else:
        page.empty("暂无技术统计，样本不足时不作攻防判断。")
    if stats["drive_items"]:
        page.heading("斗气使用", "消耗占比")
        distribution(page, stats["drive_items"])
    if stats["sa_items"]:
        page.heading("超必杀技", "SA 与 CA 分布")
        distribution(page, stats["sa_items"])
    if stats["streaks"]["all_cur"]:
        _streaks(page, stats["streaks"])
    if stats["vs_list"] or stats["low_sample"]:
        page.heading("常见对手", "至少 2 场   ·   胜场 / 场次   ·   胜率")
        matchups(page, stats["vs_list"])
        if stats["low_sample"]:
            page.block(63, SHADE).text(
                44, 32, "样本不足    " + "、".join(stats["low_sample"]), 26, MUTED, width=992
            )
    page.footer(data.fetched_at)
    return page


async def render_card(data, chars_list, *, memory=False):
    return await render_page("card", card, data, chars_list, memory=memory)
