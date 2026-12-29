"""One command set for both adapters. A command returns at most one final reply."""

import asyncio
import logging
import re
import time
from collections import OrderedDict, deque

from src.ai import sf6_ai as ai
from src.buckler.client import valid_player_id
from src.leaderboard import build_leaderboard, current_week_id, snapshot_order, top_character
from src.messaging import DeliveryError, UnboundPlayer, UserError
from src.progress import EMPTY, advance, is_progress_question

LOG = logging.getLogger(__name__)
BOARD_SECONDS = 175
FAST = frozenset(("help", "bind", "unbind", "myid", "progress"))
COMMANDS = FAST | {"dashboard", "card", "weekly", "weekrefresh", "ai"}
HELP = """街霸 6 · 指令
/bind 玩家ID　绑定十位数字 ID
/unbind　解除绑定
/myid　查看自己的 ID
/dashboard [ID 或 @群友]　战绩面板
/card [ID 或 @群友]　攻防分析
/weekly [页码]　查看本群周榜，每周首次查询或新绑定、换绑后更新
/progress　查看我的查询进度，也可以问“怎么还没有结果”
/ai 问题　结合战绩请教练分析
/help　显示文字帮助，发送 /help 图片 查看指令图

查询时省略 ID 即可查看自己。直接 @我 也能聊天。"""


def action(msg):
    text = msg.text.strip()
    if not text.startswith("/"):
        if (msg.mentioned or msg.direct) and is_progress_question(text):
            return "progress", ""
        return ("chat", text) if msg.mentioned else ("", "")
    parts = text[1:].split(maxsplit=1)
    if not parts or parts[0].lower() not in COMMANDS:
        return "", ""
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    if cmd == "help" and arg == "图片":
        return "help_image", ""
    # The QQ command picker may already have inserted the slash command before a paste.
    if cmd in ("bind", "dashboard", "card", "weekly"):
        repeated = arg.split(maxsplit=1)
        if len(repeated) == 2 and repeated[0].lower() == "/" + cmd:
            arg = repeated[1]
    return cmd, arg


class RecentChat:
    """Volatile, bounded per-conversation context. No persisted or cross-group chat."""

    def __init__(self):
        self.rooms = OrderedDict()

    def add(self, room, text):
        if not text:
            return
        queue = self.rooms.setdefault(room, deque(maxlen=30))
        queue.append((time.monotonic(), text[:300]))
        self.rooms.move_to_end(room)
        if len(self.rooms) > 128:
            self.rooms.popitem(last=False)

    def get(self, room):
        now = time.monotonic()
        return "\n".join(text for stamp, text in self.rooms.get(room, ()) if now - stamp < 900)[-3000:]


class Charts:
    """Lazy imports keep non-image commands usable if a font or imaging dependency is missing."""

    @staticmethod
    async def guide():
        from src.charts.help_renderer import render_guide

        return await render_guide()

    @staticmethod
    async def dashboard(data):
        from src.charts.dashboard_renderer import render

        return await render(data, memory=True)

    @staticmethod
    async def card(data):
        from src.charts.card_renderer import render_card

        return await render_card(data, data.characters, memory=True)

    @staticmethod
    async def weekly(week, group, entries, note="", *, number=1):
        from src.charts.weekly_renderer import render_weekly

        return await render_weekly(week, group, entries, note=note, number=number, memory=True)


