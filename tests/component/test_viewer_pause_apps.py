"""Whose pause it was, for the applications as they are: Stremio TV has a control interface and an MPRIS
player that report together, Flimmer has no MPRIS player and publishes its state twice a second."""

import asyncio
import functools
import json
import logging
from types import SimpleNamespace

import pytest
from bigscreen_bridge import flimmer, stremio
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.mpris import ROOT, MprisRegistry
from bigscreen_bridge.sessions import SessionController
from component_peers import close, until
from dbus_next.aio import MessageBus
from dbus_next.service import ServiceInterface, method, signal
from test_viewer_pause import MPRIS_PATH, HookFilm, MprisFilm, MprisRoot, beginning

ALL = pytest.mark.parametrize("how", ["begin", "guard", "release"])


async def watched(bus, app, hook):
    """The bridge's sessions with the one application, which it has seen playing."""
    bridge = SimpleNamespace(lock=asyncio.Lock(), snapshot=lambda: {"active_app": app}, **{app: hook})
    registry = MprisRegistry(bus)
    sessions = SessionController(bridge, registry)
    registry.changed = sessions.transition
    hook.on_change = functools.partial(sessions.noticed, hook)
    await hook.subscribe()
    await registry.initialize()
    await sessions.observe()
    assert {key: player["state"] for key, player in sessions.players.items()} == {"app:" + app: "playing"}
    return sessions, registry


class StremioFilm(HookFilm):
    """Its control interface announces a change first, then its MPRIS player does."""

    repeats = False

    def __init__(self):
        super().__init__()
        self.player = MprisFilm()

    def reached(self, command):
        super().reached(command)
        if command == "pause" and self.repeats:
            self.player.emit_properties_changed({"PlaybackStatus": "Playing"})

    def change(self, state):
        super().change(state)
        self.player.change(state)


@pytest.fixture
async def stremio_tv(bus, private_bus):
    connection = await MessageBus(bus_address=private_bus).connect()
    film = StremioFilm()
    film.export(connection)
    connection.export(MPRIS_PATH, MprisRoot("Stremio TV"))
    connection.export(MPRIS_PATH, film.player)
    await connection.request_name(film.bus_name)
    await connection.request_name(ROOT + ".io.github.shreyasajj.StremioTV")
    sessions, registry = await watched(bus, "stremio", stremio.StremioHook(bus, True))
    assert [player["app"] for player in registry.players.values()] == ["stremio"]
    yield sessions, film
    await until(lambda: not sessions._tasks)
    await close(connection)


@ALL
async def test_stremio_tv_goes_on_each_time(stremio_tv, how):
    """Also when the next interruption begins at once after the last one ended."""
    sessions, film = stremio_tv
    for _ in range(3):
        film.calls.clear()
        interruption = await beginning(sessions, how)
        await asyncio.sleep(0.05)
        if how == "guard":
            film.change("paused")  # it lost the focus
        await sessions.end(interruption)
        assert film.calls[-1:] == ["play"] and film.playback == "playing"


@ALL
async def test_stremio_tv_paused_by_the_viewer_before_the_call_stays_paused(stremio_tv, how):
    sessions, film = stremio_tv
    film.change("paused")
    await sessions.end(await beginning(sessions, how))
    assert "play" not in film.calls


@pytest.mark.parametrize("hangs", [False, True])
async def test_stremio_tv_played_and_paused_again_stays_paused(stremio_tv, bus, hangs):
    sessions, film = stremio_tv
    loop = asyncio.get_running_loop()
    interruption = await sessions.begin("glance", "camera")
    await asyncio.sleep(0.05)
    if hangs:
        loop.remove_reader(bus._fd)
    film.change("playing")
    film.change("paused")
    await asyncio.sleep(0.05)
    if hangs:
        loop.add_reader(bus._fd, bus._message_reader)
        await asyncio.sleep(0.05)
    await sessions.end(interruption)
    assert film.calls == ["pause"]


