"""Deterministic synthetic samples for rendering and protocol tests."""

from src.buckler.models import (
    CharacterStat,
    DriveUsage,
    GameModeTime,
    MatchupStat,
    PlayerData,
    RecentMatch,
    TechStats,
)
from src.leaderboard import build_leaderboard, snapshot_order


def player():
    return PlayerData(
        username="街角回旋",
        player_id="1000000001",
        platform="Steam",
        fetched_at=1784265300,
        game_time=GameModeTime(2726340, 1238400, 238800, 193380, 825660, 0, 178200, 51900),
        characters=[
            CharacterStat("春丽", 683, 405, 683, "Master 1628MR"),
            CharacterStat("嘉米", 340, 183, 340, "D4 22900LP"),
            CharacterStat("古烈", 168, 86, 168, "D1 19300LP"),
            CharacterStat("豪鬼", 54, 23, 54, "P2 14405LP"),
        ],
        tech_stats=TechStats(
            games_played=1245,
            ranked_games=863,
            casual_games=160,
            hub_games=147,
            room_games=75,
            corner_pressure_time=12.2,
            corner_pressured_time=8.3,
            throws_landed=3.5,
            throws_received=2.1,
            throw_escapes=0.4,
            perfect_parries=0.3,
            drive_impacts=0.6,
            drive_impact_counters=0.19,
            drive_impacts_received=0.3,
            punish_counters=0.24,
            punished_received=0.2,
            drive_parry=1.7,
            drive_reversal=0.04,
            stuns=0.08,
            stuns_received=0.02,
            throw_drive_parry=0.4,
            received_throw_drive_parry=0.07,
            sa_lv1_rate=0.30,
            sa_lv2_rate=0.22,
            sa_lv3_rate=0.34,
            ca_rate=0.14,
        ),
        drive_usage=DriveUsage(34.2, 24.4, 3.1, 18.9, 12.4, 5.8, 1.2),
        ranked_matchups=[
            MatchupStat(*r)
            for r in [
                ("肯", 42, 75),
                ("隆", 32, 60),
                ("桑吉尔夫", 19, 44),
                ("嘉米", 17, 34),
                ("豪鬼", 19, 32),
                ("金佰莉", 12, 21),
                ("莉莉", 0, 1),
            ]
        ],
        casual_matchups=[MatchupStat("肯", 9, 13), MatchupStat("朱莉", 12, 23)],
        battle_hub_matchups=[MatchupStat("隆", 6, 10)],
        recent_matches=[
            RecentMatch(
                "07-17",
                "对手",
                ["肯", "嘉米", "卢克", "隆", "豪鬼"][i % 5],
                "春丽" if i % 4 != 3 else "嘉米",
                "win" if win else "lose",
                "Ranked Match" if i % 4 != 3 else "Casual Match",
                2 if win else 1,
                i % 2 if win else 2,
            )
            for i, win in enumerate(
                [1, 1, 1, 0, 1, 0, 0, 1, 1, 0, 1, 0, 0, 0, 1, 0, 1, 1, 1, 1, 0, 0, 1, 1, 0, 1, 1, 0, 1, 0]
            )
        ],
    )


def board(count=12):
    names = [
        "三段蓄力",
        "落日飞车",
        "街角回旋",
        "HeatWave",
        "绝不乱跳",
        "喵喵出击",
        "荒野灯塔",
        "一只蓝熊",
        "练习两分钟",
        "热带夜",
        "春风得意",
        "大力出奇迹",
    ]
    chars = [
        "隆",
        "肯",
        "春丽",
        "朱莉",
        "舞",
        "布兰卡",
        "桑吉尔夫",
        "豪鬼",
        "古烈",
        "爱德",
        "嘉米",
        "玛丽莎",
    ]
    totals = [1834, 1706, 1628, 1577, 1502, 1420, 24852, 22965, 22137, 20808, 19542, 18900]
    current, previous = [], []
    for i in range(count):
        score = totals[i] if i < len(totals) else max(0, 18900 - 105 * (i - 11))
        unit = "MR" if i < 6 else "LP"
        row = {
            "qq_id": "user-%03d" % i,
            "nickname": names[i] if i < len(names) else "超长测试昵称名字" * 10,
            "sf6_id": str(1000000001 + i),
            "rank_label": f"{score} {unit}",
            "rank": i + 1,
            "character": chars[i % 12],
            "score": score * (100 if i < 6 else 1),
            "recorded_at": 1784265300,
        }
        current.append(row)
        if i in (6, 10):
            continue
        delta = [106, -36, 0, 52, -41, 0, 0, 388, 482, -160, 0, 240][i % 12]
        old = f"{score - delta} {unit}" if i != 5 else "24954 LP"
        previous.append(dict(row, rank_label=old))
    for index, row in enumerate(sorted(previous, key=snapshot_order), 1):
        row["rank"] = index
    return build_leaderboard(current, previous)
