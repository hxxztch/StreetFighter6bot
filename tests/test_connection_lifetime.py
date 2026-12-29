"""Local real connections. A closed socket may be in a Python cycle, but must be collectable."""

import asyncio
import gc
import json
import os
import ssl
import unittest
import weakref
from pathlib import Path
from unittest.mock import patch

import httpx
from websockets.asyncio.server import serve

from src import runtime, service
from src.config import Settings
from src.messaging import StopService


def handles():
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    pid = ctypes.windll.kernel32.GetCurrentProcess()
    n = wintypes.DWORD()
    ok = ctypes.windll.kernel32.GetProcessHandleCount(wintypes.HANDLE(pid), ctypes.byref(n))
    return int(n.value) if ok else None


class Lifetime(unittest.IsolatedAsyncioTestCase):
    async def test_C233_closed_connections_collectable_after_repeated_recovery(self):
        client_refs, server_refs, attempts, delays = [], [], [], []
        health = runtime.Health(None, "official")

        async def handler(ws):
            server_refs.append(weakref.ref(ws))
            await ws.send(json.dumps({"op": 10, "d": {"heartbeat_interval": 40000}}))
            frame = json.loads(await asyncio.wait_for(ws.recv(), 3))
            op = frame.get("op")
            attempts.append(op)
            index = len(attempts)
            if index == 6:
                await ws.send('{"op":9,"d":false}')
                await ws.wait_closed()
                return
            reply = "READY" if op == 2 else "RESUMED"
            await ws.send(json.dumps({"op": 0, "t": reply, "s": index, "d": {"session_id": "offline"}}))
            if index == 10:
                await ws.close(4914)
            elif index % 2:
                await ws.send('{"op":7}')
                await ws.wait_closed()
            else:
                await ws.close(4009)

        class Direct(service._DirectConnection):
            async def __aenter__(self):
                ws = await super().__aenter__()
                client_refs.append(weakref.ref(ws))
                return ws

        class MockAPI:
            def __init__(self, *args):
                pass

            async def token(self):
                return "offline"

            async def gateway(self):
                return gateway

        async def condensed(connect, health):
            async def pause(seconds):
                delays.append(round(seconds))
                if len(delays) > 9:
                    raise AssertionError("unexpected retry")
                await asyncio.sleep(0.01)

            return await runtime.reconnect(connect, health, sleep=pause)

        cold = handles()
        # Initializing Windows trust stores and the executor keeps process-wide handles.
        # Compare socket counts only after warming identical networking prerequisites.
        tls = await asyncio.get_running_loop().run_in_executor(None, ssl.create_default_context)
        async with httpx.AsyncClient(verify=tls, trust_env=False):
            pass
        del tls
        await asyncio.get_running_loop().run_in_executor(None, gc.collect)
        before = handles()
        tasks = set(asyncio.all_tasks())
        async with serve(handler, "127.0.0.1", 0) as server:
            gateway = "ws://127.0.0.1:" + str(server.sockets[0].getsockname()[1])
            with patch.object(service, "_DirectConnection", Direct), patch.object(
                service, "OfficialAPI", MockAPI
            ), patch.object(service, "reconnect", condensed):
                cfg = Settings("official", app_id="1", secret="fixture")
                with self.assertRaisesRegex(StopService, "gateway_rejected_4914"):
                    await asyncio.wait_for(service.run(cfg, health, observe=True), 12)
        await asyncio.sleep(0.06)
        self.assertEqual(attempts, [2, 6, 6, 6, 6, 6, 2, 6, 6, 6])
        self.assertEqual(len(delays), 9)
        self.assertEqual(health.counts["resumes"], 7)
        self.assertEqual(health.counts["sessions"], 9)
        self.assertFalse(health.counts["delivered"])
        refs = client_refs + server_refs
        self.assertEqual(len(refs), 20)
        pending = handles()
        await asyncio.get_running_loop().run_in_executor(None, gc.collect)
        alive = sum(ref() is not None for ref in refs)
        after = handles()
        remaining = len(set(asyncio.all_tasks()) - tasks)
        if os.getenv("TEST_EVIDENCE"):
            folder = Path(os.environ["TEST_EVIDENCE"]) / "C233" / os.environ["TEST_BATCH"]
            folder.mkdir(parents=True)
            record = dict(
                connections=len(attempts),
                resumes=health.counts["resumes"],
                cold=cold,
                before=before,
                pre_gc=pending,
                after_gc=after,
                retained_websockets=alive,
                extra_tasks=remaining,
            )
            (folder / "lifetime.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf8")
        self.assertEqual(alive, 0)
        self.assertEqual(remaining, 0)
