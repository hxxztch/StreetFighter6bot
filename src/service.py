"""Wire the selected connection to the shared service. Only one transport runs at a time."""

import asyncio
import inspect
import ssl
from contextlib import AsyncExitStack

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from src.ai.sf6_ai import ModelClient
from src.buckler.browser import BrowserProfiles
from src.buckler.client import BucklerClient, PlayerService
from src.commands import Commands
from src.database import db
from src.http_policy import retry_delay
from src.messaging import Disconnected, StopService
from src.napcat import NapCat
from src.official import Gateway, OfficialAPI
from src.runtime import Admission, Dispatcher, classify_close, reconnect


class _DirectConnection(connect):
    def process_redirect(self, exc):
        # Both the gateway identity and OneBot Authorization header must stay on the selected host.
        return exc


async def _with_workers(dispatcher, routine):
    """The official REST workers outlive individual WebSocket sessions."""
    dispatcher.start()
    listener = asyncio.create_task(routine)
    try:
        done, _ = await asyncio.wait([listener, dispatcher.fatal], return_when=asyncio.FIRST_COMPLETED)
        if dispatcher.fatal in done:
            raise dispatcher.fatal.result()
        await listener
    finally:
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)
        await dispatcher.close()


async def run(settings, health, *, probe=False, observe=False, storage=db):
    """An observer uses the actual gateway and reconnect policy with no business dependencies."""
    if observe and (probe or settings.transport != "official"):
        raise ValueError("observe requires a single official transport")
    serve_messages = not (probe or observe)
    tls = await asyncio.get_running_loop().run_in_executor(None, ssl.create_default_context)
    admission = None
    gateway = Gateway(full=settings.full_messages, self_id=settings.expected_self)
    async with AsyncExitStack() as resources:

        def client():
            return httpx.AsyncClient(
                verify=tls,
                trust_env=False,
                follow_redirects=False,
                timeout=15,
                limits=httpx.Limits(max_connections=6, max_keepalive_connections=3),
            )

        api = None
        if settings.transport == "official":
            api = OfficialAPI(
                settings.app_id, settings.secret, await resources.enter_async_context(client())
            )
            if serve_messages:
                api.counters = health.counts
        app = None
        if serve_messages:
            admission = Admission(await storage.recent_messages())
            # Only the official server can renew a live session. Never launch a login browser here.
            upstream = BucklerClient(await resources.enter_async_context(client()), rotate=True)
            # No browser process is started until the owner has verified this route.
            browser = BrowserProfiles()
            resources.push_async_callback(browser.close)
            players = PlayerService(upstream, storage, live=True, browser=browser)
            resources.push_async_callback(players.close)
            model = ModelClient(await resources.enter_async_context(client()))
            app = Commands(settings, storage, players, model=model)
            resources.push_async_callback(app.close)

        dispatcher = (
            Dispatcher(app, api, health, admission, can_reply=api.can_reply)
            if api and serve_messages
            else None
        )

        def ready():
            health.counts["sessions"] += 1
            if api and gateway.resumed:
                health.counts["resumes"] += 1
            health.set("online")

        def onebot_status(state):
            health.set(state)
            health.beat()

        pinned_account = settings.expected_self

        async def channel():
            nonlocal pinned_account
            url = await api.gateway() if api else settings.ws_url
            options = dict(open_timeout=12, close_timeout=5, max_size=4 * 1024 * 1024, max_queue=32)
            if "proxy" in inspect.signature(connect).parameters:
                options["proxy"] = None
            if url.startswith("wss:"):
                options["ssl"] = tls
            if api:
                options["ping_interval"] = None
                token = await api.token()
            else:
                options.update(
                    ping_interval=25,
                    ping_timeout=15,
                    additional_headers={"Authorization": "Bearer " + settings.token},
                )
            try:
                async with _DirectConnection(url, **options) as ws:
                    if api:
                        await gateway.listen(
                            ws,
                            token,
                            dispatcher.submit if dispatcher else None,
                            ready=ready,
                            probe=probe,
                            heartbeat=health.beat,
                        )
                    else:
                        link = NapCat(ws, expected_self=pinned_account, status=onebot_status)
                        if probe:
                            await link.listen(None, ready=ready, probe=True)
                            return
                        # OneBot receipts are bound to this one socket. Never move them to a new connection.
                        current = Dispatcher(
                            app, link, health, admission, can_reply=lambda msg, media: link.online
                        )
                        try:
                            await _with_workers(current, link.listen(current.submit, ready=ready))
                        finally:
                            pinned_account = pinned_account or link.self_id
                            await app.close()
            except ConnectionClosed as exc:
                code = exc.rcvd.code if exc.rcvd else 1006
                expired = bool(api and code == 4004 and api.expired(token))
                classify_close(code, gateway if api else None, expired=expired)
            except InvalidStatus as exc:
                code = exc.response.status_code
                if 300 <= code < 400:
                    raise StopService("gateway_redirect_rejected") from None
                if code == 429:
                    raise Disconnected("gateway_limited", retry_delay(exc.response, minimum=60)) from None
                if code == 408 or code >= 500:
                    delay = retry_delay(exc.response, default=5, minimum=5)
                    raise Disconnected("gateway_unavailable", delay) from None
                classify_close(code)
            except InvalidHandshake:
                raise Disconnected("handshake_failed") from None
            except ssl.SSLCertVerificationError:
                raise StopService("gateway_tls_invalid") from None

        if probe:
            await asyncio.wait_for(channel(), 55)
            return
        writer = asyncio.create_task(health.maintain())
        try:
            task = reconnect(channel, health)
            if dispatcher:
                await _with_workers(dispatcher, task)
            else:
                await task
        except StopService as error:
            health.set("manual_action", str(error))
            raise
        finally:
            writer.cancel()
            await asyncio.gather(writer, return_exceptions=True)
            if health.state != "manual_action":
                health.set("stopped")