@pytest.mark.parametrize("outer_first", [True, False])
async def test_a_play_of_stremio_tv_starts_nothing_under_another_interruption(stremio_tv, outer_first):
    sessions, film = stremio_tv
    order = [await sessions.begin("glance", "camera"), await sessions.begin("assist", "speech")]
    film.change("playing")
    film.change("paused")
    for interruption in order if outer_first else reversed(order):
        await sessions.end(interruption)
    assert film.calls == ["pause"]


@pytest.mark.parametrize("how", ["begin", "release"])
async def test_a_player_that_repeats_playing_as_the_bridge_pauses_it_goes_on(stremio_tv, how):
    """Nothing changed, so it is not the viewer who plays it."""
    sessions, film = stremio_tv
    film.repeats = True
    interruption = await beginning(sessions, how)
    await asyncio.sleep(0.05)
    await sessions.end(interruption)
    assert film.calls == ["pause", "play"]


async def test_a_play_that_is_read_before_it_is_announced_is_the_viewers(stremio_tv):
    """The announcement then tells nothing new, and the control interface may show the play too late."""
    sessions, film = stremio_tv
    hook, registry = sessions.bridge.stremio, sessions.mpris
    interruption = await sessions.begin("glance", "camera")
    await until(lambda: [player["state"] for player in registry.players.values()] == ["paused"])
    hook.on_change = lambda: None
    film.player.playback = "playing"
    await registry.refresh()
    film.player.change("playing")
    film.player.change("paused")
    await asyncio.sleep(0.05)
    await sessions.end(interruption)
    assert film.calls == ["pause"]


@pytest.mark.parametrize("command", ["pause", "play"])
async def test_an_application_that_does_not_answer_is_asked_once(stremio_tv, command):
    """The bridge's lock is held all the time."""
    sessions, _ = stremio_tv
    hook, asked = sessions.bridge.stremio, []
    hook.timeout = 0.6

    async def silent(payload):
        asked.append(payload)
        await asyncio.sleep(60)

    hook.transport = silent
    with pytest.raises(BridgeError):
        await hook.control("1", command)
    assert len(asked) == 1


# --- a plain MPRIS player on the bus ---------------------------------------------------------------


@pytest.fixture
async def plain(bus, private_bus):
    connection = await MessageBus(bus_address=private_bus).connect()
    film = MprisFilm()
    film.export(connection)
    await connection.request_name(film.bus_name)
    registry = MprisRegistry(bus)
    sessions = SessionController(SimpleNamespace(lock=asyncio.Lock(), snapshot=lambda: {}), registry)
    registry.changed = sessions.transition
    await registry.initialize()
    await sessions.observe()
    yield sessions, film
    await until(lambda: not sessions._tasks)
    await close(connection)


async def test_a_pause_a_player_announces_before_the_bridges_own_is_sent_is_the_viewers(plain):
    sessions, film = plain
    registry = sessions.mpris
    control, read = registry.control, registry._read

    async def paused_meanwhile(name):
        fresh = await read(name)
        registry._read = read
        film.change("paused")
        await until(lambda: registry.players[fresh["id"]]["state"] == "paused")
        return fresh

    async def controlled(key, command):
        if command == "pause":
            registry._read = paused_meanwhile
        return await control(key, command)

    registry.control = controlled
    await sessions.end(await sessions.begin("glance", "camera"))
    assert film.calls == ["pause"] and film.playback == "paused"


async def test_a_plain_player_that_does_not_answer_is_asked_once(plain):
    registry, asked = plain[0].mpris, []

    async def silent(name):
        asked.append(name)
        await asyncio.sleep(0.6)

    registry._read = silent
    with pytest.raises(BridgeError):
        await registry.control(next(iter(registry.players)), "pause")
    assert len(asked) == 1


# --- Flimmer ---------------------------------------------------------------------------------------


