"""Use incremental HTTPX responses to assert limits apply before a whole body is buffered."""

import json
import time
import unittest
from email.utils import formatdate

import httpx

from src.messaging import DeliveryError, Disconnected, Message, StopService
from src.official import OfficialAPI


class Body(httpx.AsyncByteStream):
    def __init__(self, header):
        self.reads = 0
        self.closed = False
        self.initial = json.dumps(header).encode("utf8")

    async def __aiter__(self):
        self.reads += 1
        yield self.initial
        for _ in range(16):
            self.reads += 1
            yield b" " * 65536

    async def aclose(self):
        self.closed = True


class HttpLimits(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.queue = []
        self.urls = []

        async def serve(request):
            self.urls.append(request.url.path)
            return self.queue.pop(0)

        self.http = httpx.AsyncClient(transport=httpx.MockTransport(serve))
        self.api = OfficialAPI("1", "fixture", self.http)
        self.issued = {"access_token": "fixture", "expires_in": 7200}
        self.event = Message("g", "p", "event", "/help")

    async def asyncTearDown(self):
        await self.http.aclose()

    async def test_C207_do_not_cache_an_oversized_token_response(self):
        body = Body(self.issued)
        self.queue.append(httpx.Response(200, stream=body))
        with self.assertRaises(Disconnected):
            await self.api.token()
        self.assertLess(body.reads, 13)
        self.assertTrue(body.closed)
        with self.assertRaises(Disconnected):
            await self.api.token()
        self.assertEqual(len(self.urls), 1)

    async def test_C208_oversized_reply_acknowledgement_never_replayed(self):
        body = Body({"id": "ack"})
        self.queue.extend([httpx.Response(200, json=self.issued), httpx.Response(200, stream=body)])
        with self.assertRaises(DeliveryError):
            await self.api.send_text(self.event, "message")
        self.assertTrue(body.closed)
        self.assertLess(body.reads, 13)
        self.assertEqual(len(self.urls), 2)

    async def test_C209_definitive_rejection_does_not_wait_for_untrusted_error_body(self):
        body = Body({"error": "internal diagnostic"})
        self.queue.append(httpx.Response(401, stream=body))
        with self.assertRaises(StopService):
            await self.api.token()
        self.assertEqual(body.reads, 0)
        self.assertTrue(body.closed)

    async def test_C210_server_retry_date_and_long_delay_not_truncated_to_one_hour(self):
        date = formatdate(time.time() + 7200, usegmt=True)
        for header in (date, "7200"):
            self.queue.append(httpx.Response(429, headers={"Retry-After": header}))
            api = OfficialAPI("1", "fixture", self.http)
            with self.assertRaises(Disconnected) as reason:
                await api.token()
            self.assertGreater(reason.exception.delay, 7190)
            self.assertLessEqual(reason.exception.delay, 7201)

    async def test_C211_unrecognizable_receipt_type_not_counted(self):
        self.queue.append(httpx.Response(200, json=self.issued))
        for item in (True, [1], {"value": 1}, "  "):
            self.queue.append(httpx.Response(200, json={"id": item}))
            with self.assertRaises(DeliveryError):
                await self.api.send_text(self.event, "message")

    async def test_C212_oversized_gateway_does_not_pick_unverified_endpoint(self):
        body = Body({"url": "wss://test.qq.com"})
        self.queue.extend([httpx.Response(200, json=self.issued), httpx.Response(200, stream=body)])
        with self.assertRaises(Disconnected):
            await self.api.gateway()
        self.assertTrue(body.closed)
        self.assertLess(body.reads, 13)
