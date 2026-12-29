"""SF6 balance patch 2026-12-17. Expectations transcribed independently from Capcom."""
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from src.ai import frame_data, sf6_ai
from src.buckler import parser
from src.buckler.models import CharacterStat, MatchupStat, PlayerData, RecentMatch
from src.charts.artwork import fighter
from src.leaderboard import build_leaderboard, top_character


# Buckler zh-hans, en and the corresponding frame pages, including variants.
FIGHTERS = [
    ("Luke", "卢克", "luke", 76), ("Jamie", "杰米", "jamie", 103),
    ("Manon", "曼侬", "manon", 59), ("Kimberly", "金柏莉", "kimberly", 86),
    ("Marisa", "玛丽莎", "marisa", 91), ("Lily", "莉莉", "lily", 74),
    ("JP", "JP", "jp", 69), ("Juri", "韩蛛俐", "juri", 87),
    ("Dee Jay", "迪 · 杰", "deejay", 105), ("Cammy", "嘉米", "cammy", 75),
    ("Ryu", "隆", "ryu", 75), ("E.Honda", "本田", "ehonda", 70),
    ("Blanka", "布兰卡", "blanka", 91), ("Guile", "古烈", "guile", 80),
    ("Ken", "肯", "ken", 76), ("Chun-Li", "春丽", "chunli", 78),
    ("Zangief", "桑吉尔夫", "zangief", 72), ("Dhalsim", "达尔西姆", "dhalsim", 89),
    ("Rashid", "拉希德", "rashid", 85), ("A.K.I.", "阿鬼", "aki", 64),
    ("Ed", "爱德", "ed", 73), ("Akuma", "豪鬼", "gouki_akuma", 91),
    ("M.Bison", "维加", "vega_mbison", 72), ("Terry", "特瑞", "terry", 66),
    ("Mai", "舞", "mai", 90), ("Elena", "艾琳娜", "elena", 79),
    ("Sagat", "沙加特", "sagat", 70), ("C.Viper", "深红毒蛇", "cviper", 69),
    ("Alex", "阿里克斯", "alex", 74), ("Ingrid", "英格丽德", "ingrid", 75),
    ("Yasmine", "亚思敏", "yasmine", 82), ("Arjun", "阿俊", "arjun", 76),
]
NAMES = {k: zh for k, zh, _, _ in FIGHTERS}
VERSION = "2026-12-17"


