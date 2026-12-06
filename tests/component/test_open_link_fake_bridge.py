"""`bigscreen-bridge-open` against a stand-in bridge WebSocket: a bridge that is still
starting, one that refuses the handshake, and replies that are not the acknowledgement."""

import asyncio
import json
import os

import pytest
from aiohttp import web
from bigscreen_bridge import open_link
from bigscreen_bridge.adapters import BridgeError

URI = "bigscreen://couchside"


def config(tmp_path, port):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"token": "a" * 48, "device_id": "d", "host": "127.0.0.1", "port": port}))
    os.chmod(path, 0o600)
    return path


def fake_bridge(mode, seen):
    """A /ws endpoint that greets, then answers the open_uri request according to `mode`."""

    async def ws(request):
        if mode == "forbidden":
            raise web.HTTPForbidden()
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        await socket.send_json({"type": "hello"})
        message = await socket.receive_json()
        seen.append(message)
        if mode == "binary":
            await socket.send_bytes(b"\x00")
        elif mode == "close":
            await socket.close()
        else:
            await socket.send_json({"id": "someone-else", "ok": True, "result": {"app": "wrong"}})
            await socket.send_json({"id": message["id"], "ok": True, "result": {"app": "couchside"}})
        await asyncio.sleep(0)
        return socket

    app = web.Application()
    app.router.add_get("/ws", ws)
    return app


async def test_waits_for_a_bridge_that_is_still_starting_and_skips_other_replies(unused_tcp_port, tmp_path):
    port, seen = unused_tcp_port, []
    runner = web.AppRunner(fake_bridge("ok", seen))
    await runner.setup()

    async def start_later():
        await asyncio.sleep(0.5)  # the opener retries while nothing listens yet
        await web.TCPSite(runner, "127.0.0.1", port).start()

    starting = asyncio.create_task(start_later())
    try:
        assert await open_link.open_uri(URI, config(tmp_path, port)) == {"app": "couchside"}
        assert seen[0]["command"] == "open_uri" and seen[0]["uri"] == URI
    finally:
        await starting
        await runner.cleanup()


@pytest.mark.parametrize("mode", ["binary", "close"])
async def test_a_bridge_that_goes_away_before_acknowledging(aiohttp_server, tmp_path, mode):
    seen = []
    server = await aiohttp_server(fake_bridge(mode, seen))
    with pytest.raises(BridgeError, match="disconnected before acknowledging") as caught:
        await open_link.open_uri(URI, config(tmp_path, server.port))
    assert caught.value.code == "disconnected" and len(seen) == 1


async def test_a_handshake_refused_for_another_reason_is_passed_on(aiohttp_server, tmp_path):
    server = await aiohttp_server(fake_bridge("forbidden", []))
    with pytest.raises(open_link.aiohttp.WSServerHandshakeError) as caught:
        await open_link.open_uri(URI, config(tmp_path, server.port))
    assert caught.value.status == 403