class Commands:
    def __init__(self, settings, db, players, charts=None, *, model=None):
        self.settings = settings
        self.db = db
        self.players = players
        self.model = model or ai.ModelClient()
        self.charts = charts or Charts()
        self.chat = RecentChat()
        self._boards = {}

    @property
    def official(self):
        return self.settings.transport == "official"

    def room(self, msg):
        if not self.official:
            return msg.group
        scope = "dm" if msg.direct else "group"
        return f"official:{self.settings.app_id}:{scope}:{msg.group}"

    def member(self, msg, target=None):
        user = target or msg.sender
        if not self.official:
            return user
        if msg.direct:
            return self.room(msg)
        return f"{self.room(msg)}:{user}"

    def accepts(self, msg):
        if not msg.direct and self.settings.groups and msg.group not in self.settings.groups:
            return False
        cmd, _ = action(msg)
        if (
            not cmd
            and self.official
            and self.settings.chat_history == "group"
            and not msg.text.startswith("/")
        ):
            self.chat.add(self.room(msg), "群友: " + msg.text)
        return bool(cmd)

    async def execute(self, msg, transport):
        cmd, arg = action(msg)
        if not cmd:
            return None
        user = self.member(msg)
        if cmd == "progress":
            return EMPTY  # The live dispatcher owns the per-conversation query list.
        if cmd == "help":
            return ("群聊中请先 @机器人，再输入指令。\n" if self.official else "") + HELP
        if cmd == "help_image":
            return await self.charts.guide()
        if cmd == "bind":
            if not valid_player_id(arg) or msg.target:
                return "请输入十位数字玩家 ID，例如 /bind 1234567890。"
            group = self.room(msg) if self.official and not msg.direct else None
            if await self.db.bind(user, arg, group, msg.nickname):
                return "绑定成功，玩家 ID 为 " + arg + "。"
            existing = await self.db.binding(user)
            return "你已绑定该 ID。" if existing == arg else "已有绑定，如需更改，请先 /unbind。"
        if cmd == "unbind":
            if arg or msg.target:
                return "只能解除自己的绑定，请单独发送 /unbind。"
            if await self.db.unbind(user):
                return "已解除绑定。"
            return "你还没有绑定玩家 ID。"
        if cmd == "myid":
            sid = await self.db.binding(user)
            return "你的玩家 ID 为 " + sid + "。" if sid else "请先使用 /bind 玩家ID 绑定。"
        if cmd in ("dashboard", "card"):
            sid = await self._resolve(msg, cmd, arg)
            advance("正在读取实时战绩")
            data = await self.players.get(sid)
            if getattr(data, "note", ""):
                raise UserError("官网返回的战绩不完整，暂不生成图片。请稍后重新查询。")
            advance("正在生成战绩图" if cmd == "dashboard" else "正在生成攻防分析图")
            return await (self.charts.card(data) if cmd == "card" else self.charts.dashboard(data))
        if cmd in ("weekly", "weekrefresh"):
            if msg.direct:
                return "周榜按群统计，请在群里 @我 后发送 /weekly。"
            if arg and (cmd == "weekrefresh" or not re.fullmatch("[1-9][0-9]{0,2}", arg)):
                return "周榜页码请使用正整数，例如 /weekly 2。"
            week, group = current_week_id(), self.room(msg)
            advance("正在核对本群绑定和本周快照")
            entries, note = await self._board(week, group, transport, cmd == "weekrefresh")
            advance("正在生成周榜图片")
            return await self.charts.weekly(week, group, entries, note, number=int(arg or 1))
        if cmd == "ai":
            if not arg:
                return "请使用 /ai 你的问题。"
            self.model.ensure_available()
            context = ""
            bound = await self.db.binding(user)
            if bound:
                try:
                    advance("正在读取教练分析所需的实时战绩")
                    context = ai.build_player_context(await self.players.get(bound))
                except UserError:
                    LOG.info("coach_profile_unavailable")
            advance("正在整理教练建议")
            answer = await ai.ask_sf6(arg, context, client=self.model)
            if bound and not context and answer:
                answer = "暂时读不到你的战绩，以下是通用建议。\n" + answer
        else:
            if not arg:
                return "想问什么？可以直接提问，或发送 /help 查看指令。"
            self.model.ensure_available()
            history = await self._history(msg, transport)
            answer = await ai.ask_chat(arg, history, client=self.model)
            if self.settings.chat_history != "off" and answer:
                self.chat.add(self.room(msg), "提问: " + arg)
                self.chat.add(self.room(msg), "回答: " + answer)
        return (answer or "").strip() or "暂时没有查到可靠答案，可以到训练模式中确认。"

    async def _resolve(self, msg, cmd, arg):
        if msg.target:
            if arg or msg.direct:
                raise UserError("请指定一位群友，或直接输入十位玩家 ID。")
            sid = await self.db.binding(self.member(msg, msg.target))
            if not sid:
                raise UnboundPlayer("这位群友尚未绑定，可以直接用十位玩家 ID 查询。")
        elif arg:
            sid = arg
        else:
            sid = await self.db.binding(self.member(msg))
            if not sid:
                raise UnboundPlayer(f"请先 /bind 玩家ID，也可以直接 /{cmd} 玩家ID。")
        if not valid_player_id(sid):
            raise UserError("请输入十位数字玩家 ID。旧绑定有误时可先 /unbind。")
        return sid

    async def _history(self, msg, transport):
        mode = self.settings.chat_history
        if mode == "off":
            return ""
        if mode == "group" and not self.official:
            try:
                return await transport.history(msg)
            except DeliveryError:
                LOG.info("chat_history_unavailable")
        return self.chat.get(self.room(msg))

    async def _board(self, week, group, transport, refresh):
        key = (group, week, refresh)
        # Readers join a pending refresh. A refresh that arrives after a reader
        # must commit last, even when the earlier request was much slower.
        task = self._boards.get((group, week, True)) or self._boards.get(key)
        if task is not None and not task.done():
            advance("正在等待本群已有的周榜查询完成")
        if task is None or task.done():
            previous = self._boards.get((group, week, False))

            async def load():
                if previous is not None:
                    await asyncio.gather(asyncio.shield(previous), return_exceptions=True)
                return await self._build(week, group, transport, refresh)

            task = asyncio.create_task(load())
            self._boards[key] = task

            def done(fut):
                if self._boards.get(key) is fut:
                    self._boards.pop(key, None)
                if not fut.cancelled():
                    fut.exception()

            task.add_done_callback(done)
        return await asyncio.shield(task)

    async def _members(self, group, transport):
        if self.official:
            members = await self.db.members(group)
        else:
            try:
                roster = await transport.members(group)
            except DeliveryError:
                raise UserError("暂时无法核对本群成员，请稍后再试。") from None
            members = {qq: (sid, roster[qq]) for qq, sid in await self.db.legacy_bindings() if qq in roster}
        if not members:
            raise UserError("本群还没有已绑定的玩家，请先 /bind 玩家ID。")
        return members

    async def _build(self, week, group, transport, refresh):
        members = await self._members(group, transport)
        saved = await self.db.weekly(week, group)
        current = [
            row
            for row in saved
            if row["qq_id"] in members and members[row["qq_id"]][0] == row["sf6_id"]
        ]
        note = ""
        # A saved row is unique per member. A missing (member, fighter) pair
        # signals an addition or a rebind, even after a process restart. A
        # removal alone only filters the displayed rows. No dirty flag to lose.
        changed = bool(saved) and len(current) != len(members)
        if refresh or not saved or changed:
            snapshot, failed = await self._snapshot(members, refresh or changed)
            # Network calls can take minutes. Revalidate the group, including the
            # live OneBot roster, before responding even with an older snapshot.
            expected = {user: pair[0] for user, pair in members.items()}
            latest = await self._members(group, transport)
            if {user: pair[0] for user, pair in latest.items()} != expected:
                raise UserError("本群成员或绑定已更新，请重新获取周榜。")
            if current_week_id() != week:
                raise UserError("周次已切换，请重新获取周榜。")
            if failed:
                if current:
                    note = "未完成刷新 · 显示本周上次快照"
                elif snapshot:
                    current = snapshot
                else:
                    raise UserError("这次未能取得周榜数据，已保留原记录。")
            elif snapshot:
                if not await self.db.save_weekly(
                    week, group, snapshot, expected=expected, check_roster=self.official
                ):
                    raise UserError("本群绑定已更新，请重新获取周榜。")
                current = snapshot
            else:
                raise UserError("已绑定的玩家还没有可用的角色数据。")
        prev = await self.db.previous(week, group)
        entries = build_leaderboard(current, prev)
        missing = len(members) - len(entries)
        if missing:
            note = (note + " · " if note else "") + f"暂缺 {missing} 人数据"
            for entry in entries:
                entry.update(partial=True, rank_delta=None)
        return entries, note

    async def _snapshot(self, members, refresh):
        # Two consumers share an iterator on the same event loop. One stalled profile
        # cannot hold up its peers. On timeout, keep completed rows for display only.
        unique = dict.fromkeys(sid for sid, _ in members.values())
        ids = iter(unique)
        data = {}
        completed = 0
        advance(f"正在核对周榜战绩，已处理 0/{len(unique)} 位玩家")

        async def collect():
            nonlocal completed
            for sid in ids:
                try:
                    data[sid] = await self.players.get(sid, refresh=refresh, include_matches=False)
                except UserError:
                    continue
                finally:
                    completed += 1
                    advance(f"正在核对周榜战绩，已处理 {completed}/{len(unique)} 位玩家")

        jobs = [asyncio.create_task(collect()) for _ in range(2)]
        try:
            done, _ = await asyncio.wait(jobs, timeout=BOARD_SECONDS, return_when=asyncio.FIRST_EXCEPTION)
            for job in done:
                job.result()
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
        rows = []
        failed = 0
        for user, (sid, name) in members.items():
            profile = data.get(sid)
            if not profile or profile.note:
                failed += 1
                continue
            char = top_character(profile)
            if not char:
                failed += 1
                continue
            rows.append(
                {
                    "qq_id": user,
                    "sf6_id": sid,
                    "nickname": name or profile.username,
                    "character": char["name"],
                    "rank_label": char["label"],
                    "score": char["score"],
                    "recorded_at": time.time(),
                }
            )
        rows.sort(key=snapshot_order)
        for rank, row in enumerate(rows, 1):
            row["rank"] = rank
        return rows, failed

    async def close(self):
        tasks = list(self._boards.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
