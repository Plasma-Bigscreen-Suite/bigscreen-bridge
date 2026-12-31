"""The media interruptions in the state snapshot, and that clients hear about every change in them."""

import asyncio
import contextlib
import json
from collections import OrderedDict
from unittest.mock import AsyncMock

import aiohttp
import pytest
from bigscreen_bridge import server
from bigscreen_bridge import sessions as sessions_module
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.sessions import EXPIRY, SessionController
from component_peers import until
from test_local import AUTH, local, start  # noqa: F401  (local is a fixture)
from test_release_audio import KEY, PLAIN, PLAY, FakeStremio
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


class Watched(server.Bridge):
    """The service's bridge: counts its passes, and changes things between two of them."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passes, self.between = 0, None

    async def check_app_volumes(self):
        """The last thing a pass awaits before it compares what clients know."""
        await super().check_app_volumes()
        self.passes += 1
        if self.between:
            # Runs when the pass next waits: after the comparison, before the next pass reads.
            asyncio.get_running_loop().call_soon(self.between)
            self.between = None

    async def quiet(self):
        """Two whole passes with nothing left in the background."""
        await until(lambda: not self.background)
        after = self.passes + 3  # the one under way may have started before
        await until(lambda: self.passes >= after)


@pytest.fixture
async def service(lifecycle, monkeypatch):  # noqa: F811
    """The real service with a film whose device stays open: its bridge, the film and a client."""
    monkeypatch.setattr(sessions_module, "RELEASE_DEADLINE", 0.2)
    monkeypatch.setattr(server, "FAST_POLL", 0.05)
    film, bridges = FakeStremio(stuck=True), []
    film.subscribe = AsyncMock()

    def watched(*args, **kwargs):
        bridges.append(Watched(*args, **kwargs))
        return bridges[0]

    monkeypatch.setattr(server, "Bridge", watched)
    monkeypatch.setattr(server, "StremioHook", lambda bus, enabled: film)
    task = asyncio.create_task(server.serve(lifecycle.config))
    try:
        await until_healthy(lifecycle.port)
        await until(lambda: KEY in bridges[0].sessions.players)
        async with (
            aiohttp.ClientSession(headers=AUTH) as session,
            session.ws_connect(f"http://127.0.0.1:{lifecycle.port}/ws") as ws,
        ):
            yield bridges[0], film, ws
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def frames_before_reply(ws, request_id):
    """Every frame sent before the answer to a request made now."""
    frames = []
    await ws.send_json({"id": request_id, "command": "get_state"})
    while (data := await asyncio.wait_for(ws.receive_json(), 5)).get("id") != request_id:
        frames.append(data)
    return frames


async def test_the_service_announces_changes_made_between_its_passes(service):
    """A device that closes late, and an interruption that expires, are nobody's command."""
    b, film, ws = service
    begun = await ask(ws, id="b", command="interrupt_begin", release_audio=True)
    assert begun["players"][0]["released"] is False
    await b.quiet()
    assert (await frames_before_reply(ws, "q1"))[-1]["interruptions"][0]["released"] == {KEY: False}

    def closes():
        film.open_device = False
        film.state = film.accept(film.report())

    b.between = closes
    await frame(ws, shows(lambda rows: rows and rows[0]["released"] == {KEY: True}))
    await b.quiet()
    await frames_before_reply(ws, "q2")
    began = b.sessions.interruptions[begun["interruption_id"]]["started"]
    b.between = lambda: setattr(b.sessions, "monotonic", lambda: began + EXPIRY + 1)
    await frame(ws, shows(lambda rows: rows == []))


async def test_nothing_changed_means_no_further_frame(service):
    b, _, ws = service
    await ask(ws, id="b", command="interrupt_begin", release_audio=True)
    await b.quiet()
    assert (await frames_before_reply(ws, "settled"))[-1]["interruptions"]
    await b.quiet()
    assert await frames_before_reply(ws, "later") == []


@pytest.mark.parametrize("resume", [{}, {"resume": True}])
@pytest.mark.parametrize("owner,at_begin", [("glance", None), ("cast", False)])
async def test_a_client_cannot_end_what_a_component_holds(bridge, owner, at_begin, resume):
    b, http = bridge
    film = FakeStremio()
    sessions = await film_behind(b, film)
    theirs = (await b.interruption_begin(owner, "why", resume=at_begin))["interruption_id"]
    before = sessions.listing()
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        for request in ({"id": "x1", "interruption_id": theirs}, {"id": "x2", "interruption_id": "unknown"}):
            assert await ask(ws, command="interrupt_end", **request, **resume) == {}
        assert sessions.listing() == before and film.sent == [PLAIN]
        mine = await ask(ws, id="m1", command="interrupt_begin")
        assert await ask(ws, id="m2", command="interrupt_end", **mine, **resume) == {}
    assert sessions.listing() == before and film.sent == [PLAIN]  # still held by the component
    await b.interruption_end(theirs)  # what the local `End` calls
    assert sessions.listing() == []
    assert film.sent == ([PLAIN] if at_begin is False else [PLAIN, PLAY])


