"""Data shared by the Buckler adapter, analysis, AI and chart rendering."""

from dataclasses import dataclass, field, fields
from typing import Optional

from src.characters import display_name


@dataclass
class CharacterStat:
    name: str
    usage_count: int
    wins: int
    total: int
    rank: str
    league_points: int = 0

    @property
    def win_rate(self):
        return self.wins / max(self.total, 1)


@dataclass
class TechStats:
    games_played: int = 0
    corner_pressure_time: float = 0.0
    corner_pressured_time: float = 0.0
    throws_landed: float = 0.0
    throw_escapes: float = 0.0
    perfect_parries: float = 0.0
    drive_impacts: float = 0.0
    drive_impact_counters: float = 0.0
    drive_impacts_received: float = 0.0
    punish_counters: float = 0.0
    punished_received: float = 0.0
    super_arts: float = 0.0
    combos_max_damage: int = 0
    combos_avg_damage: float = 0.0
    drive_parry: float = 0.0
    drive_reversal: float = 0.0
    stuns: float = 0.0
    stuns_received: float = 0.0
    throw_drive_parry: float = 0.0
    received_throw_drive_parry: float = 0.0
    sa_lv1_rate: float = 0.0
    sa_lv2_rate: float = 0.0
    sa_lv3_rate: float = 0.0
    ca_rate: float = 0.0
    throws_received: Optional[float] = None
    ranked_games: int = 0
    casual_games: int = 0
    hub_games: int = 0
    room_games: int = 0
    missing: list = field(default_factory=list)

    def read(self, key):
        """Keep an observed zero distinct from an absent or unusable input."""
        return None if not self.games_played or key in self.missing else getattr(self, key)


@dataclass
class DriveUsage:
    drive_rush_cancel: float = 0
    overdrive: float = 0
    drive_reversal: float = 0
    raw_drive_rush: float = 0
    drive_parry: float = 0
    burnout_drain: float = 0  # historical name for gauge_rate_drive_impact
    other: float = 0

    def values(self):
        return {
            "取消绿冲": self.drive_rush_cancel,
            "裸绿冲": self.raw_drive_rush,
            "斗爆技(OD)": self.overdrive,
            "蓝防": self.drive_parry,
            "迸发消耗": self.burnout_drain,
            "斗气反击": self.drive_reversal,
            "其他": self.other,
        }

    @property
    def total(self):
        return sum(self.values().values())

    def percentages(self):
        total = self.total or 1
        return {key: n * 100 / total for key, n in self.values().items()}


@dataclass
class GameModeTime:
    total_play_time: int = 0
    ranked_time: int = 0
    casual_time: int = 0
    battle_hub_time: int = 0
    training_time: int = 0
    arcade_time: int = 0
    custom_room_time: int = 0
    world_tour_time: int = 0
    extreme_battle_time: int = 0
    other_time: int = 0

    def modes(self):
        return {
            "排位赛": self.ranked_time,
            "休闲赛": self.casual_time,
            "对战中心": self.battle_hub_time,
            "训练场": self.training_time,
            "街机模式": self.arcade_time,
            "自定义房间": self.custom_room_time,
            "环球游历": self.world_tour_time,
            "特殊对战": self.extreme_battle_time,
            "其他": self.other_time,
        }


@dataclass
class MatchupStat:
    opponent_char: str
    wins: int
    total: int
    mode: str = ""

    @property
    def win_rate(self):
        return self.wins / max(self.total, 1)


@dataclass
class RecentMatch:
    date: str
    opponent_name: str
    opponent_char: str
    player_char: str
    result: str
    mode: str
    rounds_won: int = 0
    rounds_lost: int = 0
    lp_change: int = 0


def _validate_cache_values(obj):
    """Validate typed rows before they reach numeric formatting and chart layout."""
    for item in fields(obj):
        value = getattr(obj, item.name)
        if item.type is str:
            if not isinstance(value, str) or len(value) > 256:
                raise ValueError("cache_text")
        elif item.type in (float, int, Optional[float]):
            if item.type == Optional[float] and value is None:
                continue
            low = -(10**9) if item.name == "lp_change" else 0
            high = 10**10 if item.name == "fetched_at" else 10**12
            if (
                type(value) not in (float, int)
                or not low <= value <= high
                or (item.type is int and type(value) is not int)
            ):
                raise ValueError("cache_number")
        elif item.type is bool and type(value) is not bool:
            raise ValueError("cache_flag")
        elif item.type is list and (not isinstance(value, list) or len(value) > 512):
            raise ValueError("cache_list")
    if hasattr(obj, "wins") and obj.wins > obj.total:
        raise ValueError("cache_record")
    return obj


@dataclass
class PlayerData:
    username: str = ""
    player_id: str = ""
    platform: str = ""
    game_time: GameModeTime = field(default_factory=GameModeTime)
    characters: list = field(default_factory=list)
    tech_stats: TechStats = field(default_factory=TechStats)
    drive_usage: DriveUsage = field(default_factory=DriveUsage)
    ranked_matchups: list = field(default_factory=list)
    casual_matchups: list = field(default_factory=list)
    battle_hub_matchups: list = field(default_factory=list)
    recent_matches: list = field(default_factory=list)
    fetched_at: float = 0.0
    note: str = ""
    rank_history: bool = False
    overall_matchups: list = field(default_factory=list)

    def opponents(self):
        """Use the overall table, or combine disjoint per-mode tables from older callers."""
        totals = {}
        source = (
            self.overall_matchups or self.ranked_matchups + self.casual_matchups + self.battle_hub_matchups
        )
        for row in source:
            if not row.total:
                continue
            name = row.opponent_char
            combined = totals.setdefault(name, MatchupStat(name, 0, 0, "overall"))
            combined.wins += row.wins
            combined.total += row.total
        return sorted(totals.values(), key=lambda item: -item.total)

    @classmethod
    def from_dict(cls, raw, sid):
        if not isinstance(raw, dict) or raw.get("player_id") != sid or not raw.get("username"):
            raise ValueError("cache_identity")
        data = dict(raw)
        for key, model in (
            ("game_time", GameModeTime),
            ("drive_usage", DriveUsage),
            ("tech_stats", TechStats),
        ):
            data[key] = _validate_cache_values(model(**data.get(key, {})))
        for key, model in (
            ("characters", CharacterStat),
            ("overall_matchups", MatchupStat),
            ("ranked_matchups", MatchupStat),
            ("casual_matchups", MatchupStat),
            ("battle_hub_matchups", MatchupStat),
            ("recent_matches", RecentMatch),
        ):
            rows = data.get(key, [])
            if not isinstance(rows, list) or len(rows) > 512:
                raise ValueError("cache_length")
            data[key] = [_validate_cache_values(model(**row)) for row in rows]
        # Translate only validated character fields. Player nicknames and the saved JSON stay intact.
        for char in data["characters"]:
            char.name = display_name(char.name)
        for key in ("overall_matchups", "ranked_matchups", "casual_matchups", "battle_hub_matchups"):
            for matchup in data[key]:
                matchup.opponent_char = display_name(matchup.opponent_char)
        for match in data["recent_matches"]:
            match.opponent_char = display_name(match.opponent_char)
            match.player_char = display_name(match.player_char)
        return _validate_cache_values(cls(**data))