class Balance(unittest.TestCase):
    def test_C286_current_fighters(self):
        from src.buckler.client import CHAR_CN

        self.assertEqual(set(frame_data.CHARACTER_ALIASES), set(NAMES))
        for key, zh, slug, _ in FIGHTERS:
            with self.subTest(key=key):
                self.assertEqual(CHAR_CN[key], zh)
                for alias in (key, key.upper(), zh, slug):
                    self.assertEqual(parser._character(alias), zh)
                    self.assertEqual(fighter(alias), slug)
                    self.assertEqual(frame_data.find_characters(alias), [key])

    def test_C287_legacy_aliases(self):
        for key, aliases in {
            "Kimberly": ("金佰莉", "金伯利", "金伯莉"),
            "Juri": ("朱莉", "韓蛛俐", "韩蛛莉", "蛛俐", "韩朱莉"),
            "Dee Jay": ("迪·杰", "迪傑", "迪杰", "ＤＪ", "Dee-Jay", "DEE JAY"),
            "M.Bison": ("维嘉", "維加", "拜森", "警察", "将军", "Vega", "Ｍ． ＢＩＳＯＮ"),
            "Alex": ("亚历克斯", "阿历克斯", "亞歷克斯"),
            "Yasmine": ("亚斯敏", "亚丝敏", "雅思敏", "亞思敏"),
            "Arjun": ("ARJUN", "阿俊"), "Ingrid": ("英格麗德",),
            "E.Honda": ("Edmond Honda", "E. Honda", "相扑", "Honda"),
            "Chun-Li": ("Chun Li", "CHUN_LI", "春麗"),
            "Zangief": ("桑吉爾夫", "老桑", "桑吉夫"),
            "C.Viper": ("Crimson Viper", "C. Viper", "Viper", "毒蛇"),
            "Akuma": ("Gouki", "gouki_akuma"), "A.K.I.": ("A K I", "Ａ．Ｋ．Ｉ．"),
            "Mai": ("不知火舞", "Mai Shiranui"), "Guile": ("古列", "盖尔"),
        }.items():
            for alias in aliases:
                with self.subTest(alias=alias):
                    self.assertEqual(parser._character(alias), NAMES[key])
                    self.assertEqual(fighter(alias), fighter(key))
                    self.assertEqual(frame_data.find_characters(alias + " 5HP"), [key])

    def test_C288_avoid_false_positives(self):
        for phrase in ("我肯定不肯", "鼓舞人心", "隆重开幕", "舞台上跳舞", "token", "shoryuken",
                       "Adobe Illustrator", "an editor", "email", "started", "DJI", "肯德基", "警察局"):
            self.assertEqual(frame_data.find_characters(phrase), [], phrase)
        for value in ("../ryu", "ken.png", "Ryu/", "Rose", "Oro", 42, None):
            self.assertIsNone(fighter(value))
        self.assertEqual(parser._character("Future Player"), "Future Player")
        self.assertEqual(parser._character("Any"), "总计")

    def test_C289_comparison_keeps_first_mention(self):
        self.assertEqual(
            frame_data.find_characters("维嘉和Ｍ．ＢＩＳＯＮ对比不知火舞、杰米、韩蛛俐和蛛俐"),
            ["M.Bison", "Mai", "Jamie", "Juri"],
        )
        self.assertEqual(frame_data.find_characters("Edmond Honda 对爱德、Arjun2MK"), ["E.Honda", "Ed", "Arjun"])
        self.assertEqual(frame_data.find_characters("ED 5LP vs 英格丽德 vs Yasmine"), ["Ed", "Ingrid", "Yasmine"])

    def test_C290_cache_preserves_identity(self):
        raw = asdict(PlayerData(
            player_id="123", username="朱莉",
            characters=[CharacterStat("维嘉", 9, 1, 3, "Unranked")],
            ranked_matchups=[MatchupStat("阿历克斯", 1, 2)],
            casual_matchups=[MatchupStat("Alex", 2, 3)],
            recent_matches=[RecentMatch("12/17", "维嘉", "亚斯敏", "朱莉", "win", "ranked")],
        ))
        data = PlayerData.from_dict(raw, "123")
        self.assertEqual((data.username, data.characters[0].name), ("朱莉", "维加"))
        self.assertEqual(raw["characters"][0]["name"], "维嘉")
        self.assertEqual([(x.opponent_char, x.wins, x.total) for x in data.opponents()], [("阿里克斯", 3, 5)])
        match = data.recent_matches[0]
        self.assertEqual((match.opponent_name, match.opponent_char, match.player_char), ("维嘉", "亚思敏", "韩蛛俐"))
        raw["characters"][0]["name"] = 99
        with self.assertRaises(ValueError):
            PlayerData.from_dict(raw, "123")

    def test_C291_saved_board_and_seasons(self):
        now = PlayerData(characters=[CharacterStat("金柏莉", 3, 1, 2, "Unranked")])
        past = PlayerData(characters=[CharacterStat("金佰莉", 1, 0, 1, "Master 1543MR")])
        parser.merge_season(now, past)
        self.assertTrue(now.rank_history)
        self.assertEqual(top_character(past)["name"], "金柏莉")
        before = {"qq_id": "test", "nickname": "朱莉", "character": "朱莉"}
        result = build_leaderboard([before], [])[0]
        self.assertEqual((before["character"], result["character"], result["nickname"]), ("朱莉", "韩蛛俐", "朱莉"))

    def test_C292_latest_normal_coverage(self):
        self.assertEqual(set(frame_data.load_frame_data()), set(NAMES))
        for key, zh, slug, _ in FIGHTERS:
            for query, name in ((zh + "站轻拳", "Stand LP"), (key + " 2MK", "Crouch MK")):
                with self.subTest(query=query):
                    found = frame_data.lookup_frame_data(query)
                    self.assertIn(VERSION, found)
                    self.assertIn("角色：" + key, found)
                    self.assertIn(name, found.splitlines()[1])
                    self.assertIn("启动", found.splitlines()[1])

    def test_C293_patch_numbers(self):
        for cmd, start, block, damage in (
            ("隆 5HP", 10, -3, 800), ("Ryu 5HK", 12, 3, 900),
            ("肯站重脚", 12, -4, 800), ("英格丽德 5HP", 12, -5, 900),
            ("亚斯敏 5HP", 9, -3, 900), ("阿俊2MK", 8, -2, 600),
        ):
            with self.subTest(cmd=cmd):
                row = frame_data.lookup_frame_data(cmd).splitlines()[1]
                for text in ("启动 " + str(start), "防御 " + str(block), "伤害 " + str(damage)):
                    self.assertIn(text, row)

    def test_C294_multi_hit_windows(self):
        self.assertIn("9-10, 15-16, 27-28", frame_data.lookup_frame_data("Yasmine 5HP"))
        uppercut = frame_data.lookup_frame_data("Ryu 623PP")
        self.assertIn("37+15", uppercut)
        self.assertIn("落地", uppercut)

    def test_C295_future_fighter_is_not_playable(self):
        self.assertEqual(fighter("蒂法"), "tifa")
        for query in ("蒂法的2MK", "Tifa Lockhart 5LP", "蒂法轻剪刀脚"):
            self.assertFalse(frame_data.lookup_frame_data(query))
            self.assertIn("尚未参战", sf6_ai._with_knowledge("教练", query))

    def test_C296_patch_before_guide(self):
        with patch.object(sf6_ai, "load_sf6_knowledge", return_value="旧版笔记"):
            prompt = sf6_ai._with_knowledge("教练", "肯这版本改了什么")
            self.assertIn(VERSION, prompt)
            self.assertIn("站重脚", prompt)
            self.assertNotIn("旧版笔记", prompt)
            prompt = sf6_ai._with_knowledge("教练", "Ken 5HK")
            self.assertIn("历史", prompt)
            self.assertLess(prompt.index(VERSION), prompt.index("旧版笔记"))
        self.assertIn("韩蛛俐", sf6_ai._with_knowledge("教练", "朱莉这版本有改动吗"))
        self.assertIn("亚思敏", sf6_ai._with_knowledge("教练", "亚斯敏怎么对付阿俊"))

    def test_C297_missing_resources(self):
        from src.ai import balance

        self.assertNotIn(VERSION, sf6_ai._with_knowledge("教练", "你好"))
        with patch.object(balance, "load_changes", return_value={}), patch.object(frame_data, "load_frame_data", return_value={}):
            prompt = sf6_ai._with_knowledge("教练", "阿俊这版本5HP改了什么")
            self.assertNotIn("启动 15", prompt)
            self.assertIn("缺失", prompt)

    def test_C298_full_source_rows(self):
        frames, labels = frame_data.load_frame_data(), frame_data.load_move_names_zh()
        self.assertEqual(set(labels), set(NAMES))
        for key, zh, slug, count in FIGHTERS:
            with self.subTest(key=key):
                record = frames[key]
                self.assertEqual(record["version"], VERSION)
                self.assertTrue(record["source"].endswith("/" + slug + "/frame"))
                moves = record["moves"]["normal"]
                self.assertEqual(len(moves), count)
                self.assertEqual(set(moves), set(labels[key]))
                self.assertEqual([r["row"] for r in moves.values()], list(range(1, count + 1)))
                self.assertTrue(all(r["officialName"] for r in moves.values()))

    def test_C299_sync_rejects_incomplete_input(self):
        from tools import sync_sf6_data as sync

        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "data"
            destination.mkdir()
            target = destination / "sf6_frame_data.json"
            target.write_text("unchanged", encoding="utf-8")
            with self.assertRaises((ValueError, FileNotFoundError)):
                sync.sync(Path(tmp), destination, write=True)
            self.assertEqual(target.read_text(encoding="utf-8"), "unchanged")
        for html in ("", '<div>error</div>', '<link rel="canonical" href="https://www.streetfighter.com/6/zh-hans/character/ken/frame">'):
            with self.assertRaises(ValueError):
                sync.parse_frame_page(html, "ryu")
        with self.assertRaises(ValueError):
            sync.validate_patch({"current_version": "20261217"}, {"current_version": "20261013"})

    def test_C300_patch_covers_everyone(self):
        from src.ai.balance import load_changes

        data = load_changes()
        self.assertEqual(data["version"], VERSION)
        self.assertEqual(set(data["fighters"]), set(NAMES))
        self.assertTrue(data["common"])
        for key, zh in NAMES.items():
            self.assertEqual(data["fighters"][key]["zh"], zh)
            self.assertTrue(data["fighters"][key]["summary"])
            self.assertTrue(data["fighters"][key]["changes"])

    def test_C301_new_specials_and_short_names(self):
        for alias, move, start in (("英格丽德", "Sun Shot", 17), ("亚思敏", "Daloy ng Tubig", 12), ("阿俊", "Arm of Justice", 15)):
            for query in (alias + " 236LP", alias + " L " + move):
                with self.subTest(query=query):
                    row = frame_data.lookup_frame_data(query).splitlines()[1]
                    self.assertIn(move, row)
                    self.assertIn("启动 " + str(start), row)
        self.assertIn("角色：M.Bison", frame_data.lookup_frame_data("警察轻剪刀脚"))
        self.assertEqual(frame_data.find_characters("将军的故事"), [])
        self.assertEqual(frame_data.find_characters("相扑比赛"), [])

    def test_C302_all_locales(self):
        from src.buckler.client import CHAR_CN

        jp = ("ルーク ジェイミー マノン キンバリー マリーザ リリー JP ジュリ ディージェイ キャミィ リュウ "
              "エドモンド本田 ブランカ ガイル ケン 春麗 ザンギエフ ダルシム ラシード A.K.I. エド 豪鬼 ベガ "
              "テリー 舞 エレナ サガット C.ヴァイパー アレックス イングリッド ヤスミン アルジュン").split()
        self.assertEqual(len(jp), len(FIGHTERS))
        for (key, zh, slug, _), katakana in zip(FIGHTERS, jp):
            english = {"M.Bison": "M. BISON", "E.Honda": "E. HONDA", "C.Viper": "C. VIPER"}.get(key, key.upper())
            for name in (katakana, english):
                with self.subTest(name=name):
                    self.assertEqual(CHAR_CN.get(name), zh)
                    self.assertEqual(parser._character(name), zh)
                    self.assertEqual(fighter(name), slug)
                    self.assertEqual(frame_data.find_characters(name + " 2MK"), [key])
        self.assertEqual(CHAR_CN.get("埃德蒙 · 本田"), "本田")
        self.assertEqual(frame_data.find_characters("エドモンド本田 vs エド"), ["E.Honda", "Ed"])

    def test_C303_two_characters_distinct_commands(self):
        for query in ("Ken2MK vs Ryu5HP", "肯蹲中脚和隆站重拳", "肯的2MK对比隆的5HP"):
            with self.subTest(query=query):
                value = frame_data.lookup_frame_data(query)
                first, second = value.split("角色：Ryu")
                self.assertIn("Crouch MK", first)
                self.assertNotIn("Stand HP", first)
                self.assertIn("Stand HP", second)
                self.assertNotIn("Crouch MK", second)
        for query in ("肯和隆2MK", "2MK比较肯和隆", "隆与肯的蹲中脚"):
            self.assertEqual(frame_data.lookup_frame_data(query).count("Crouch MK"), 2, query)

    def test_C304_conditions_rank_ahead(self):
        for query, expected, excluded in (
            ("亚历克斯蓄力站重脚", "防御 3", "防御 -4"),
            ("阿里克斯站重脚", "防御 -4", "防御 3"),
            ("Juri 风水 2MK", "Chain combo", None),
            ("维加挂雷 46PP", "Psycho Mine", None),
            ("Chun Li 2MK", "Crouch MK", "Yoso Kick"),
            ("春丽空中 2MK", "Yoso Kick", "Crouch MK"),
            ("肯 5HK", "Stand HK", "Forward Step Kick"),
        ):
            with self.subTest(query=query):
                result = frame_data.lookup_frame_data(query)
                self.assertIn(expected, result.splitlines()[1])
                if excluded:
                    self.assertNotIn(excluded, result)

    def test_C305_name_boundaries(self):
        for text in ("ショウリュウケン", "ハドウケン", "不肯定", "鼓舞人心", "DJI", "相扑比赛", "街舞表演", "警察局"):
            self.assertEqual(frame_data.find_characters(text), [], text)
        for text, key in (("DJ", "Dee Jay"), ("老桑", "Zangief"), ("警察", "M.Bison"),
                          ("A K I", "A.K.I."), ("埃德蒙 · 本田", "E.Honda"), ("雅斯敏", "Yasmine")):
            self.assertEqual(frame_data.find_characters(text), [key], text)
        self.assertFalse(frame_data.lookup_frame_data("蒂法的帧数"))
        self.assertNotIn("Ken", frame_data.find_characters("角色 token 这版本"))

    def test_C306_public_inputs_and_drift(self):
        from tools import sync_sf6_data as sync

        urls = sync.public_sources()
        self.assertEqual(len(urls), 36)
        self.assertTrue(all(url.startswith("https://www.streetfighter.com/6/") for url in urls.values()))
        self.assertNotIn("tifa-frame.html", urls)
        self.assertEqual(urls["ehonda-frame.html"], "https://www.streetfighter.com/6/zh-hans/character/ehonda/frame")
        with self.assertRaises(ValueError):
            sync.validate_patch({"current_version": "20261217", "fighter_list": []}, {"current_version": "20261217"})
        html = ('<meta property="og:url" content="' + urls["ryu-frame.html"] + '">'
                '<table><tr><th>Block</th><th>Hit</th></tr>'
                '<tr><td>Normal Moves</td></tr><tr><td>Standing Light Punch</td>' + "<td>4</td>" * 14 +
                '</tr><tr><td>Common Moves</td></tr><tr><td>Cancel Drive Rush</td>' + "<td>5</td>" * 14 + '</tr></table>')
        with self.assertRaises(ValueError):
            sync.parse_frame_page(html, "ryu")

    def test_C307_legacy_chart_names(self):
        from samples import player
        from src.charts.dashboard_renderer import dashboard
        from test_chart_layout import Probe
        from test_character_art import evidence

        sample = player()
        sample.characters = [
            CharacterStat(name, 100 - i, 22, 100 - i, "Unranked")
            for i, name in enumerate(("朱莉", "金佰莉", "阿历克斯", "迪杰", "亚斯敏", "Arjun", "Ingrid", "维嘉"))
        ]
        data = PlayerData.from_dict(asdict(sample), sample.player_id)
        page = dashboard(data)
        probe = Probe(page)
        for label in ("韩蛛俐", "金柏莉", "阿里克斯", "迪 · 杰", "亚思敏", "阿俊", "英格丽德", "维加"):
            self.assertIn(label, probe.labels)
        with page.paint() as img:
            self.assertGreaterEqual(img.width, 1080)
            evidence("C307", "updated-roster", img)

    def test_C308_unknown_or_stale_material(self):
        from src.ai import balance

        for q in ("街霸6现在有多少个角色", "全角色名单"):
            prompt = sf6_ai._with_knowledge("教练", q)
            for keyword in ("32", "蒂法", "尚未参战", "阿俊", "亚思敏"):
                self.assertIn(keyword, prompt)
        with patch.object(frame_data, "load_frame_data", return_value={"Ryu": {"version": "2026-10-13", "moves": {"normal": {"Stand HP": {"numCmd": "5HP", "startup": 999}}}}}):
            self.assertEqual(frame_data.lookup_frame_data("隆站重拳"), "")
        with tempfile.TemporaryDirectory() as tmpdir:
            data = Path(tmpdir) / "bad.json"
            self.addCleanup(balance.load_changes.cache_clear)
            for bad in ("null", "[]", '{', '{"version": "2026-12-17", "fighters": []}'):
                data.write_text(bad, encoding="utf-8")
                with patch.object(balance, "_SOURCE", data):
                    balance.load_changes.cache_clear()
                    self.assertEqual(balance.load_changes(), {})

    def test_C309_misc_conditions(self):
        for query, note in (("Ryu5HP", "被防恢复增加 1 帧"), ("隆 623PP", "完全无敌 1-8 帧"),
                             ("Ken 5HK", "挥空或击中霸体时恢复增加 2 帧"),
                             ("阿俊5HP", "被防恢复减少 1 帧")):
            with self.subTest(query=query):
                self.assertIn(note, frame_data.lookup_frame_data(query))
        self.assertIn("命中 击倒", frame_data.lookup_frame_data("肯 623PP"))

    def test_C310_move_names_do_not_impersonate_fighters(self):
        for text, key in (("幻醉舞", "Jamie"), ("阿隆热动作", "Manon"), ("双人舞", "Manon"),
                          ("复苏之舞", "Elena"), ("武神乱拍舞", "Kimberly"), ("放克舞", "Dee Jay"),
                          ("诛杀步（前方）", "Ed"), ("诛杀步(后方)", "Ed")):
            with self.subTest(query=text):
                self.assertEqual(frame_data.find_characters(text + "几帧"), [key])
                self.assertIn("角色：" + key, frame_data.lookup_frame_data(text + "几帧"))
        self.assertEqual(frame_data.find_characters("不知火舞对复苏之舞"), ["Mai"])
        self.assertEqual(frame_data.find_characters("隆怎么防幻醉舞"), ["Ryu"])
        self.assertEqual(frame_data.find_characters("蹲下重拳（长按）"), [])

    def test_C311_charge_direction_and_input(self):
        for q, title, direction in (
            ("Guile 46LP", "LP Sonic Boom", "向后蓄力"),
            ("维加 [4]6PP", "OD Psycho Crusher", "向后蓄力"),
            ("古烈 [2]8KK", "OD Somersault Kick", "向下蓄力"),
        ):
            with self.subTest(q=q):
                row = frame_data.lookup_frame_data(q)
                self.assertIn(title, row)
                self.assertIn(direction, row)
        self.assertNotIn("蓄力", frame_data.lookup_frame_data("肯236LP").splitlines()[1])

    def test_C312_source_drift_and_stream(self):
        import base64
        import io
        from types import SimpleNamespace
        from tools import sync_sf6_data as sync

        for payload in (b"", b"wrong.html c29tZXRoaW5n\n", b"patch.html %invalid\n"):
            with patch.object(sync.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(payload))):
                with self.assertRaises(ValueError):
                    sync.fetch(None, "patch.html")
        body = b"patch.html " + base64.b64encode("亚思敏".encode("utf-8")) + b"\n"
        with patch.object(sync.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(body))):
            self.assertEqual(sync.fetch(None, "patch.html"), "亚思敏")
        self.assertIn("patch-jp.html", sync.public_sources())
        self.assertIn("patch-tw.html", sync.public_sources())
        with self.assertRaises(ValueError):
            sync.patch_data('<script id="__NEXT_DATA__">{"props":{"pageProps":{"adjust":{}}}}</script>', "zh-hans")

    def test_C313_name_and_avatar_matrix(self):
        from src.characters import PLAYABLE

        for char in PLAYABLE:
            for alias in char.names():
                with self.subTest(key=char.key, alias=alias):
                    self.assertEqual(parser._character(alias), char.zh)
                    self.assertEqual(fighter(alias), char.slug)
                    self.assertEqual(frame_data.find_characters(alias + " 5HP"), [char.key])
        for key, spellings in {
            "Akuma": ("akuma", "gouki"), "Dee Jay": ("deejay", "dee-jay"),
            "M.Bison": ("mbison", "m.bison", "维嘉", "拜森"),
            "C.Viper": ("cviper", "c.viper", "viper"), "A.K.I.": ("aki", "a.k.i."),
        }.items():
            self.assertTrue(set(spellings).issubset(frame_data.CHARACTER_ALIASES[key]), key)

    def test_C314_factual_prompt_does_not_ship_old_numbers(self):
        memo = "历史备忘录\n旧版练习建议\n站重脚被防 -5"
        with patch.object(sf6_ai, "load_sf6_knowledge", return_value=memo):
            prompt = sf6_ai._with_knowledge("教练", "Ken 5HK 被防几帧")
            self.assertIn("防御 -4", prompt)
            self.assertNotIn("站重脚被防 -5", prompt)
            self.assertIn("旧版练习建议", sf6_ai._with_knowledge("教练", "肯的压起身怎么练"))
            self.assertNotIn("旧版练习建议", sf6_ai._with_knowledge("教练", "肯这版有哪些变化"))
            self.assertIn(VERSION, sf6_ai._with_knowledge("教练", "维嘉这版有哪些变化"))

    def test_C315_latest_alias_projection_from_profile(self):
        row = {"character_name": "Juri", "battle_count": 17, "win_count": 9}
        league = {"character_name": "朱莉", "is_played": True,
                  "league_info": {"league_point": 23000, "master_rating": 1660}}
        result = parser._characters({"character_win_rates": [row], "character_league_infos": [league]}, {})
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].name, "韩蛛俐")
        self.assertEqual((result[0].wins, result[0].total), (9, 17))
        self.assertIn("1660", result[0].rank)
        groups = {"character_id": 253, "rival_character_win_rates": [
            {"rival_character_name": name, "battle_count": 6, "win_count": 2}
            for name in ("M. Bison", "维嘉", "ベガ")
        ]}
        matchups = parser._matchups({"character_win_rates_by_rival_character": [groups]})
        self.assertEqual([(row.opponent_char, row.wins, row.total) for row in matchups], [("维加", 6, 18)])
