"""Player dashboard. Units and denominators stay visible even at chat preview size."""

from src.analyzer.stats import TECH, analyze, mode_name
from src.buckler.ranks import rank_name
from src.charts.renderer import (
    BLUE,
    FIRE,
    INK,
    LINE,
    MUTED,
    PAPER,
    RED,
    SHADE,
    TEAL,
    distribution,
    matchups,
    player_page,
    render_page,
)


def _time(sec):
    h, m = divmod(int(sec) // 60, 60)
    if h:
        return f"{h:,} 小时 {m:02} 分"
    return f"{m} 分" if m else ("不足 1 分" if sec else "—")


def _summary(page, stats, activity=0):
    block = page.block(166)
    total = stats["total_games"]
    # Activity counts and character win records can cover different sets of battles.
    reported = total or activity
    columns = [
        ("综合胜率", stats["overall_wr"] if total else "—"),
        ("统计场次" if activity and not total else "总场次", f"{reported:,}" if reported else "—"),
        ("总胜场", f"{stats['total_wins']:,}" if total else "—"),
        ("近期胜率", stats["recent_wr"]),
    ]
    for i, (label, value) in enumerate(columns):
        center = 51 + 245 * (i + 0.5)
        if i:
            block.rect(51 + 245 * i, 36, 2, 95, LINE)
        block.text(center, 45, label, 29, MUTED, "bold", "center")
        block.text(
            center,
            104,
            value,
            61,
            RED if not i else INK,
            "score" if value != "—" else "bold",
            "center",
            222,
        )


def _characters(page, data):
    rows = sorted(data.characters, key=lambda c: -c.usage_count)
    detail = "含历史最佳段位" if data.rank_history else "按使用场次排序"
    if len(rows) > 10:
        detail += "  ·  前 10"
    page.heading("常用角色", detail, FIRE)
    if not rows:
        page.empty("暂无角色数据")
        return
    head = page.block(57)
    head.text(44, 29, "角色", 26, MUTED)
    for x, label in [(519, "段位 / 分数"), (805, "胜场 / 总场次"), (1036, "胜率")]:
        head.text(x, 29, label, 26, MUTED, align="right")
    for i, c in enumerate(rows[:10]):
        row = page.block(76)
        left = row.portrait(44, 37, c.name, 70)
        row.text(left, 37, c.name, 33, INK, "bold", width=244 - left)
        rank = rank_name(c.rank)
        row.text(519, 37, rank, 29, INK, "bold", "right", 260)
        row.text(805, 37, f"{c.wins:,} / {c.total:,}" if c.total else "—", 30, MUTED, "num", "right", 265)
        if c.total:
            row.text(1036, 30, f"{c.win_rate:.1%}", 35, INK, "num", "right", 205)
            row.bar(853, 59, 183, 7, c.win_rate, RED)
        else:
            row.text(1036, 37, "—", 32, MUTED, align="right")
        if i < len(rows[:10]) - 1:
            row.rect(44, 74, 774, 1, LINE)
    page.block(16)


def _recent(page, data):
    recent = [m for m in data.recent_matches if m.result in ("win", "lose")][:30]
    won = sum(1 for m in recent if m.result == "win")
    record = f"近 {len(recent)} 场    {won} 胜  {len(recent) - won} 负   ·   最新在右" if recent else ""
    page.heading("近期对局", record, FIRE)
    if not recent:
        page.empty("暂无近期对局记录")
        return
    track = page.block(85)
    count = len(recent)
    step = min(64, 992 / count)
    for i, match in enumerate(reversed(recent)):
        win = match.result == "win"
        x = 1036 - step * (count - i)
        track.rect(x + 1, 20, step - 3, 49, TEAL if win else RED)
        track.text(x + step / 2, 45, "W" if win else "L", 25, PAPER, "score", "center")
    label = page.block(53, SHADE)
    for x, txt in [(44, "最新在上"), (290, "模式"), (505, "我方"), (708, "小局"), (921, "对手")]:
        label.text(x, 26, txt, 26, MUTED, "bold", "left" if x == 44 else "center")
    for m in recent[:5]:
        row = page.block(65)
        win = m.result == "win"
        row.text(44, 32, "胜" if win else "负", 32, TEAL if win else RED, "bold")
        row.text(95, 32, m.date.split(" ")[0], 26, MUTED, width=96)
        row.text(290, 32, mode_name(m.mode) or "—", 28, MUTED, "text", "center", 173)
        row.text(505, 32, m.player_char, 31, INK, "bold", "center", 200)
        row.text(
            708, 32, f"{m.rounds_won} : {m.rounds_lost}", 37, TEAL if win else RED, "num", "center", 133
        )
        row.text(921, 32, m.opponent_char, 31, INK, "bold", "center", 215)
        row.rect(44, 64, 992, 1, LINE)
    page.block(12)


def _modes(page, data):
    gt, ts = data.game_time, data.tech_stats
    page.heading("游玩时长", "总计  " + _time(gt.total_play_time), FIRE)
    counts = {
        "排位赛": ts.read("ranked_games"),
        "休闲赛": ts.read("casual_games"),
        "对战中心": ts.read("hub_games"),
        "自定义房间": ts.read("room_games"),
    }
    modes = sorted(gt.modes().items(), key=lambda pair: -pair[1])
    if not any(sec or counts.get(label) for label, sec in modes):
        page.empty("暂无分模式记录")
        return
    for label, sec in modes:
        if not sec and not counts.get(label):
            continue
        row = page.block(59)
        row.text(44, 30, label, 29, INK, "bold", width=172)
        row.bar(224, 24, 335, 12, sec / max(1, gt.total_play_time), BLUE)
        row.text(815, 30, _time(sec), 29, INK, "bold", "right", 238)
        if counts.get(label) is not None:
            row.text(1036, 30, f"{counts[label]:,} 场", 27, MUTED, "text", "right", 207)
    page.block(14)


def _tech(page, stats, ts):
    if not ts.games_played:
        return
    page.heading("场均技术", f"基于 {ts.games_played:,} 场  ·  时间单位为秒", FIRE)
    fields = list(TECH.items())
    for index in range(0, len(fields), 2):
        row = page.block(65)
        for col, (key, label) in enumerate(fields[index : index + 2]):
            x = 44 + col * 516
            val = stats["tech_stats_raw"][key]
            text = "—" if val is None else f"{val:.2f}" + (" s" if key.endswith("_time") else "")
            row.text(x, 32, label, 29, MUTED)
            row.text(x + 466, 32, text, 33, INK, "num", "right", 218)
        row.rect(539, 0, 2, 65, LINE)
    page.block(16)


def _opponents(data):
    return [
        {"name": row.opponent_char, "detail": f"{row.wins}/{row.total}", "rate": 100 * row.win_rate}
        for row in data.opponents()[:4]
    ]


def dashboard(data):
    main = max(data.characters, key=lambda ch: ch.usage_count, default=None)
    page = player_page(data, 0, "战绩总览", (main.name,) if main else ())
    stats = analyze(data)
    _summary(page, stats, data.tech_stats.games_played)
    if not stats["total_games"] and data.tech_stats.games_played:
        page.note("官网未提供角色胜负明细。统计场次来自对战记录，胜场与综合胜率暂缺。")
    elif stats["total_games"] and data.tech_stats.games_played not in (0, stats["total_games"]):
        page.note("胜率按角色对局统计，场均技术另按对战记录统计。")
    _characters(page, data)
    _recent(page, data)
    _modes(page, data)
    opponents = _opponents(data)
    if opponents:
        page.heading("常见对手", "胜场 / 总场次    ·    胜率", FIRE)
        matchups(page, opponents)
    _tech(page, stats, data.tech_stats)
    if stats["drive_usage"]:
        page.heading("斗气使用", "消耗占比", FIRE)
        distribution(page, stats["drive_usage"])
    page.footer(data.fetched_at)
    return page


async def render(data, output_filename=None, *, memory=False):
    return await render_page("dashboard", dashboard, data, name=output_filename, memory=memory)
