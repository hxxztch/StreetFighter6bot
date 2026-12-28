"""Weekly ranking. Existing snapshots store LP directly and MR multiplied by 100."""

from datetime import datetime, timedelta, timezone

from src.buckler.ranks import _lp_to_tier, character_key, label_for, rank_values
from src.characters import display_name

CST = timezone(timedelta(hours=8))


def current_week_id():
    year, week, _ = datetime.now(CST).isocalendar()
    return f"{year}-W{week:02d}"


TIER_COLORS = {
    "R": "#7ec850",  # Rookie - green
    "I": "#6b8aa8",  # Iron - steel blue
    "B": "#c48a5c",  # Bronze
    "S": "#b8c4cc",  # Silver
    "G": "#f4c430",  # Gold
    "P": "#23c8c8",  # Platinum - cyan
    "D": "#b388ff",  # Diamond - purple
    "M": "#ff5a3d",  # Master - red-orange
}


def tier_color(rank_str):
    """Return SF6 rank tier color for a rank string like 'D3 22205LP' or 'Master 1469MR'"""
    if not rank_str:
        return "#8a8f9d"
    if rank_str.startswith("Master"):
        return TIER_COLORS["M"]
    tier = rank_str.split()[0][:1].upper() if rank_str.strip() else ""
    return TIER_COLORS.get(tier, "#8a8f9d")


def top_character(data):
    if not data or not data.characters:
        return None
    best = max(data.characters, key=character_key)
    mr, points = rank_values(best.rank)
    return {
        "name": display_name(best.name),
        "rank": best.rank,
        "label": label_for(best.rank),
        "score": points * (100 if mr else 1),
    }


def snapshot_order(entry):
    master, value = rank_values(entry.get("rank_label", ""))
    return -int(master), -value, str(entry["qq_id"])


def build_leaderboard(current_snapshot, prev_snapshot):
    previous = {e["qq_id"]: e for e in prev_snapshot}
    entries = []
    for rank, entry in enumerate(sorted(current_snapshot, key=snapshot_order), start=1):
        prev = previous.get(entry["qq_id"])
        if prev and prev.get("sf6_id") != entry.get("sf6_id"):
            prev = None
        label = entry.get("rank_label", "")
        mr, points = rank_values(label)
        unit = "MR" if mr else ("LP" if points else "")
        tier_full, tier = ("Master", "Master") if mr else (_lp_to_tier(points) if points else ("", ""))
        changed_unit = False
        score_delta = display_delta = None
        rank_delta = prev["rank"] - rank if prev else None
        if prev:
            then_mr, then_points = rank_values(prev.get("rank_label", ""))
            changed_unit = bool(points and then_points and mr != then_mr)
            if mr == then_mr and points and then_points:
                display_delta = points - then_points
                score_delta = display_delta * (100 if mr else 1)
        entries.append(
            {
                **entry,
                "character": display_name(entry.get("character", "")),
                "rank": rank,
                "unit": unit,
                "rank_delta": rank_delta,
                "tier": tier,
                "tier_full": tier_full,
                "tier_color": tier_color(tier),
                "changed_unit": changed_unit,
                "score_delta": score_delta,
                "score_delta_display": display_delta,
            }
        )
    return entries
