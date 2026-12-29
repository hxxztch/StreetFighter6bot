import asyncio
import json
import secrets
import time
import unittest
from dataclasses import asdict
from email.utils import formatdate
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from src import database
from src.analyzer.card_analyzer import analyze_card
from src.buckler import client
from src.buckler.models import PlayerData
from src.messaging import UserError

SID = "1000000001"


def rival(name, count, wins):
    return {
        "rival_character_name": name,
        "rival_character_id": 2 if name == "Ken" else 253,
        "win_count": wins,
        "battle_count": count,
    }


def profile(sid=SID):
    return {
        "query": {"sid": sid},
        "props": {
            "pageProps": {
                "fighter_banner_info": {
                    "personal_info": {"fighter_id": "回归样本", "short_id": int(sid), "platform_name": "PC"}
                },
                "play": {
                    "character_league_infos": [
                        {
                            "character_name": "Ryu",
                            "character_id": 1,
                            "is_played": True,
                            "league_info": {"master_rating": 1620},
                        },
                        {
                            "character_name": "Ken",
                            "character_id": 2,
                            "is_played": True,
                            "league_info": {"league_point": 21000},
                        },
                    ],
                    "character_win_rates": [
                        {"character_name": "Any", "character_id": 253, "battle_count": 10, "win_count": 6},
                        {"character_name": "Ryu", "character_id": 1, "battle_count": 6, "win_count": 5},
                        {"character_name": "Ken", "character_id": 2, "battle_count": 4, "win_count": 1},
                    ],
                    "character_win_rates_by_rival_character": [
                        {
                            "character_name": "Any",
                            "character_id": 253,
                            "rival_character_win_rates": [rival("Ken", 10, 6), rival("Any", 10, 6)],
                        },
                        {
                            "character_name": "Ryu",
                            "character_id": 1,
                            "rival_character_win_rates": [rival("Ken", 6, 5)],
                        },
                        {
                            "character_name": "Ken",
                            "character_id": 2,
                            "rival_character_win_rates": [rival("Ken", 4, 1)],
                        },
                    ],
                    "battle_stats": {
                        "rank_match_play_count": 10,
                        "custom_room_match_play_count": 3,
                        "received_throw_count": 1.3,
                        "throw_count": 2.6,
                        "throw_tech": 0.3,
                        "gauge_rate_drive_guard": 0.453,
                    },
                    "base_info": {
                        "content_play_time_list": [
                            {"content_type": k, "play_time": 60 * k} for k in range(1, 11)
                        ]
                    },
                },
            }
        },
    }


def log_entry(index, p1=SID):
    return {
        "replay_id": str(index),
        "replay_battle_type_name": "Ranked Match",
        "uploaded_at": 1700000000 + index,
        "player1_info": {
            "player": {"short_id": p1, "fighter_id": "A"},
            "character_name": "Ryu",
            "round_results": [1, 0, 1],
        },
        "player2_info": {
            "player": {"short_id": "1000000002", "fighter_id": "B"},
            "character_name": "Ken",
            "round_results": [0, 1, 0],
        },
    }


def page(raw):
    return (
        '<html><script type="application/json" nonce="n" id="__NEXT_DATA__">'
        + json.dumps(raw)
        + "</script></html>"
    )


class Parse(unittest.TestCase):
    def test_C040_no_double_counting_any(self):
        data = client._parse(profile(), SID)
        self.assertEqual(len(data.overall_matchups), 1)
        self.assertEqual((data.overall_matchups[0].wins, data.overall_matchups[0].total), (6, 10))
        self.assertEqual(sum(c.total for c in data.characters), 10)

    def test_C041_modes_follow_buckler_categories(self):
        gt = client._parse(profile(), SID).game_time
        self.assertEqual(
            (
                gt.world_tour_time,
                gt.ranked_time,
                gt.casual_time,
                gt.custom_room_time,
                gt.battle_hub_time,
                gt.arcade_time,
                gt.training_time,
                gt.extreme_battle_time,
            ),
            (60, 120, 180, 240, 300, 420, 480, 540),
        )
        self.assertEqual(gt.other_time, 960)
        self.assertEqual(gt.total_play_time, 3300)

    def test_C042_real_throw_stat_and_tech_count(self):
        data = client._parse(profile(), SID)
        card = analyze_card(data, data.characters)
        self.assertEqual(card["games"], 13)
        self.assertAlmostEqual(next(x for x in card["defense_items"] if x["key"] == "thrown")["value"], 1.3)

    def test_C043_cache_round_trip_checks_identity(self):
        data = client._parse(profile(), SID)
        self.assertTrue(hasattr(PlayerData, "from_dict"), "Structured cache decoding not implemented")
        self.assertEqual(PlayerData.from_dict(asdict(data), SID), data)
        with self.assertRaises(ValueError):
            PlayerData.from_dict(asdict(data), "9999999999")


