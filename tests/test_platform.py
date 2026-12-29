"""API failure isolation, credentials, side-effecting requests and cooldown boundaries."""

import asyncio
from unittest import IsolatedAsyncioTestCase

import httpx

from src.messaging import DeliveryError, Disconnected, Message, StopService
from src.official import OfficialAPI


class Platform(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.queue = []
        self.calls = []

        async def perform(request):
            self.calls.append(request.url.path)
            response = self.queue.pop(0)
            if isinstance(response, BaseException):
                raise response
            return response

        self.client = httpx.AsyncClient(transport=httpx.MockTransport(perform))
        self.api = OfficialAPI("123", "fixture-secret", self.client)
        self.event = Message("g", "p", "m", "/help")
        self.issued = httpx.Response(200, json={"access_token": "abc", "expires_in": 7200})

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_C166_bad_credentials_stop_all_waiting_callers_after_one_request(self):
        self.queue.append(httpx.Response(401, json={"message": "not safe to log"}))
        attempts = await asyncio.gather(*(self.api.token() for _ in range(15)), return_exceptions=True)
        self.assertTrue(all(isinstance(err, StopService) and "safe" not in str(err) for err in attempts))
        self.assertEqual(len(self.calls), 1)

    async def test_C167_token_rate_limit_respects_retry_after_for_every_waiter(self):
        self.queue.append(httpx.Response(429, headers={"Retry-After": "120"}))
        with self.assertRaises(Disconnected) as wait:
            await self.api.token()
        self.assertGreaterEqual(wait.exception.delay, 120)
        with self.assertRaises(Disconnected) as held:
            await self.api.token()
        self.assertGreater(held.exception.delay, 115)
        self.assertEqual(len(self.calls), 1)

    async def test_C168_invalid_or_incomplete_success_envelopes_are_recoverable(self):
        for invalid in (
            httpx.Response(200, text="<html></html>"),
            httpx.Response(200, json=[]),
            httpx.Response(200, json={"access_token": "ok", "expires_in": 0}),
            httpx.Response(200, json={"access_token": "ok", "expires_in": "invalid"}),
            httpx.Response(503),
        ):
            self.queue.append(invalid)
            with self.assertRaises(Disconnected):
                await OfficialAPI("1", "sample", self.client).token()

    async def test_C169_malformed_gateway_destination_does_not_escape_as_library_error(self):
        self.queue.append(self.issued)
        for url in (
            "wss://[bad",
            "wss://good.qq.com:bad",
            "wss://evil.qq.com:1234",
            "wss://qq.com.evil.dev",
            "wss://x@good.qq.com",
            "wss://host.qq.com/a\nb",
            "wss://host.qq.com/x#fragment",
        ):
            self.queue.append(httpx.Response(200, json={"url": url}))
            with self.assertRaises(StopService):
                await self.api.gateway()

    async def test_C170_failed_image_upload_never_sends_media_message(self):
        self.queue.extend([self.issued, httpx.Response(200, json={"result": "ok"})])
        with self.assertRaisesRegex(DeliveryError, "upload_unconfirmed"):
            await self.api.send_image(self.event, b"image")
        self.assertEqual(self.calls, ["/app/getAppAccessToken", "/v2/groups/g/files"])

    async def test_C171_transport_failure_pauses_unconfirmed_rest_posts_without_replay(self):
        self.queue.extend([self.issued, httpx.ReadTimeout("sensitive synthetic response")])
        for _ in range(2):
            with self.assertRaises(DeliveryError) as failed:
                await self.api.send_text(self.event, "message")
            self.assertNotIn("synthetic", str(failed.exception))
        self.assertEqual(len(self.calls), 2)

    async def test_C172_unauthorized_post_invalidates_only_the_next_event_token(self):
        self.queue.extend(
            [self.issued, httpx.Response(401), self.issued, httpx.Response(200, json={"id": "ack"})]
        )
        with self.assertRaises(DeliveryError):
            await self.api.send_text(self.event, "reply")
        self.assertEqual(len(self.calls), 2)
        with self.assertRaisesRegex(DeliveryError, "cooldown"):
            await self.api.send_text(self.event, "reply")
        self.api._send_until = 0
        await self.api.send_text(Message("g", "p", "next", "/help"), "answer")
        self.assertEqual(self.calls, ["/app/getAppAccessToken", "/v2/groups/g/messages"] * 2)

    async def test_C173_unconfirmed_or_missing_receipt_is_never_success(self):
        self.queue.append(self.issued)
        for bad in (
            httpx.Response(200, text="[]"),
            httpx.Response(200, json={"code": "bad"}),
            httpx.Response(200, json={"id": ""}),
            httpx.Response(200, json={"code": 0}),
        ):
            self.queue.append(bad)
            with self.assertRaises(DeliveryError):
                await self.api.send_text(self.event, "body")
        self.assertEqual(len(self.calls), 5)

    async def test_C174_gateway_permission_and_transient_failures_have_distinct_outcomes(self):
        self.queue.append(self.issued)
        for item, exc in [
            (httpx.Response(403), StopService),
            (httpx.Response(429), Disconnected),
            (httpx.Response(502), Disconnected),
            (httpx.ConnectError("fixture"), Disconnected),
            (httpx.Response(200, text="maintenance"), Disconnected),
        ]:
            self.queue.append(item)
            with self.assertRaises(exc):
                await self.api.gateway()

    async def test_C175_response_side_channel_and_scope_rejected_before_request(self):
        for event in [
            Message("../other", "v", "key", "text"),
            Message("u", "v", "key", "text", direct=True),
            Message("ok", "v", "", "text"),
        ]:
            with self.assertRaisesRegex(DeliveryError, "invalid_destination"):
                await self.api.send_text(event, "no")
        self.assertFalse(self.calls)

    async def test_C176_network_token_errors_do_not_cause_a_per_worker_request_stampede(self):
        self.queue.append(httpx.ConnectTimeout("upstream"))
        out = await asyncio.gather(*(self.api.token() for _ in range(32)), return_exceptions=True)
        self.assertTrue(all(isinstance(e, Disconnected) for e in out))
        self.assertEqual(len(self.calls), 1)

    async def test_C177_broken_token_header_and_implausible_lifetime_are_blocked(self):
        for token, ttl in [("line\nbreak", 100), ("无效", 7200), ("ok", "9" * 440)]:
            self.queue.append(httpx.Response(200, json={"access_token": token, "expires_in": ttl}))
            with self.assertRaises((StopService, Disconnected)):
                await OfficialAPI("12", "fixture", self.client).token()

    async def test_C251_image_permission_hold_scoped_to_group_and_method(self):
        self.queue.extend(
            [
                self.issued,
                httpx.Response(403),
                httpx.Response(200, json={"id": "ok"}),
                httpx.Response(200, json={"file_info": "second"}),
                httpx.Response(200, json={"id": "other"}),
            ]
        )
        with self.assertRaises(DeliveryError):
            await self.api.send_image(self.event, b"png")
        with self.assertRaisesRegex(DeliveryError, "cooldown"):
            await self.api.send_image(Message("g", "p", "next", "/card"), b"png")
        await self.api.send_text(Message("g", "p", "help", "/help"), "text")
        await self.api.send_image(Message("other", "p", "image", "/dashboard"), b"png")
        self.assertEqual(
            self.calls[1:],
            [
                "/v2/groups/g/files",
                "/v2/groups/g/messages",
                "/v2/groups/other/files",
                "/v2/groups/other/messages",
            ],
        )

    async def test_C252_message_permission_hold_blocks_upload_but_not_direct_peer(self):
        self.queue.extend(
            [
                self.issued,
                httpx.Response(403, headers={"Retry-After": "500"}),
                httpx.Response(200, json={"id": "direct"}),
            ]
        )
        with self.assertRaises(DeliveryError):
            await self.api.send_text(self.event, "text")
        with self.assertRaisesRegex(DeliveryError, "cooldown"):
            await self.api.send_image(self.event, b"png")
        await self.api.send_text(Message("g", "g", "dm", "/help", direct=True), "text")
        self.assertEqual(self.calls[1:], ["/v2/groups/g/messages", "/v2/users/g/messages"])

    async def test_C253_old_unauthorized_reply_does_not_invalidate_a_new_token(self):
        received, finish = asyncio.Event(), asyncio.Event()
        issued = []

        async def race(req):
            if req.url.path.startswith("/app"):
                issued.append("t" + str(len(issued)))
                return httpx.Response(200, json={"access_token": issued[-1], "expires_in": 7200})
            received.set()
            await finish.wait()
            return httpx.Response(401)

        async with httpx.AsyncClient(transport=httpx.MockTransport(race)) as client:
            api = OfficialAPI("1", "sample", client)
            prior = asyncio.create_task(api.send_text(self.event, "text"))
            await asyncio.wait_for(received.wait(), 1)
            api._until = 0
            new = await api.token()
            finish.set()
            with self.assertRaises(DeliveryError):
                await prior
            self.assertEqual(await api.token(), new)
            self.assertEqual(len(issued), 2)
