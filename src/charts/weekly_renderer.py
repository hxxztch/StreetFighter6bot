"""Paginated group standings. Never use a QQ number or OpenID as a fallback label."""

from src.buckler.ranks import tier_name
from src.charts.renderer import INK, LINE, MEDALS, MUTED, PAPER, RED, SHADE, TEAL, Page, render_page
from src.messaging import UserError

PAGE_SIZE = 50


def _delta(value, new="—", position=False):
    if value is None:
        return new, MUTED
    if not value:
        return "持平", MUTED
    label = (("升 " if value > 0 else "降 ") + str(abs(value))) if position else f"{value:+,}"
    return label, TEAL if value > 0 else RED


def _row(page, entry):
    i = entry["rank"]
    row = page.block(98, "#FFF8E0" if i == 1 else PAPER)
    if 1 <= i <= 3:
        row.slash(34, 22, 76, 54, MEDALS[i - 1], 15)
    row.text(80, 50, f"{i:02}", 38, INK if i <= 3 else MUTED, "italic", "center", 95)
    character = entry.get("character") or "暂无角色"
    left = row.portrait(147, 49, character, 86)
    row.text(left, 34, entry.get("nickname") or "未知玩家", 34, INK, "bold", width=464 - left)
    row.text(left, 74, character, 26, MUTED, width=464 - left)
    label = entry.get("rank_label") or "未定级"
    row.text(692, 34, label, 35, INK, "num" if entry.get("unit") else "bold", "right", 216)
    tier = entry.get("tier") or ""
    if tier:
        name = tier_name(tier)
        row.text(692, 74, name, 26, MUTED, "text", "right", 216)
    score, rank = entry.get("score_delta_display"), entry.get("rank_delta")
    score_text, color = _delta(score, "跨段" if entry.get("changed_unit") else "—")
    row.text(878, 50, score_text, 33, color, "num" if score else "bold", "right", 155)
    change, color = ("—", MUTED) if entry.get("partial") else _delta(rank, "新上榜", True)
    row.text(1035, 50, change, 28, color, "bold", "right", 142)
    row.rect(44, 96, 992, 2, LINE)


def weekly(week, entries, note, number):
    count = len(entries)
    pages = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
    if not 1 <= number <= pages:
        raise UserError(f"本周共有 {pages} 页，请使用 /weekly 页码 查看。")
    start = (number - 1) * PAGE_SIZE
    visible = entries[start : start + PAGE_SIZE]
    masters = sum(entry.get("tier") in ("M", "Master") for entry in entries)
    partial = any(entry.get("partial") for entry in entries)
    summary = f"已获取 {count} 人" if partial else f"{count} 人上榜"
    podium = tuple(entry.get("character") for entry in entries[:3])
    page = Page(2, week, "本群周榜", f"{summary}   ·   {masters} 位大师", fighters=podium)
    page.note(note)
    head = page.block(66, SHADE)
    head.text(80, 33, "名次", 27, MUTED, "bold", "center")
    head.text(147, 33, "玩家 / 角色", 27, MUTED, "bold")
    for x, name in ((692, "段位分"), (878, "分数变化"), (1035, "名次变化")):
        head.text(x, 33, name, 27, MUTED, "bold", "right")
    if not visible:
        page.empty("本周还没有可用排名")
    for entry in visible:
        _row(page, entry)
    if pages > 1:
        page.note(f"第 {number} / {pages} 页    ·    发送 /weekly {number % pages + 1} 查看下一页")
    foot = page.block(78, SHADE)
    explain = "数据未齐，暂不比较名次。" if partial else "与上次周榜相比，跨段时不计算分差。"
    foot.text(44, 39, "取每人近期最高段位角色。" + explain, 26, MUTED, width=992)
    page.footer(
        max((row.get("recorded_at") or 0 for row in entries), default=0), "Street Fighter 6   /   周榜快照"
    )
    return page


async def render_weekly(week_id, group_id, entries, note="", *, number=1, memory=False):
    return await render_page("weekly", weekly, week_id, entries, note, number, memory=memory)