async def test_a_client_ends_its_own_and_the_film_goes_on(bridge):
    b, http = bridge
    film = FakeStremio()
    await film_behind(b, film)
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        mine = await ask(ws, id="m1", command="interrupt_begin")
        assert await ask(ws, id="m2", command="interrupt_end", **mine) == {}
    assert b.sessions.listing() == [] and film.sent == [PLAIN, PLAY]


async def test_the_65th_interruption_is_refused(local, peers):  # noqa: F811
    b, http, call = local
    await start(b, peers, "glance")
    ids = [(await b.interruption_begin("glance", "controls", False))["interruption_id"] for _ in range(64)]
    before = b.sessions.listing()

    async def refused(ws, request_id):
        for member, *options in (("Begin",), ("Guard",), ("Begin", '{"release_audio": true}')):
            reply = await call("Interruptions", member, "glance", "one more", *options)
            assert reply.error_name == "org.bigscreen.Bridge.Error.Busy"
        await ws.send_json({"id": request_id, "command": "interrupt_begin"})
        reply = await frame(ws, lambda data: data.get("id") == request_id)
        assert reply["error"]["code"] == "busy"

    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await refused(ws, "r1")
        # A malformed request is still told so.
        reply = await call("Interruptions", "Begin", "glance", "r" * 129)
        assert reply.error_name == "org.freedesktop.DBus.Error.InvalidArgs"
        assert b.sessions.listing() == before and [row["id"] for row in before] == ids
        assert b.sessions.mpris.calls == []
        await call("Interruptions", "End", ids[0])
        mine = await ask(ws, id="n1", command="interrupt_begin")
        assert [row["id"] for row in b.sessions.listing()] == [*ids[1:], mine["interruption_id"]]
        await refused(ws, "r2")


async def test_expired_interruptions_make_room(bridge):
    b, _ = bridge
    sessions = await film_behind(b, FakeStremio("idle", audio_open=False))
    for _ in range(64):
        await sessions.begin("glance", "controls", pause=False)
    now = sessions.monotonic()
    sessions.monotonic = lambda: now + EXPIRY + 1
    again = await sessions.begin("glance", "controls", pause=False)
    assert [row["id"] for row in sessions.listing()] == [again]


async def test_home_assistant_leaves_room_for_the_television(local, peers):  # noqa: F811
    """A client that begins interruptions and never ends them cannot lock the components out."""
    b, http, call = local
    await start(b, peers, "glance")

    async def refused(ws, request_id):
        before = b.sessions.listing()
        await ws.send_json({"id": request_id, "command": "interrupt_begin"})
        reply = await frame(ws, lambda data: data.get("id") == request_id)
        assert reply["error"]["code"] == "busy"
        published = {"id": request_id, "command": "interrupt_begin", "release_audio": True}
        reply = await b.handle(json.dumps(published), OrderedDict(), transport="mqtt")
        assert reply["error"]["code"] == "busy"
        assert b.sessions.listing() == before

    async with http.ws_connect("/ws", headers=AUTH) as ws:
        mine = [await ask(ws, id=f"b{n}", command="interrupt_begin") for n in range(16)]
        await refused(ws, "r1")
        begun = await call("Interruptions", "Begin", "glance", "camera")
        assert begun.error_name is None
        await ask(ws, id="e1", command="interrupt_end", **mine[0])
        await ask(ws, id="b16", command="interrupt_begin")
        await refused(ws, "r2")
    owners = [row["owner"] for row in b.sessions.listing()]
    assert owners.count("home_assistant") == 16 and owners.count("glance") == 1


async def test_the_cap_of_all_owners_holds_beside_home_assistants_own(bridge):
    b, _ = bridge
    sessions = await film_behind(b, FakeStremio("idle", audio_open=False))
    for owner, count in (("home_assistant", 15), ("glance", 49)):
        for _ in range(count):
            await sessions.begin(owner, "controls", pause=False)
    for owner in ("home_assistant", "glance", "assist"):
        with pytest.raises(BridgeError) as caught:
            await sessions.begin(owner, "controls", pause=False)
        assert caught.value.code == "busy"
    assert len(sessions.listing()) == 64


async def test_expired_interruptions_of_home_assistant_make_room(bridge):
    b, _ = bridge
    sessions = await film_behind(b, FakeStremio("idle", audio_open=False))
    for _ in range(16):
        await sessions.begin("home_assistant", "", pause=False)
    now = sessions.monotonic()
    sessions.monotonic = lambda: now + EXPIRY + 1
    again = await sessions.begin("home_assistant", "", pause=False)
    assert [row["id"] for row in sessions.listing()] == [again]
