"""Rank representation compatible with existing stored weekly scores."""

import re


def _lp_to_tier(lp):
    ranges = [
        (25000, "Master", "M"),
        (23800, "Diamond 5", "D5"),
        (22600, "Diamond 4", "D4"),
        (21400, "Diamond 3", "D3"),
        (20200, "Diamond 2", "D2"),
        (19000, "Diamond 1", "D1"),
        (17800, "Platinum 5", "P5"),
        (16600, "Platinum 4", "P4"),
        (15400, "Platinum 3", "P3"),
        (14200, "Platinum 2", "P2"),
        (13000, "Platinum 1", "P1"),
        (12200, "Gold 5", "G5"),
        (11400, "Gold 4", "G4"),
        (10600, "Gold 3", "G3"),
        (9800, "Gold 2", "G2"),
        (9000, "Gold 1", "G1"),
        (8200, "Silver 5", "S5"),
        (7400, "Silver 4", "S4"),
        (6600, "Silver 3", "S3"),
        (5800, "Silver 2", "S2"),
        (5000, "Silver 1", "S1"),
        (4600, "Bronze 5", "B5"),
        (4200, "Bronze 4", "B4"),
        (3800, "Bronze 3", "B3"),
        (3400, "Bronze 2", "B2"),
        (3000, "Bronze 1", "B1"),
        (2600, "Iron 5", "I5"),
        (2200, "Iron 4", "I4"),
        (1800, "Iron 3", "I3"),
        (1400, "Iron 2", "I2"),
        (1000, "Iron 1", "I1"),
        (800, "Rookie 5", "R5"),
        (600, "Rookie 4", "R4"),
        (400, "Rookie 3", "R3"),
        (200, "Rookie 2", "R2"),
        (0, "Rookie 1", "R1"),
    ]
    for t, n, s in ranges:
        if lp >= t:
            return n, s
    return "Unranked", "-"


def rank_values(rank):
    """Tuple comparison always places a rated Master above any LP rank."""
    m = re.search(r"([0-9]+)\s*(MR|LP)", rank or "")
    return (m[2] == "MR", int(m[1])) if m else (False, 0)


def rank_description(lp, mr):
    if mr > 0:
        return f"Master {mr}MR", mr * 100
    if lp > 0:
        return f"{_lp_to_tier(lp)[1]} {lp}LP", lp
    return "Unranked", 0


def character_key(character):
    return rank_values(character.rank), character.usage_count


def label_for(rank):
    master, value = rank_values(rank)
    if value == 0:
        return "未定级"
    return f"{value} MR" if master else f"{value} LP"


TIER = {
    "M": "大师",
    "D": "钻石",
    "P": "白金",
    "G": "黄金",
    "S": "白银",
    "B": "青铜",
    "I": "铁",
    "R": "新手",
}


def tier_name(tier):
    if not tier:
        return ""
    code = tier[0]
    return TIER.get(code, code) + (tier[1:] if code != "M" else "")


def rank_name(rank):
    """Chinese display label shared by both player views. Storage stays unit-based."""
    master, points = rank_values(rank)
    if not points:
        return "未定级"
    tier = "M" if master else _lp_to_tier(points)[1]
    return tier_name(tier) + "  " + label_for(rank)
