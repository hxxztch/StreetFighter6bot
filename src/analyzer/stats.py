"""Reusable dashboard metrics. A missing denominator is not a 0% win rate."""


def _fmt(sec):
    hours, minutes = divmod(int(sec) // 60, 60)
    return f"{hours}h{minutes:02d}m" if hours else f"{minutes}m"


def _pct(wins, total):
    return f"{wins / total:.1%}" if total else "—"


TECH = {
    "corner_pressure_time": "压角时间",
    "corner_pressured_time": "被压时间",
    "throws_landed": "投技成功",
    "throw_escapes": "拆投成功",
    "perfect_parries": "精准招架",
    "drive_impacts": "斗气迸发",
    "drive_impact_counters": "反迸",
    "drive_impacts_received": "被迸发",
    "punish_counters": "确反",
    "punished_received": "被确反",
}


def _matchups(matchups):
    return [
        {
            "opponent": m.opponent_char,
            "win_rate": _pct(m.wins, m.total),
            "record": f"{m.wins}/{m.total}",
            "total": m.total,
        }
        for m in matchups[:10]
    ]


def mode_name(name):
    lower = name.lower()
    if "rank" in lower:
        return "排位"
    if "casual" in lower:
        return "休闲"
    if "hub" in lower:
        return "对战中心"
    if "custom" in lower:
        return "自定义房"
    return name


def analyze(data):
    gt, ts, du = data.game_time, data.tech_stats, data.drive_usage
    raw = du.values()
    chars = [
        {
            "name": c.name,
            "usage_count": c.usage_count,
            "rank": c.rank,
            "win_rate": _pct(c.wins, c.total),
            "record": f"{c.wins}/{c.total}",
            "win_rate_raw": c.win_rate,
            "wins": c.wins,
            "total": c.total,
        }
        for c in data.characters
    ]
    wins = sum(c.wins for c in data.characters)
    total = sum(c.total for c in data.characters)
    recent = [m for m in data.recent_matches if m.result in ("win", "lose")][:30]
    rw = sum(m.result == "win" for m in recent)
    return {
        "username": data.username,
        "player_id": data.player_id,
        "platform": data.platform,
        "total_time": _fmt(gt.total_play_time),
        "mode_times": {k: _fmt(v) for k, v in gt.modes().items()},
        "characters": chars,
        "tech_stats_raw": {k: ts.read(k) for k in TECH},
        "tech_stats": {
            label: (f"{ts.read(key):.2f}" if ts.read(key) is not None else "—")
            for key, label in TECH.items()
        },
        "drive_usage": [
            {"label": k, "pct": round(v, 1), "raw": raw[k]}
            for k, v in sorted(du.percentages().items(), key=lambda item: -item[1])
            if du.total
        ],
        "overall_matchups": _matchups(data.opponents()),
        "ranked_matchups": _matchups(data.ranked_matchups),
        "casual_matchups": _matchups(data.casual_matchups),
        "battle_hub_matchups": _matchups(data.battle_hub_matchups),
        "recent_matches": [
            {
                "date": m.date,
                "result_icon": "O" if m.result == "win" else "X",
                "opponent": m.opponent_char,
                "player_char": m.player_char,
                "mode": mode_name(m.mode),
                "score": f"{m.rounds_won}-{m.rounds_lost}"
                + (f" ({m.lp_change:+d})" if m.lp_change else ""),
            }
            for m in recent[:15]
        ],
        "overall_wr": _pct(wins, total),
        "total_games": total,
        "total_wins": wins,
        "recent_wr": _pct(rw, len(recent)),
        "recent_record": f"{rw}W {len(recent) - rw}L" if recent else "—",
    }
