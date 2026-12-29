"""Buckler page projection. Ignore unknown fields and never persist raw server responses."""

import json
import math
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

from src.buckler.models import (
    CharacterStat,
    DriveUsage,
    GameModeTime,
    MatchupStat,
    PlayerData,
    RecentMatch,
    TechStats,
)
from src.buckler.ranks import character_key, rank_description, rank_values
from src.characters import CHAR_CN as CHAR_CN, display_name

_CST = timezone(timedelta(hours=8))


class _Next(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.active = False
        self.chunks = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("id") == "__NEXT_DATA__":
            self.active = True

    def handle_data(self, data):
        if self.active:
            self.chunks.append(data)

    def handle_endtag(self, tag):
        if tag == "script":
            self.active = False


def next_data(html):
    # A client-side navigation returns the page props directly. Reject unrelated
    # JSON (notably the public fighter card) before looking for embedded HTML.
    if html.lstrip("\ufeff \t\r\n").startswith("{"):
        result = json.loads(html.lstrip("\ufeff"))
        if result.get("__N_SSP") is True and isinstance(result.get("pageProps"), dict):
            return result
        return None
    parser = _Next()
    parser.feed(html)
    if not parser.chunks:
        return None
    result = json.loads("".join(parser.chunks))
    return result if isinstance(result, dict) else None


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _rows(value):
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _numeric(raw):
    return type(raw) in (float, int) and 0 <= raw <= 10**12 and math.isfinite(raw)


def _num(raw):
    return raw if _numeric(raw) else 0


def _character(value):
    name = str(value or "")[:48]
    return display_name(name)


def _any(item, prefix=""):
    return item.get(prefix + "character_id") == 253 or item.get(prefix + "character_name") in (
        "Any",
        "All",
        "总计",
    )


def _document_props(raw):
    raw = _mapping(raw)
    if "pageProps" in raw:
        if "props" in raw or raw.get("__N_SSP") is not True:
            return {}
        return _mapping(raw["pageProps"])
    return _mapping(_mapping(raw.get("props")).get("pageProps"))


def access_status(raw):
    """HTTP 200 can still be a sign-in, denial or rate-limit document."""
    common = _mapping(_document_props(raw).get("common"))
    code = common.get("statusCode")
    if code in (401, 403, 429):
        return code
    if _mapping(raw).get("page") in ("/profile/auth", "/auth/login", "/auth/loginep"):
        return 401
    # Older responses omit loginUser. Absence alone does not indicate a logged-out visitor.
    if common.get("loginUser", True) is None or common.get("loginUser") is False:
        return 401
    return None


def page_props(raw):
    props = _document_props(raw)
    common = _mapping(props.get("common"))
    if access_status(raw) or common.get("isError") or common.get("statusCode", 200) != 200:
        return {}
    return props


def player_id_text(value):
    """WebView2 can represent a JSON integer above Int32.MaxValue as an integral double."""
    if type(value) is float and 0 <= value < 10**10 and value.is_integer():
        return str(int(value))
    return str(value) if type(value) in (int, str) else ""


def profile_matches(raw, sid, *, allow_legacy=False):
    """Check every target ID. common.loginUser identifies the viewer, not the fighter."""
    props = page_props(raw)
    player = _mapping(_mapping(props.get("fighter_banner_info")).get("personal_info"))
    ids = (props.get("sid"), player.get("short_id"), _mapping(_mapping(raw).get("query")).get("sid"))
    present = [value for value in ids if value is not None]
    if not present:
        return allow_legacy and "props" in _mapping(raw)
    return all(player_id_text(value) == str(sid) for value in present)


def _times(play):
    modes = {
        1: "world_tour_time",
        2: "ranked_time",
        3: "casual_time",
        4: "custom_room_time",
        5: "battle_hub_time",
        7: "arcade_time",
        8: "training_time",
        9: "extreme_battle_time",
    }
    values = defaultdict(int)
    for item in _rows(_mapping(play.get("base_info")).get("content_play_time_list")):
        seconds = int(_num(item.get("play_time")))
        values[modes.get(item.get("content_type"), "other_time")] += seconds
        values["total_play_time"] += seconds
    return GameModeTime(**values)


def _record(item):
    """Discard incomplete records. A missing win count is not a loss."""
    total, wins = item.get("battle_count"), item.get("win_count")
    if type(total) is int and type(wins) is int and 0 <= wins <= total <= 10**12:
        return total, wins
    return 0, 0


def _characters(play, banner):
    by_name = {}
    for item in _rows(play.get("character_win_rates")):
        name = _character(item.get("character_name"))
        count, wins = _record(item)
        if name and not _any(item) and count:
            by_name[name] = CharacterStat(name, count, wins, count, "Unranked")
    for item in _rows(play.get("character_league_infos")):
        if item.get("is_played") and not _any(item):
            _add_rank(by_name, item.get("character_name"), item.get("league_info"))
    if banner.get("favorite_character_league_info"):
        _add_rank(
            by_name, banner.get("favorite_character_name"), banner.get("favorite_character_league_info")
        )
    return sorted(by_name.values(), key=character_key, reverse=True)


def _add_rank(by_name, name, league):
    name = _character(name)
    if not name or name == "总计":
        return
    info = _mapping(league)
    rank, score = rank_description(
        int(_num(info.get("league_point"))), int(_num(info.get("master_rating")))
    )
    char = by_name.setdefault(name, CharacterStat(name, 0, 0, 0, "Unranked"))
    if rank_values(rank) > rank_values(char.rank):
        char.rank, char.league_points = rank, score


def merge_season(data, past):
    """Keep current usage and wins. Only compare rank data for current characters."""
    old = {display_name(c.name): c for c in past.characters}
    for char in data.characters:
        prev = old.get(display_name(char.name))
        if prev and rank_values(prev.rank) > rank_values(char.rank):
            char.rank, char.league_points = prev.rank, prev.league_points
            data.rank_history = True
    data.characters.sort(key=character_key, reverse=True)


def _matchups(play):
    names = {
        r.get("character_id"): _character(r.get("character_name"))
        for r in _rows(play.get("character_league_infos"))
    }
    rows = _rows(play.get("character_win_rates_by_rival_character"))

    # Buckler includes both the Any roll-up and per-character rows on both axes.
    def details(row):
        return [it for it in _rows(row.get("rival_character_win_rates")) if not _any(it, "rival_")]

    any_row = next((r for r in rows if _any(r) and details(r)), None)
    aggregate = defaultdict(lambda: [0, 0])
    for group in [any_row] if any_row else rows:
        for item in details(group):
            name = _character(item.get("rival_character_name")) or names.get(item.get("rival_character_id"))
            total, wins = _record(item)
            if name and total:
                aggregate[name][0] += wins
                aggregate[name][1] += total
    return sorted(
        (MatchupStat(name, wins, total, "overall") for name, (wins, total) in aggregate.items()),
        key=lambda x: -x.total,
    )


def _tech(stats):
    keys = {
        "corner_pressure_time": "corner_time",
        "corner_pressured_time": "cornered_time",
        "throws_landed": "throw_count",
        "throw_escapes": "throw_tech",
        "perfect_parries": "just_parry",
        "drive_impacts": "drive_impact",
        "drive_impact_counters": "drive_impact_to_drive_impact",
        "drive_impacts_received": "received_drive_impact",
        "punish_counters": "punish_counter",
        "punished_received": "received_punish_counter",
        "drive_parry": "drive_parry",
        "drive_reversal": "drive_reversal",
        "stuns": "stun",
        "stuns_received": "received_stun",
        "throw_drive_parry": "throw_drive_parry",
        "received_throw_drive_parry": "received_throw_drive_parry",
        "sa_lv1_rate": "gauge_rate_sa_lv1",
        "sa_lv2_rate": "gauge_rate_sa_lv2",
        "sa_lv3_rate": "gauge_rate_sa_lv3",
        "ca_rate": "gauge_rate_ca",
    }
    count_fields = {
        "ranked_games": "rank_match_play_count",
        "casual_games": "casual_match_play_count",
        "hub_games": "battle_hub_match_play_count",
        "room_games": "custom_room_match_play_count",
    }
    counts = {kind: int(_num(stats.get(field))) for kind, field in count_fields.items()}
    inputs = {**keys, **count_fields}
    received = stats.get("received_throw_count")
    return TechStats(
        games_played=sum(counts.values()),
        **counts,
        throws_received=received if _numeric(received) else None,
        missing=[target for target, source in inputs.items() if not _numeric(stats.get(source))],
        **{target: _num(stats.get(source)) for target, source in keys.items()},
    )


def _drive(stats):
    fields = {
        "drive_rush_cancel": "rush_from_cancel",
        "overdrive": "arts",
        "drive_reversal": "reversal",
        "raw_drive_rush": "rush_from_parry",
        "drive_parry": "guard",
        "burnout_drain": "impact",
        "other": "other",
    }
    values = {name: stats.get("gauge_rate_drive_" + suffix) for name, suffix in fields.items()}
    # Normalizing just the available fields would inflate the reported percentages.
    return DriveUsage(**values) if all(_numeric(v) for v in values.values()) else DriveUsage()


def parse_profile(raw, sf6_id):
    props = page_props(raw)
    banner = _mapping(props.get("fighter_banner_info"))
    player = _mapping(banner.get("personal_info"))
    play = _mapping(props.get("play"))
    name = player.get("fighter_id")
    if not play or not isinstance(name, str) or not name.strip():
        return None
    if not profile_matches(raw, sf6_id, allow_legacy=True):
        return None
    stats = _mapping(play.get("battle_stats"))
    return PlayerData(
        username=name[:80],
        player_id=str(sf6_id),
        platform=str(player.get("platform_name") or "")[:40],
        game_time=_times(play),
        characters=_characters(play, banner),
        tech_stats=_tech(stats),
        drive_usage=_drive(stats),
        overall_matchups=_matchups(play),
        fetched_at=time.time(),
    )


def parse_match(row, sid):
    a, b = _mapping(row.get("player1_info")), _mapping(row.get("player2_info"))
    if player_id_text(_mapping(a.get("player")).get("short_id")) == sid:
        user, rival = a, b
    elif player_id_text(_mapping(b.get("player")).get("short_id")) == sid:
        user, rival = b, a
    else:
        return None

    def won(player):
        results = player.get("round_results")
        return results.count(1) if isinstance(results, list) else 0

    wins, losses = won(user), won(rival)
    if wins == losses:
        return None
    stamp = _num(row.get("uploaded_at"))
    date = datetime.fromtimestamp(stamp, _CST).strftime("%m/%d %H:%M") if 0 < stamp < 10**10 else ""
    return RecentMatch(
        date,
        str(_mapping(rival.get("player")).get("fighter_id") or "")[:80],
        _character(rival.get("character_name")) or "未知",
        _character(user.get("character_name")) or "未知",
        "win" if wins > losses else "lose",
        str(row.get("replay_battle_type_name") or "")[:40],
        wins,
        losses,
    )
