"""A film the viewer pauses around `Begin` or `Guard` stays paused; one that pauses itself goes on.

The film is a program of its own on a private bus: Stremio TV's control interface, or a plain MPRIS
player. The bridge hangs as a stopped process does: what is sent to it waits in its socket.
"""

import asyncio
import json

import pytest
from bigscreen_bridge.mpris import PATH as MPRIS_PATH
from bigscreen_bridge.mpris import PLAYER, ROOT, MprisRegistry
from bigscreen_bridge.sessions import SessionController
from bigscreen_bridge.stremio import BUS_NAME, OBJECT_PATH, StremioHook
from component_peers import close, until
from dbus_next import Variant
from dbus_next.aio import MessageBus
from dbus_next.constants import PropertyAccess
from dbus_next.service import ServiceInterface, dbus_property, method, signal
from test_local import local, start  # noqa: F401  (`local` is a fixture)

TAKE = '{"release_audio": true, "resume": true}'


class HookFilm(ServiceInterface):
    """Stremio TV: its control interface, with a device that only `release_audio` closes."""

    bus_name, path = BUS_NAME, OBJECT_PATH

    def __init__(self):
        super().__init__(BUS_NAME)
        self.playback, self.audio_open, self.calls = "playing", True, []

    @method()
    def Execute(self, request: "s") -> "s":  # noqa: F821
        data = json.loads(request)
        if data["command"] != "get_state":
            self.calls.append(data["command"])
            self.audio_open = data["command"] == "play" or not data.get("release_audio")
            self.change({"play": "playing", "pause": "paused"}[data["command"]])
        result = {
            "protocol": 1,
            "ready": True,
            "content_types": ["movie"],
            "capabilities": ["play", "pause", "stop", "release_audio"],
            "media": {"state": self.playback, "content_id": "tt1", "audio_open": self.audio_open},
        }
        return json.dumps({"id": data["id"], "ok": True, "result": result})

    @signal()
    def StateChanged(self):
        return None

    def change(self, state):
        self.playback = state
        self.StateChanged()

    def export(self, bus):
        bus.export(self.path, self)


class MprisRoot(ServiceInterface):
    def __init__(self):
        super().__init__(ROOT)

    @dbus_property(access=PropertyAccess.READ)
    def Identity(self) -> "s":  # noqa: F821
        return "Film"


class MprisFilm(ServiceInterface):
    """Any other player."""

    bus_name, path = ROOT + ".film", MPRIS_PATH

    def __init__(self):
        super().__init__(PLAYER)
        self.playback, self.calls = "playing", []

    @dbus_property(access=PropertyAccess.READ)
    def PlaybackStatus(self) -> "s":  # noqa: F821
        return self.playback.capitalize()

    @dbus_property(access=PropertyAccess.READ)
    def Metadata(self) -> "a{sv}":  # noqa: F722
        return {"xesam:title": Variant("s", "Film")}

    @dbus_property(access=PropertyAccess.READ)
    def CanControl(self) -> "b":  # noqa: F821
        return True

    @dbus_property(access=PropertyAccess.READ)
    def CanPause(self) -> "b":  # noqa: F821
        return True

    @dbus_property(access=PropertyAccess.READ)
    def CanPlay(self) -> "b":  # noqa: F821
        return True

    @method()
    def Pause(self):
        self.calls.append("pause")
        self.change("paused")

    @method()
    def Play(self):
        self.calls.append("play")
        self.change("playing")

    def change(self, state):
        self.playback = state
        self.emit_properties_changed({"PlaybackStatus": self.PlaybackStatus})

    def export(self, bus):
        bus.export(self.path, MprisRoot())
        bus.export(self.path, self)


@pytest.fixture(params=[HookFilm, MprisFilm], ids=["hook", "mpris"])
async def watching(request, local, peers, bus, private_bus):  # noqa: F811
    """A film the bridge has seen playing, with Glance on the bus: `(bridge, film, call)`."""
    b, _, call = local
    connection = await MessageBus(bus_address=private_bus).connect()
    film = request.param()
    film.export(connection)
    await connection.request_name(film.bus_name)
    registry = MprisRegistry(bus)
    b.stremio = StremioHook(bus, True)
    b.sessions = SessionController(b, registry)
    registry.changed = b.sessions.transition
    await b.stremio.subscribe()
    await registry.initialize()
    await b.sessions.observe()
    await start(b, peers, "glance")
    assert [player["state"] for player in b.sessions.players.values()] == ["playing"]
    yield b, film, call
    await until(lambda: not b.background)
    await close(connection)


def interruption(reply):
    text = reply.body[0]
    return json.loads(text)["interruption_id"] if text.startswith("{") else text


@pytest.mark.parametrize("member,options", [("Begin", (TAKE,)), ("Begin", ()), ("Guard", ())])
@pytest.mark.parametrize("paused", ["before", "after"])
async def test_a_film_the_viewer_pauses_while_the_bridge_hangs_stays_paused(
    watching, bus, paused, member, options
):
    b, film, call = watching
    loop = asyncio.get_running_loop()
    loop.remove_reader(bus._fd)  # the bridge hangs
    if paused == "before":
        film.change("paused")
        await asyncio.sleep(0.05)
    begin = asyncio.create_task(call("Interruptions", member, "glance", "glance_fullscreen", *options))
    await asyncio.sleep(0.05)
    if paused == "after":
        film.change("paused")
        await asyncio.sleep(0.05)
    assert not begin.done() and film.calls == []
    loop.add_reader(bus._fd, bus._message_reader)  # and goes on
    reply = await begin
    # A film that is paused already is only told to close its output.
    closed = ["pause"] if options and isinstance(film, HookFilm) else []
    assert film.calls == closed
    held = [row["players"] for row in b.sessions.listing()]
    await call("Interruptions", "End", interruption(reply))
    assert film.calls == closed and film.playback == "paused"
    assert held == [[]] and b.sessions.receipts == {}


async def test_a_film_that_plays_through_a_hang_is_paused_and_resumed(watching, bus):
    _, film, call = watching
    loop = asyncio.get_running_loop()
    loop.remove_reader(bus._fd)
    begin = asyncio.create_task(call("Interruptions", "Begin", "glance", "glance_fullscreen", TAKE))
    await asyncio.sleep(0.05)
    loop.add_reader(bus._fd, bus._message_reader)
    await call("Interruptions", "End", interruption(await begin))
    assert film.calls == ["pause", "play"] and film.playback == "playing"


@pytest.mark.parametrize("busy", [False, True])
async def test_a_film_that_pauses_itself_after_the_answer_is_resumed(watching, busy):
    """It loses the focus to the surface, which is mapped once `Guard` has answered."""
    b, film, call = watching
    if busy:  # with a slow launch; the answer does not wait for it
        await b.lock.acquire()
    reply = await call("Interruptions", "Guard", "glance", "glance_interactive")
    film.change("paused")
    if busy:
        await asyncio.sleep(0.05)
        b.lock.release()
    await call("Interruptions", "End", interruption(reply))
    assert film.calls == ["play"] and film.playback == "playing"