class Buckler(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.assertTrue(hasattr(client, "BucklerClient"), "Missing bounded async HTTP client")
        self.work = TemporaryDirectory()
        self.cookie = Path(self.work.name) / "session.txt"
        self.cookie.write_text(secrets.token_hex(16), encoding="utf8")
        self.calls = []
        self.raw = profile()
        self.logs = [log_entry(i) for i in reversed(range(10))]
        self.http_status = None
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.respond))
        self.upstream = client.BucklerClient(self.http, cookie_file=self.cookie, interval=0)
        self.db = database.SimpleDB(Path(self.work.name) / "db.sqlite")

    async def asyncTearDown(self):
        if hasattr(self, "work"):
            await self.http.aclose()
            self.work.cleanup()

    async def respond(self, req):
        self.calls.append(req.url.path)
        self.assertEqual(req.url.host, "www.streetfighter.com")
        self.assertTrue(req.headers["Cookie"] == self.cookie.read_text(encoding="utf8"))
        if self.http_status is not None:
            return httpx.Response(self.http_status, headers={"location": "https://outside.invalid/login"})
        if req.url.path.endswith("battlelog"):
            raw = {"props": {"pageProps": {"replay_list": self.logs}}}
        elif "season" in req.url.params:
            raw = profile()
            raw["props"]["pageProps"]["play"]["character_league_infos"][0]["league_info"] = {
                "league_point": 49000,
                "master_rating": 1450,
            }
        else:
            raw = self.raw
        return httpx.Response(200, text=page(raw))

    async def test_C044_small_valid_html_no_size_based_retry(self):
        data = await self.upstream.fetch(SID)
        self.assertEqual(data.username, "回归样本")
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(len(data.recent_matches), 10)
        self.assertEqual(data.recent_matches[0].player_char, "隆")

    async def test_C045_unrelated_replays_never_attributed_to_player(self):
        self.logs = [log_entry(1, "1000000003"), log_entry(2)]
        data = await self.upstream.fetch(SID)
        self.assertEqual(len(data.recent_matches), 1)
        self.assertEqual(data.recent_matches[0].result, "win")
        self.assertEqual(data.recent_matches[0].opponent_char, "肯")

    async def test_C046_session_rejection_stops_other_queries_until_replaced(self):
        self.http_status = 403
        for _ in range(2):
            with self.assertRaises(UserError):
                await self.upstream.fetch(SID)
        self.assertEqual(len(self.calls), 1)
        self.http_status = None
        self.cookie.write_text(secrets.token_hex(24), encoding="utf8")
        self.assertEqual((await self.upstream.fetch(SID)).player_id, SID)

    async def test_C047_throttle_does_not_retry_or_launch_browser(self):
        self.http_status = 429
        for _ in range(2):
            with self.assertRaises(UserError):
                await self.upstream.fetch(SID)
        self.assertEqual(len(self.calls), 1)

    async def test_C048_cross_origin_redirect_not_followed(self):
        self.http_status = 302
        with self.assertRaises(UserError):
            await self.upstream.fetch(SID)
        self.assertEqual(len(self.calls), 1)

    async def test_C049_invalid_id_never_sent(self):
        for value in ("x", "123456789", "123456789012", "１２３４５６７８９０", "123/?test"):
            with self.assertRaises(UserError):
                await self.upstream.fetch(value)
        self.assertFalse(self.calls)

    async def test_C050_higher_lp_does_not_replace_better_master_rating(self):
        self.raw["props"]["pageProps"]["play"].update(season_ids=[5, 4, 3, 2, 1], current_season_id=5)
        result = await self.upstream.fetch(SID, include_matches=False)
        self.assertEqual(result.characters[0].rank, "Master 1620MR")
        self.assertFalse(result.recent_matches)
        self.assertEqual(len(self.calls), 4)

    async def test_C051_collapse_concurrent_queries_and_read_cache(self):
        service = client.PlayerService(self.upstream, self.db)
        try:
            data = await asyncio.gather(*(service.get(SID) for _ in range(20)))
            self.assertEqual(len(self.calls), 3)
            self.assertTrue(all(d.player_id == SID for d in data))
            self.assertEqual((await service.get(SID)).username, "回归样本")
            self.assertEqual(len(self.calls), 3)
            await service.get(SID, refresh=True)
            self.assertEqual(len(self.calls), 6)
        finally:
            await service.close()

    async def test_C052_degraded_cache_labeled_never_used_for_forced_refresh(self):
        service = client.PlayerService(self.upstream, self.db)
        try:
            await service.get(SID)
            import sqlite3

            db = sqlite3.connect(str(self.db.path))
            db.execute("UPDATE stats_cache SET updated_at=?", (time.time() - 5000,))
            db.commit()
            db.close()
            self.http_status = 503
            result = await service.get(SID)
            self.assertIn("缓存", result.note)
            with self.assertRaises(UserError):
                await service.get(SID, refresh=True)
        finally:
            await service.close()

    async def test_C053_wrong_profile_response_never_cached(self):
        self.raw = profile("1000000002")
        service = client.PlayerService(self.upstream, self.db)
        try:
            with self.assertRaises(UserError):
                await service.get(SID)
            self.assertIsNone(await self.db.cached(SID))
        finally:
            await service.close()

    async def _expired_profile(self, service):
        await service.get(SID)
        import sqlite3

        db = sqlite3.connect(str(self.db.path))
        try:
            db.execute("UPDATE stats_cache SET updated_at=?", (time.time() - 5000,))
            db.commit()
        finally:
            db.close()

    async def test_C151_do_not_fall_back_to_stale_when_access_is_denied(self):
        service = client.PlayerService(self.upstream, self.db)
        self.addAsyncCleanup(service.close)
        await self._expired_profile(service)
        self.http_status = 403
        with self.assertRaises(UserError):
            await service.get(SID)
        with self.assertRaises(UserError):
            await service.get(SID)

    async def test_C152_not_found_evicts_previously_visible_record(self):
        service = client.PlayerService(self.upstream, self.db)
        self.addAsyncCleanup(service.close)
        await self._expired_profile(service)
        self.http_status = 404
        with self.assertRaises(UserError):
            await service.get(SID)
        self.assertIsNone(await self.db.cached(SID, max_age=86400))

    async def test_C153_unmatched_profile_cannot_be_replaced_with_old_data(self):
        service = client.PlayerService(self.upstream, self.db)
        self.addAsyncCleanup(service.close)
        await self._expired_profile(service)
        self.raw = profile("2000000002")
        with self.assertRaises(UserError):
            await service.get(SID)

    async def test_C154_light_queries_coalesce_without_poisoning_full_dashboard(self):
        service = client.PlayerService(self.upstream, self.db)
        self.addAsyncCleanup(service.close)
        first = await service.get(SID, include_matches=False)
        second = await service.get(SID, include_matches=False)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(first.characters, second.characters)
        full = await service.get(SID)
        self.assertTrue(full.recent_matches)
        self.assertEqual(len(self.calls), 4)
        await service.get(SID, refresh=True, include_matches=False)
        self.assertEqual(len(self.calls), 5)

    async def test_C155_cache_keeps_results_but_not_opponent_usernames(self):
        service = client.PlayerService(self.upstream, self.db)
        self.addAsyncCleanup(service.close)
        await service.get(SID)
        record = await self.db.cached(SID)
        matches = record["player"]["recent_matches"]
        self.assertTrue(matches)
        self.assertTrue(all(not row["opponent_name"] for row in matches))
        self.assertTrue(all(row["opponent_char"] for row in matches))

    async def test_C156_unusable_numeric_cache_purged_and_refetched(self):
        service = client.PlayerService(self.upstream, self.db)
        self.addAsyncCleanup(service.close)
        await service.get(SID)
        record = await self.db.cached(SID)
        record["player"]["characters"][0]["wins"] = "invalid"
        await self.db.cache(SID, record)
        await service.get(SID)
        self.assertEqual(len(self.calls), 6)
        self.assertIsInstance((await self.db.cached(SID))["player"]["characters"][0]["wins"], int)

    async def test_C157_explicit_denial_blocks_all_cached_reads_until_session_change(self):
        service = client.PlayerService(self.upstream, self.db)
        self.addAsyncCleanup(service.close)
        await service.get(SID)
        self.http_status = 401
        with self.assertRaises(UserError):
            await service.get(SID, refresh=True)
        with self.assertRaises(UserError):
            await service.get(SID)
        self.assertEqual(len(self.calls), 4)
        self.cookie.write_text(secrets.token_hex(24), encoding="utf8")
        self.http_status = None
        self.assertEqual((await service.get(SID)).player_id, SID)

    async def test_C158_changing_session_while_waiting_discards_old_response(self):
        original = self.respond

        async def change(req):
            response = await original(req)
            self.cookie.write_text(secrets.token_hex(24), encoding="utf8")
            return response

        async with httpx.AsyncClient(transport=httpx.MockTransport(change)) as http:
            old = client.BucklerClient(http, cookie_file=self.cookie, interval=0)
            with self.assertRaises(UserError):
                await old.fetch(SID, include_matches=False)

    async def test_C216_buckler_retry_after_date_respected(self):
        async def limited(request):
            return httpx.Response(429, headers={"Retry-After": formatdate(time.time() + 7200, usegmt=True)})

        async with httpx.AsyncClient(transport=httpx.MockTransport(limited)) as http:
            reader = client.BucklerClient(http, cookie_file=self.cookie, interval=0)
            with self.assertRaises(UserError):
                await reader.fetch(SID)
            self.assertGreater(reader._backoff - time.monotonic(), 7190)

    async def test_C217_slow_peer_failure_never_shortens_existing_hold(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def overlap(request):
            if request.url.path.endswith(SID):
                started.set()
                await release.wait()
                return httpx.Response(503)
            return httpx.Response(429, headers={"Retry-After": "1200"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(overlap)) as http:
            reader = client.BucklerClient(http, cookie_file=self.cookie, interval=0)
            first = asyncio.create_task(reader.fetch(SID))
            await asyncio.wait_for(started.wait(), 1)
            try:
                with self.assertRaises(UserError):
                    await reader.fetch("1000000002")
            finally:
                release.set()
                with self.assertRaises(UserError):
                    await first
            self.assertGreater(reader._backoff - time.monotonic(), 1190)

    async def test_C259_unknown_page_does_not_authorize_stale_data_during_cooldown(self):
        service = client.PlayerService(self.upstream, self.db)
        self.addAsyncCleanup(service.close)
        await self._expired_profile(service)
        self.http_status = 200
        with self.assertRaises(UserError):
            await service.get(SID)
        with self.assertRaises(UserError):
            await service.get(SID)
        self.assertEqual(len(self.calls), 4)

    async def test_C260_denial_during_db_read_wins_over_cache_hit(self):
        service = client.PlayerService(self.upstream, self.db)
        self.addAsyncCleanup(service.close)
        await service.get(SID)
        before = self.db.cached

        async def read_and_deny(*args, **kwargs):
            record = await before(*args, **kwargs)
            self.http_status = 403
            with self.assertRaises(UserError):
                await self.upstream.fetch("1000000002")
            return record

        self.db.cached = read_and_deny
        with self.assertRaises(UserError):
            await service.get(SID)
