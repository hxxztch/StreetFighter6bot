"""Coach transport, no live model. All replies and questions here are synthetic."""

import json
import time
from email.utils import formatdate
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import httpx
from test_commands import SID, ev

from src.ai import sf6_ai
from src.commands import Commands
from src.config import Settings
from src.messaging import UserError


class Model(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.responses = []

        async def server(req):
            self.requests.append(req)
            r = self.responses.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        self.http = httpx.AsyncClient(transport=httpx.MockTransport(server))
        self.addAsyncCleanup(self.http.aclose)
        config = patch.multiple(
            sf6_ai,
            AI_ENABLED=True,
            AI_BASE_URL="https://provider.invalid/v1",
            AI_API_KEY="synthetic-key",
            AI_MODEL="test-model",
        )
        config.start()
        self.addCleanup(config.stop)

    def api(self):
        return sf6_ai.ModelClient(self.http)

    async def test_C178_disabled_coach_and_chat_never_read_buckler_or_history(self):
        db = AsyncMock()
        db.binding.return_value = SID
        from samples import player

        players = AsyncMock()
        players.get.return_value = player()
        link_history = "模拟上下文"
        link = AsyncMock()
        link.history.return_value = link_history
        with patch.object(sf6_ai, "AI_ENABLED", False):
            bot = Commands(Settings("napcat", chat_history="group"), db, players)
            for q in ("/ai 如何拆投", "你好"):
                with self.assertRaises(UserError):
                    await bot.execute(ev(q), link)
            self.assertEqual(players.get.await_count, 0)
            self.assertEqual(link.history.await_count, 0)
            self.assertEqual(self.requests, [])

    async def test_C179_coach_request_scope_and_exact_reply_contract(self):
        answer = "先观察对手的起跳距离，再去训练模式练习对空。"
        self.responses.append(
            httpx.Response(200, json={"choices": [{"message": {"content": " " + answer + " "}}]})
        )
        with patch.object(sf6_ai, "_prompt", return_value="固定系统提示"):
            result = await sf6_ai.ask_sf6("如何对空", "对局 10 场", client=self.api())
        self.assertEqual(result, answer)
        req = self.requests[0]
        self.assertEqual(str(req.url), "https://provider.invalid/v1/chat/completions")
        self.assertEqual(req.headers["authorization"], "Bearer synthetic-key")
        body = json.loads(req.content)
        self.assertEqual(body["model"], "test-model")
        self.assertEqual(body["max_tokens"], 1500)
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user", "user"])
        self.assertIn("10 场", body["messages"][1]["content"])
        self.assertEqual(body["messages"][-1]["content"], "如何对空")

    async def test_C180_ai_denial_pauses_only_model_no_repeated_credentials(self):
        api = self.api()
        self.responses.append(httpx.Response(401, json={"error": "private-upstream-detail"}))
        for _ in range(2):
            with self.assertRaises(UserError) as err:
                await api.complete([], 1500)
            self.assertNotIn("upstream", str(err.exception))
        self.assertEqual(len(self.requests), 1)
        with self.assertRaises(UserError):
            api.ensure_available()

    async def test_C181_model_respects_retry_after(self):
        self.responses.append(httpx.Response(429, headers={"Retry-After": "90"}))
        api = self.api()
        before = time.monotonic()
        with self.assertRaises(UserError):
            await api.complete([], 900)
        with self.assertRaises(UserError):
            api.ensure_available()
        with patch.object(sf6_ai, "time") as clock:
            clock.monotonic.return_value = before + 91
            api.ensure_available()
        self.assertEqual(len(self.requests), 1)

    async def test_C182_ai_redirect_cannot_receive_token_or_more_requests(self):
        self.responses.append(httpx.Response(302, headers={"Location": "https://other.invalid/new"}))
        with self.assertRaises(UserError):
            await self.api().complete([], 900)
        self.assertEqual(len(self.requests), 1)

    async def test_C183_malformed_empty_or_oversized_answer_is_not_published(self):
        for body in [
            [],
            {},
            {"choices": []},
            {"choices": [{"message": {"content": " "}}]},
            {"choices": [{"message": {"content": ["not", "text"]}}]},
            {"choices": [{"message": {"content": "x" * 600000}}]},
        ]:
            self.responses.append(httpx.Response(200, json=body))
            with self.assertRaises(UserError):
                await self.api().complete([], 900)
        self.assertEqual(len(self.requests), 6)

    async def test_C184_ai_read_timeout_does_not_retry_or_echo_details(self):
        self.responses.append(httpx.ReadTimeout("sensitive fixture"))
        with self.assertRaises(UserError) as failed:
            await self.api().complete([], 900)
        self.assertNotIn("sensitive", str(failed.exception))
        self.assertEqual(len(self.requests), 1)

    async def test_C185_missing_frame_database_keeps_general_questions_available(self):
        with patch.object(sf6_ai, "lookup_frame_data", side_effect=OSError("data problem")), patch.object(
            sf6_ai, "load_sf6_knowledge", return_value=""
        ):
            prompt = await sf6_ai._prompt("说明", "如何立回")
        self.assertIn("说明", prompt)
        self.assertNotIn("data problem", prompt)

    async def test_C186_history_and_current_question_stay_out_of_system_prompt(self):
        self.responses.append(httpx.Response(200, json={"choices": [{"message": {"content": "示例回复"}}]}))
        with patch.object(sf6_ai, "_prompt", return_value="系统指令"):
            result = await sf6_ai.ask_chat("本轮问题", "旧内容" + "x" * 3200, client=self.api())
        self.assertEqual(result, "示例回复")
        body = json.loads(self.requests[0].content)
        self.assertEqual(body["max_tokens"], 900)
        self.assertEqual(body["messages"][0], {"role": "system", "content": "系统指令"})
        self.assertEqual(body["messages"][-1]["content"], "本轮问题")
        self.assertNotIn("旧内容", body["messages"][1]["content"])

    async def test_C215_ai_server_date_enforced_before_asking_again(self):
        self.responses.append(
            httpx.Response(429, headers={"Retry-After": formatdate(time.time() + 3600, usegmt=True)})
        )
        api = self.api()
        before = time.monotonic()
        with self.assertRaises(UserError):
            await api.complete([], 900)
        with patch.object(sf6_ai, "time") as clock:
            clock.monotonic.return_value = before + 3500
            with self.assertRaises(UserError):
                api.ensure_available()
            clock.monotonic.return_value = before + 3610
            api.ensure_available()
        self.assertEqual(len(self.requests), 1)