class FlimmerTv(ServiceInterface):
    """As the patch: published by a timer and after a command; a pause of a paused one is refused."""

    timer = True

    def __init__(self):
        super().__init__(flimmer.BUS_NAME)
        self.playback = self.published = "playing"
        self.calls = []

    def publish(self):
        if self.published != self.playback:
            self.published = self.playback
            self.StateChanged()

    @signal()
    def StateChanged(self):
        return None

    @method()
    def Execute(self, request: "s") -> "s":  # noqa: F821
        data = json.loads(request)
        reply = {"id": data["id"], "ok": True}
        if data["command"] != "get_state":
            wanted = {"pause": "paused", "play": "playing"}[data["command"]]
            if self.playback == wanted:
                return json.dumps({**reply, "ok": False, "error": {"code": "not_ready", "message": "no"}})
            self.calls.append(data["command"])
            self.playback = wanted
            self.publish()
        reply["result"] = {
            "protocol": 1,
            "ready": True,
            "content_types": ["channel"],
            "capabilities": [{"playing": "pause", "paused": "play"}[self.published]],
            "media": {"state": self.published, "content_id": "c"},
        }
        return json.dumps(reply)


@pytest.fixture
async def flimmer_tv(bus, private_bus):
    connection = await MessageBus(bus_address=private_bus).connect()
    film = FlimmerTv()
    connection.export(flimmer.OBJECT_PATH, film)
    await connection.request_name(flimmer.BUS_NAME)

    async def timer():
        while film.timer:
            film.publish()
            await asyncio.sleep(0.5)

    publishing = asyncio.create_task(timer())
    sessions, _ = await watched(bus, "flimmer", flimmer.FlimmerHook(bus, True))
    yield sessions, film
    publishing.cancel()
    await until(lambda: not sessions._tasks)
    await close(connection)


@pytest.mark.parametrize("how", ["begin", "guard"])
async def test_flimmer_goes_on(flimmer_tv, how):
    sessions, film = flimmer_tv
    for _ in range(2):
        film.calls.clear()
        interruption = await beginning(sessions, how)
        await asyncio.sleep(0.05)
        if how == "guard":
            film.playback = "paused"
            await asyncio.sleep(0.6)
        await sessions.end(interruption)
        assert film.calls[-1:] == ["play"]


@pytest.mark.parametrize("how", ["begin", "guard"])
@pytest.mark.parametrize("published", [True, False])
async def test_flimmer_paused_by_the_viewer_stays_paused_once_it_has_published_that(
    flimmer_tv, how, published
):
    """Until then, for up to half a second, the bridge cannot know: the limit docs/protocol.md states."""
    sessions, film = flimmer_tv
    film.timer = False
    film.playback = "paused"
    if published:
        film.publish()
        await asyncio.sleep(0.05)
    interruption = await beginning(sessions, how)
    await asyncio.sleep(0.05)
    film.publish()
    await sessions.end(interruption)
    assert ("play" in film.calls) == (not published)


# --- the journal -----------------------------------------------------------------------------------


async def test_the_journal_says_why_a_film_stays_paused(stremio_tv, caplog):
    sessions, film = stremio_tv
    caplog.set_level(logging.INFO, "bigscreen_bridge.sessions")
    reasons = []

    async def ended(interruption):
        caplog.clear()
        await sessions.end(interruption)
        reasons.extend(message for message in caplog.messages if "stays paused" in message)
        film.change("playing")
        await asyncio.sleep(0.05)

    interruption = await sessions.begin("glance", "secret reason", pause=False)
    film.change("paused")
    await ended(interruption)
    interruption = await sessions.begin("glance", "secret reason")
    await sessions.execute("pause_all")
    await ended(interruption)
    await ended(await sessions.begin("glance", "secret reason"))  # it is resumed: nothing to say
    assert len(reasons) == 2 and all(
        text.startswith("stremio stays paused after glance: ") for text in reasons
    )
    assert "tt1" not in caplog.text and "secret" not in caplog.text
