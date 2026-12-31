"""Several owners take the sound of one film: what they may rely on, whatever ends first or fails.

Every owner takes it as docs/protocol.md describes, with `release_audio` and `resume`, from a film
that plays with its audio device open.
"""

import asyncio
import functools
import itertools

import pytest
from bigscreen_bridge.components import Components
from bigscreen_bridge.sessions import SessionController
from component_peers import until
from test_release_audio import PLAIN, PLAY, RELEASE, FakeStremio, result
from test_sessions import Registry

AUTH = {"Authorization": "Bearer " + "a" * 48}


@pytest.fixture
async def tv(bridge):
    """Put a film behind the bridge, as its loop has seen it: `await tv(film)` gives the bridge."""
    b, _ = bridge

    async def setup(film):
        b.stremio = film
        b.sessions = SessionController(b, Registry())
        await b.sessions.observe()
        return b

    yield setup
    await until(lambda: not b.background)


async def take(b, owner, reason, resume=True):
    return await b.interruption_begin(owner, reason, release_audio=True, resume=resume)


async def command(http, name):
    """An explicit player command for the film from a paired client."""
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.send_json({"id": "user", "command": name, "app": "stremio"})
        while (frame := await asyncio.wait_for(ws.receive_json(), 5))["type"] != "result":
            pass
    assert frame["ok"], frame


@pytest.mark.parametrize("first", ["assist", "glance"])
async def test_assist_then_glance_end_in_either_order(tv, first):
    film = FakeStremio()
    b = await tv(film)
    held = {}
    for owner, reason in (("assist", "assist_speech"), ("glance", "glance_fullscreen")):
        reply = await take(b, owner, reason)
        assert reply["players"] == result(True)
        held[owner] = reply["interruption_id"]
    await b.interruption_end(held.pop(first))
    assert film.sent == [RELEASE] and film.playback == "paused" and not film.open_device
    await b.interruption_end(held.popitem()[1])
    assert film.sent == [RELEASE, PLAY] and film.playback == "playing"
    assert b.sessions.listing() == [] and b.sessions.receipts == {}


@pytest.mark.parametrize("order", list(itertools.permutations(("glance", "cast", "assist"))), ids="-".join)
async def test_glance_cast_assist_three_way(tv, order):
    film = FakeStremio()
    b = await tv(film)
    held = {}
    for owner, reason in (("glance", "glance_fullscreen"), ("cast", "mirror"), ("assist", "assist_speech")):
        reply = await take(b, owner, reason, resume=owner != "cast")
        assert reply["players"] == result(True)
        held[owner] = reply["interruption_id"]
    for owner in order:
        await b.interruption_end(held[owner])
        assert film.sent == [RELEASE] and film.playback == "paused"
    assert b.sessions.listing() == [] and b.sessions.receipts == {}


async def test_paused_with_audio_open_is_closed_and_never_resumed(tv):
    film = FakeStremio("paused", audio_open=True)
    b = await tv(film)
    reply = await take(b, "assist", "assist_speech")
    assert film.sent == [RELEASE] and not film.open_device
    assert reply["players"][0]["released"] is True
    await b.interruption_end(reply["interruption_id"])
    assert film.sent == [RELEASE] and film.playback == "paused"


@pytest.mark.parametrize("through", ["bridge", "application"])
async def test_user_play_during_takeover_is_left_alone(tv, bridge, through):
    film = FakeStremio()
    b = await tv(film)
    reply = await take(b, "glance", "glance_fullscreen")
    if through == "bridge":
        await command(bridge[1], "play")
        assert b.sessions.listing()[0]["players"] == []  # taken back at once, not when `End` looks
    else:  # with the remote, in the application itself
        film.playback, film.open_device = "playing", True
    sent = list(film.sent)
    await b.interruption_end(reply["interruption_id"])
    assert film.sent == sent == ([RELEASE, PLAY] if through == "bridge" else [RELEASE])
    assert film.playback == "playing" and film.open_device
    assert b.sessions.receipts == {} and b.sessions.listing() == []
    if through == "bridge":
        film.playback = "paused"  # later, by the viewer in the application
        await b.sessions.observe()
        assert film.sent == sent


async def test_user_pause_during_turn_stays_paused(tv, bridge):
    film = FakeStremio()
    b = await tv(film)
    reply = await take(b, "assist", "assist_speech")
    await command(bridge[1], "pause")
    await b.interruption_end(reply["interruption_id"])
    assert film.sent == [RELEASE, PLAIN] and film.playback == "paused"


async def test_content_changed_is_not_resumed(tv):
    film = FakeStremio()
    b = await tv(film)
    reply = await take(b, "assist", "assist_speech")
    film.title = "Another Film"
    await b.interruption_end(reply["interruption_id"])
    assert film.sent == [RELEASE] and film.playback == "paused"


async def test_release_not_confirmed_reports_false_within_deadline(tv):
    film = FakeStremio(stuck=True)
    b = await tv(film)
    # The bridge's own deadline, not a shorter one: callers give up after 4.5 seconds.
    reply = await asyncio.wait_for(take(b, "assist", "assist_speech"), 3.2)
    assert reply["players"] == result(False)
    assert film.sent == [RELEASE] and film.open_device
    await b.interruption_end(reply["interruption_id"])
    assert film.sent == [RELEASE, PLAY]


@pytest.mark.parametrize("resume,expected", [(True, [RELEASE, PLAY]), (False, [RELEASE])])
async def test_owner_crash_ends_with_begin_resume(tv, bus, peers, resume, expected):
    film = FakeStremio()
    b = await tv(film)
    b.components = Components(bus)
    hook = b.components.hooks["assist"]
    await hook.subscribe()
    hook.on_owner_lost = functools.partial(b.owner_lost, "assist")
    assist = await peers("assist")
    await until(lambda: b.owned("assist"))
    await take(b, "assist", "assist_speech", resume)
    assist.stop()  # its name leaves the bus without an `End`
    await until(lambda: not b.sessions.interruptions)
    await until(lambda: not b.background)
    assert film.sent == expected and b.sessions.receipts == {}


async def test_end_unknown_id_after_restart_is_a_noop(tv):
    film = FakeStremio()
    before = (await take(await tv(film), "assist", "assist_speech"))["interruption_id"]
    b = await tv(film)  # a new controller remembers nothing
    assert b.sessions.listing() == []
    film.playback, film.open_device = "playing", True  # the viewer went on watching
    after = (await take(b, "glance", "glance_fullscreen"))["interruption_id"]
    sent = list(film.sent)
    assert sent == [RELEASE, RELEASE]
    await b.interruption_end(before)
    assert film.sent == sent and film.playback == "paused"
    assert [row["id"] for row in b.sessions.listing()] == [after]
    await b.interruption_end(after)
    assert film.sent == [*sent, PLAY] and film.playback == "playing"
