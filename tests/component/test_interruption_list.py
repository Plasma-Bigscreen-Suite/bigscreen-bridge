"""The media interruptions in the state snapshot, and that clients hear about every change in them."""

import asyncio
import json
import os
import signal
from unittest.mock import AsyncMock

import aiohttp
import pytest
from bigscreen_bridge import server
from bigscreen_bridge import sessions as sessions_module
from bigscreen_bridge.sessions import EXPIRY, SessionController
from component_peers import until
from test_local import AUTH, local, start  # noqa: F401  (local is a fixture)
from test_release_audio import KEY, FakeStremio
from test_service_edges import lifecycle, until_healthy  # noqa: F401  (lifecycle is a fixture)
from test_sessions import Registry


async def frame(ws, wanted):
    """The next frame that `wanted` accepts."""
    async with asyncio.timeout(15):
        while not wanted(data := await ws.receive_json()):
            pass
    return data


def shows(rows):
    """A state frame whose interruptions make `rows` true."""
    return lambda data: data["type"] == "state" and rows(data["interruptions"])


async def ask(ws, **request):
    await ws.send_json(request)
    reply = await frame(ws, lambda data: data["type"] == "result" and data["id"] == request["id"])
    assert reply["ok"], reply
    return reply["result"]


async def film_behind(b, film):
    b.stremio = film
    b.sessions = SessionController(b, Registry())
    await b.sessions.observe()
    return b.sessions


async def test_the_key_comes_and_goes_with_the_sessions(bridge):
    b, _ = bridge
    assert b.sessions is None and "interruptions" not in b.snapshot()
    await film_behind(b, FakeStremio())
    assert b.snapshot()["interruptions"] == []


async def test_the_rows_are_those_of_list_over_the_bus(local, peers):  # noqa: F811
    b, _, call = local
    b.stremio = FakeStremio()
    for owner, options in (
        ("glance", ()),
        ("cast", ('{"release_audio": true, "resume": false}',)),
        ("assist", ('{"resume": true}',)),
    ):
        await start(b, peers, owner)
        await call("Interruptions", "Begin", owner, "why", *options)
    listed = json.loads((await call("Interruptions", "List")).body[0])
    rows = json.loads(json.dumps(b.snapshot()))["interruptions"]
    assert rows == listed
    assert [set(row) - {"id", "owner", "reason", "players"} for row in rows] == [
        set(),
        {"resume", "release_audio", "released"},
        {"resume"},
    ]
    assert rows[1]["released"] == {KEY: True, "mpris::1": None}
    assert "interruption_list" in b.snapshot()["features"]


async def test_a_client_sees_it_begin_and_end(bridge):
    b, http = bridge
    await film_behind(b, FakeStremio())
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        assert (await ws.receive_json())["interruptions"] == []
        await b.interruption_begin("glance", "camera")
        [row] = (await frame(ws, shows(bool)))["interruptions"]
        assert row == {"id": row["id"], "owner": "glance", "reason": "camera", "players": [KEY]}
        await b.interruption_end(row["id"])
        await frame(ws, shows(lambda rows: rows == []))


@pytest.mark.parametrize("release_audio", [True, False])
async def test_a_begin_that_outlasts_its_answer_is_announced_twice(bridge, monkeypatch, release_audio):
    monkeypatch.setattr(sessions_module, "RELEASE_DEADLINE", 0.05)
    monkeypatch.setattr(sessions_module, "BEGIN_DEADLINE", 0.05)
    b, http = bridge
    film = FakeStremio()
    await film_behind(b, film)
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        async with b.lock:  # an application is launching
            await b.interruption_begin("assist", "assist_speech", release_audio=release_audio)
            seen = await frame(ws, shows(bool))
            assert film.sent == [] and seen["paused_by_bridge"] == []
            if release_audio:
                assert seen["interruptions"][0]["released"] == {KEY: False}
        seen = await frame(ws, lambda data: data["paused_by_bridge"] == [KEY])
        if release_audio:
            assert seen["interruptions"][0]["released"] == {KEY: True}


async def test_the_service_announces_changes_made_between_its_reads(lifecycle, monkeypatch):  # noqa: F811
    """A device that closes late, and an interruption that expires, are nobody's command."""
    monkeypatch.setattr(sessions_module, "RELEASE_DEADLINE", 0.2)
    film, bridges = FakeStremio(stuck=True), []
    film.subscribe = AsyncMock()

    class Kept(server.Bridge):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            bridges.append(self)

    monkeypatch.setattr(server, "Bridge", Kept)
    monkeypatch.setattr(server, "StremioHook", lambda bus, enabled: film)
    task = asyncio.create_task(server.serve(lifecycle.config))
    await until_healthy(lifecycle.port)
    [b] = bridges
    await until(lambda: KEY in b.sessions.players)
    async with aiohttp.ClientSession(headers=AUTH) as session:
        ws = await session.ws_connect(f"http://127.0.0.1:{lifecycle.port}/ws")
        begun = await ask(ws, id="b", command="interrupt_begin", release_audio=True)
        assert begun["players"][0]["released"] is False
        await frame(ws, shows(lambda rows: rows and rows[0]["released"] == {KEY: False}))
        await until(lambda: not b.background and not b.sessions.lock.locked())
        film.open_device = False
        await film.refresh()  # read by something other than the service's loop
        await frame(ws, shows(lambda rows: rows and rows[0]["released"] == {KEY: True}))
        began = b.sessions.interruptions[begun["interruption_id"]]["started"]
        b.sessions.monotonic = lambda: began + EXPIRY + 1
        await frame(ws, shows(lambda rows: rows == []))
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(task, 5)
