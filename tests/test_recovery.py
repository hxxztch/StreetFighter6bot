"""Network interruption and expiry: real dispatch, no credentials or outside connections."""

import asyncio
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx
from test_official import FakeSocket

from src import runtime, service
from src.commands import Commands
from src.config import Settings
from src.database import SimpleDB
from src.messaging import DeliveryError, Disconnected, Message, StopService
from src.official import Gateway, OfficialAPI, parse_event


def incoming(message="m", text="/help", **kw):
    return dict(
        {"id": message, "content": text, "group_openid": "group", "author": {"member_openid": "first"}},
        **kw,
    )


def stamp(ago):
    return datetime.fromtimestamp(time.time() - ago, timezone.utc).isoformat().replace("+00:00", "Z")


class Recovery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.base = Path(self.work.name)
        self.health = runtime.Health(self.base / "health.json", "official")
        self.db = SimpleDB(self.base / "test.db")
        self.cfg = Settings("official", app_id="12", secret="dummy")
        self.hello = {"op": 10, "d": {"heartbeat_interval": 41000}}
        self.ready = {"op": 0, "s": 1, "t": "READY", "d": {"session_id": "session"}}

    async def test_C113_rest_reply_survives_transient_gateway_loss(self):
        running = asyncio.Event()
        resumed = asyncio.Event()
        result = asyncio.Event()
        attempts = []
        posts = []
        sockets = []
        event = {"op": 0, "s": 2, "t": "GROUP_AT_MESSAGE_CREATE", "d": incoming()}

        class Link(FakeSocket):
            async def __aenter__(link):
                return link

            async def __aexit__(link, *args):
                return False

            async def recv(link):
                if not link.incoming.empty():
                    return await super().recv()
                if len(sockets) == 1:
                    await running.wait()
                    raise Disconnected("synthetic_break")
                resumed.set()
                await asyncio.wait_for(result.wait(), 1.5)
                await asyncio.sleep(0.03)
                raise StopService("test_done")

        def connect(*args, **kwargs):
            startup = self.ready if not sockets else {"op": 0, "t": "RESUMED", "s": 2, "d": {}}
            sockets.append(Link(self.hello, startup, event))
            return sockets[-1]

        async def work(self, msg, link):
            attempts.append(msg.message_id)
            running.set()
            await resumed.wait()
            return "ok"

        async def post(msg, body):
            posts.append((msg.message_id, body))
            result.set()

        async def retry(connect, health):
            return await runtime.reconnect(connect, health, sleep=AsyncMock())

        client = AsyncMock()
        client.gateway.return_value = "wss://fake.qq.com"
        client.token.return_value = "fake"
        client.send_text.side_effect = post
        client.can_reply = Mock(return_value=True)
        with patch.object(service, "_DirectConnection", connect), patch.object(
            service, "OfficialAPI", return_value=client
        ), patch.object(service, "reconnect", retry), patch.object(
            Commands, "execute", work
        ), self.assertLogs("src.runtime"):
            with self.assertRaisesRegex(StopService, "test_done"):
                await asyncio.wait_for(service.run(self.cfg, self.health, storage=self.db), 4)
        self.assertEqual([sock.sent[0]["op"] for sock in sockets], [2, 6])
        self.assertEqual(attempts, ["m"])
        self.assertEqual(posts, [("m", "ok")])
        self.assertEqual(self.health.counts["reconnects"], 1)
        self.assertEqual(self.health.state, "manual_action")

    async def test_C114_expired_group_and_direct_commands_never_change_binding(self):
        app = Commands(self.cfg, self.db, AsyncMock())
        link = AsyncMock()
        worker = runtime.Dispatcher(app, link, self.health)
        worker.start()
        try:
            for age, direct in ((301, False), (3601, True)):
                data = incoming(text="/bind 1000000001", timestamp=stamp(age))
                if direct:
                    data.update(author={"user_openid": "first"})
                kind = "C2C_MESSAGE_CREATE" if direct else "GROUP_AT_MESSAGE_CREATE"
                msg = parse_event(kind, data)
                if msg is not None:
                    worker.submit(msg)
            await worker.drain()
        finally:
            await worker.close()
        link.send_text.assert_not_awaited()
        self.assertEqual(await self.db.members("official:12:group:group"), {})
        self.assertIsNone(await self.db.binding("official:12:dm:first"))

    async def test_C115_stale_after_work_no_upload_or_post(self):
        client = AsyncMock()
        api = OfficialAPI("12", "dummy", client)
        msg = parse_event("GROUP_AT_MESSAGE_CREATE", incoming(timestamp=stamp(280)))
        self.assertIsNotNone(msg)
        with patch("src.messaging.time.time", return_value=time.time() + 25):
            with self.assertRaisesRegex(DeliveryError, "passive_expired"):
                await api.send_image(msg, b"tiny")
        client.stream.assert_not_called()

    async def test_C116_openid_alias_resolves_one_mention(self):
        raw = incoming(
            text="<@robot> /card <@mention>",
            mentions=[
                {"id": "robot", "is_you": True, "member_openid": "self"},
                {"id": "mention", "member_openid": "actual", "scope": "single"},
            ],
        )
        msg = parse_event("GROUP_AT_MESSAGE_CREATE", raw)
        self.assertEqual((msg.text, msg.target, msg.mentioned), ("/card", "actual", True))

    async def test_C117_fresh_rejection_and_expired_session_have_distinct_policies(self):
        issue = AsyncMock(return_value=httpx.Response(200, json={"access_token": "s", "expires_in": 7200}))
        async with httpx.AsyncClient(transport=httpx.MockTransport(issue)) as client:
            api = OfficialAPI("1", "dummy", client)
            token = await api.token()
        with self.assertRaises(StopService):
            runtime.classify_close(4004, Gateway(), expired=api.expired(token))
        future = time.monotonic() + 7201
        with patch("src.official.time") as clock:
            clock.monotonic.return_value = future
            expired = api.expired(token)
        with self.assertRaises(Disconnected):
            runtime.classify_close(4004, Gateway(), expired=expired)
        issue.assert_awaited_once()

    async def test_C118_bad_session_after_ready_clears_state_without_permanent_stop(self):
        link = Gateway()
        with self.assertRaises(Disconnected):
            await link.listen(FakeSocket(self.hello, self.ready, {"op": 9, "d": False}), "s", None)
        self.assertFalse(link.session)
        with self.assertRaises(StopService):
            await link.listen(FakeSocket(self.hello, {"op": 9, "d": False}), "s", None)

    async def test_C119_unreadable_gateway_replies_use_controlled_backoff(self):
        for raw in ("[" * 1200 + "]" * 1200, "[]", "not json"):
            link = AsyncMock()
            link.recv.return_value = raw
            with self.assertRaises(Disconnected):
                await Gateway._recv(link, 1)

    async def test_C120_schedule_disconnect_and_replayed_slash_do_not_duplicate(self):
        gateway = Gateway()
        gateway.session = "old"
        gateway.seq = 6
        frame = {"op": 0, "s": 7, "t": "GROUP_AT_MESSAGE_CREATE", "d": incoming(timestamp=stamp(10))}
        app = Commands(self.cfg, self.db, AsyncMock())
        link = AsyncMock()
        worker = runtime.Dispatcher(app, link, self.health)
        worker.start()
        try:
            ws = FakeSocket(self.hello, frame, {"op": 0, "t": "RESUMED", "d": {}}, {"op": 7})
            with self.assertRaises(Disconnected):
                await gateway.listen(ws, "x", worker.submit)
            await worker.drain()
            link.send_text.assert_awaited_once()
            self.assertEqual(gateway.seq, 7)
        finally:
            await worker.close()

    async def test_C121_resuming_never_dispatches_unconfirmed_replay(self):
        gateway = Gateway()
        gateway.session = "old"
        gateway.seq = 10
        events = []
        frame = {"op": 0, "s": 11, "t": "GROUP_AT_MESSAGE_CREATE", "d": incoming()}
        with self.assertRaises(Disconnected):
            await gateway.listen(FakeSocket(self.hello, frame, {"op": 9}), "s", events.append)
        self.assertEqual(events, [])

    async def test_C122_token_expiry_refreshes_before_send_without_duplicated_posts(self):
        calls = []

        async def route(request):
            calls.append(request.url.path)
            if request.url.path.startswith("/app/"):
                return httpx.Response(200, json={"access_token": str(len(calls)), "expires_in": "7200"})
            return httpx.Response(200, json={"id": "ok"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(route)) as client:
            api = OfficialAPI("1", "dummy", client)
            await api.token()
            start = time.monotonic()
            with patch("src.official.time") as clock:
                clock.monotonic.return_value = start + 7100
                await api.send_text(Message("room", "user", "event", "/help"), "answer")
        self.assertEqual(calls, ["/app/getAppAccessToken"] * 2 + ["/v2/groups/room/messages"])

    async def test_C123_disconnected_resume_does_not_commit_undispatched_sequence(self):
        gateway = Gateway()
        gateway.session = "old"
        gateway.seq = 8
        events = []
        frame = {"op": 0, "s": 9, "t": "GROUP_AT_MESSAGE_CREATE", "d": incoming()}
        with self.assertRaises(Disconnected):
            await gateway.listen(FakeSocket(self.hello, frame, {"op": 7}), "s", events.append)
        self.assertEqual(events, [])
        self.assertEqual(gateway.seq, 8)

    async def test_C141_observer_no_dispatch_no_database_and_confirmed_resume(self):
        start = {"op": 0, "s": 1, "t": "READY", "d": {"session_id": "session"}}
        item = {"op": 0, "s": 2, "t": "GROUP_AT_MESSAGE_CREATE", "d": incoming()}
        cont = {"op": 0, "s": 3, "t": "RESUMED", "d": {}}

        class Session(FakeSocket):
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def recv(self):
                if self.incoming.empty():
                    raise StopService("observed")
                return await super().recv()

        current = Session(self.hello, start, item, {"op": 7})
        next_link = Session(self.hello, cont, item)
        api = AsyncMock()
        api.gateway.return_value = "wss://test.qq.com"
        api.token.return_value = "test"
        store = AsyncMock()

        async def retry(channel, health):
            return await runtime.reconnect(channel, health, sleep=AsyncMock())

        with patch.object(service, "OfficialAPI", return_value=api), patch.object(
            service, "_DirectConnection", side_effect=[current, next_link]
        ), patch.object(service, "reconnect", retry), patch(
            "src.official.parse_event"
        ) as parser, self.assertLogs("src.runtime"):
            with self.assertRaisesRegex(StopService, "observed"):
                await service.run(self.cfg, self.health, observe=True, storage=store)
        store.initialize.assert_not_called()
        parser.assert_not_called()
        api.send_text.assert_not_called()
        api.send_image.assert_not_called()
        self.assertEqual(self.health.counts["resumes"], 1)
        self.assertEqual([current.sent[0]["op"], next_link.sent[0]["op"]], [2, 6])

    async def test_C142_observer_cannot_switch_to_personal_or_probe_mode(self):
        for config, probe in ((Settings("napcat"), False), (self.cfg, True)):
            with self.assertRaises(ValueError):
                await service.run(config, self.health, observe=True, probe=probe, storage=AsyncMock())

    async def test_C213_oversized_heartbeat_setting_cannot_crash_process(self):
        ws = FakeSocket({"op": 10, "d": {"heartbeat_interval": 10**450}})
        with self.assertRaisesRegex(Disconnected, "gateway_hello"):
            await Gateway().listen(ws, "fixture", None)
        self.assertFalse(ws.sent)

    async def test_C214_out_of_order_replays_cannot_roll_back_acknowledged_position(self):
        gw = Gateway()
        gw.session = "ready"
        gw.seq = 19
        ws = FakeSocket(
            self.hello,
            {"op": 0, "s": 22, "t": "EVENT"},
            {"op": 0, "s": 20, "t": "EVENT"},
            {"op": 0, "t": "RESUMED"},
            {"op": 0, "s": 21, "t": "EVENT"},
            {"op": 7},
        )
        with self.assertRaises(Disconnected):
            await gw.listen(ws, "fixture", None)
        self.assertEqual(gw.seq, 22)

    async def test_C272_refresh_denied_while_online_closes_listener_without_retry(self):
        paths = []
        closed = asyncio.Event()
        issued = 0

        async def endpoint(req):
            nonlocal issued
            paths.append(req.url.path)
            if req.url.path == "/gateway":
                return httpx.Response(200, json={"url": "wss://fixture.qq.com"})
            if req.url.path == "/app/getAppAccessToken":
                issued += 1
                if issued == 1:
                    return httpx.Response(200, json={"access_token": "fixture", "expires_in": 7200})
                return httpx.Response(403)
            return httpx.Response(500)

        async with httpx.AsyncClient(transport=httpx.MockTransport(endpoint)) as http:
            api = OfficialAPI("1", "fixture", http)

            class Link(FakeSocket):
                async def __aenter__(link):
                    # Token refresh becomes due after the gateway has already authenticated.
                    api._until = 0
                    return link

                async def __aexit__(link, *args):
                    closed.set()
                    return False

            event = {"op": 0, "s": 2, "t": "GROUP_AT_MESSAGE_CREATE", "d": incoming(text="/help")}
            sock = Link(self.hello, self.ready, event)
            tasks = set(asyncio.all_tasks())
            with patch.object(service, "OfficialAPI", return_value=api), patch.object(
                service, "_DirectConnection", return_value=sock
            ) as connect:
                with self.assertRaisesRegex(StopService, "official_credentials_rejected"):
                    await asyncio.wait_for(service.run(self.cfg, self.health, storage=self.db), 4)
            connect.assert_called_once()
        self.assertTrue(closed.is_set())
        self.assertFalse(asyncio.all_tasks() - tasks)
        self.assertEqual(paths, ["/app/getAppAccessToken", "/gateway", "/app/getAppAccessToken"])
        self.assertEqual(self.health.state, "manual_action")
        self.assertEqual(self.health.counts["reconnects"], 0)
        self.assertEqual(self.health.counts["delivered"], 0)
        summary = runtime.health_status(self.health.path)
        self.assertEqual(summary["reason"], "official_credentials_rejected")
