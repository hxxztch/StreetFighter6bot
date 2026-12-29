"""Exercise the actual WebSocket HTTP handshake against local rejecting endpoints."""

import asyncio
import logging
import time
from http import HTTPStatus
from unittest import IsolatedAsyncioTestCase

import httpx
from websockets.asyncio.server import serve

from src import service
from src.config import Settings
from src.messaging import DeliveryError, Disconnected, Message, StopService
from src.official import OfficialAPI
from src.runtime import Health


def url(listener):
    return "ws://127.0.0.1:" + str(listener.sockets[0].getsockname()[1])


class Handshakes(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.log = logging.Logger("local_handshake_rejection")
        self.log.addHandler(logging.NullHandler())
        self.auth = []
        self.visits = 0

    async def probe(self, code, headers=None):
        async def reject(ws, req):
            self.auth.append(req.headers.get("Authorization") == "Bearer offline")
            response = ws.respond(HTTPStatus(code), "fixture")
            for key, value in (headers or {}).items():
                response.headers[key] = value
            return response

        async with serve(
            self.unexpected, "127.0.0.1", 0, process_request=reject, logger=self.log
        ) as listener:
            cfg = Settings("napcat", ws_url=url(listener), token="offline")
            await asyncio.wait_for(service.run(cfg, Health(None, "napcat"), probe=True), 8)

    async def unexpected(self, ws):
        self.visits += 1
        await ws.close()

    async def test_C226_redirect_cannot_forward_onebot_authorization(self):
        async with serve(self.unexpected, "127.0.0.1", 0) as destination:
            with self.assertRaisesRegex(StopService, "redirect_rejected"):
                await self.probe(302, {"Location": url(destination)})
        self.assertEqual(self.auth, [True])
        self.assertEqual(self.visits, 0)

    async def test_C227_handshake_rejection_respects_retry_header(self):
        with self.assertRaises(Disconnected) as failure:
            await self.probe(429, {"Retry-After": "900"})
        self.assertGreaterEqual(failure.exception.delay, 900)
        self.assertEqual(self.auth, [True])

    async def test_C228_permanent_endpoint_mistake_stops_before_reconnect(self):
        for code in (401, 403, 404, 410):
            with self.subTest(code=code), self.assertRaisesRegex(StopService, "gateway_rejected"):
                await self.probe(code)
        self.assertEqual(self.visits, 0)

    async def test_C229_temporary_handshake_unavailability_is_not_credential_failure(self):
        with self.assertRaises(Disconnected):
            await self.probe(503)
        self.assertEqual(self.auth, [True])

    async def test_C230_token_timeout_does_not_permanently_block_authorization(self):
        async def slow(req):
            return httpx.Response(408)

        async with httpx.AsyncClient(transport=httpx.MockTransport(slow)) as http:
            api = OfficialAPI("1", "fixture", http)
            with self.assertRaises(Disconnected):
                await api.token()
            with self.assertRaisesRegex(Disconnected, "cooldown"):
                await api.token()

    async def test_C231_gateway_timeout_keeps_credentials_available(self):
        async def slow(req):
            if req.url.path == "/gateway":
                return httpx.Response(408)
            return httpx.Response(200, json={"access_token": "issued", "expires_in": 7200})

        async with httpx.AsyncClient(transport=httpx.MockTransport(slow)) as http:
            api = OfficialAPI("1", "fixture", http)
            with self.assertRaises(Disconnected):
                await api.gateway()
            self.assertEqual(await api.token(), "issued")

    async def test_C232_service_unavailable_does_not_retry_earlier_than_requested(self):
        calls = []

        async def hold(req):
            calls.append(req.url.path)
            if req.url.path.startswith("/app"):
                return httpx.Response(200, json={"access_token": "issued", "expires_in": 7200})
            return httpx.Response(503, headers={"Retry-After": "1800"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(hold)) as http:
            api = OfficialAPI("1", "fixture", http)
            with self.assertRaises(Disconnected) as gateway:
                await api.gateway()
            with self.assertRaises(DeliveryError):
                await api.send_text(Message("g", "u", "n", "/help"), "ok")
            self.assertEqual(len(calls), 3)
            self.assertGreater(api._send_until - time.monotonic(), 1790)
            self.assertGreaterEqual(gateway.exception.delay, 1800)
