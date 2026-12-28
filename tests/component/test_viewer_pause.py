"""A film the viewer pauses around `Begin` or `Guard` stays paused; one that pauses itself goes on.

The film is a program of its own on a private bus: Stremio TV's control interface, a plain MPRIS
player, or VacuumTube, whose control socket trails its MPRIS player. Most tests have the bridge in this
process, where it hangs by not reading its socket. In the last ones it is a process of its own
(bridge_process.py) that is really stopped.
"""

import asyncio
import functools
import json
import os
import signal as signals
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from bigscreen_bridge.mpris import PATH as MPRIS_PATH
from bigscreen_bridge.mpris import PLAYER, ROOT, MprisRegistry
from bigscreen_bridge.sessions import SessionController
from bigscreen_bridge.stremio import BUS_NAME, OBJECT_PATH, StremioHook
from bigscreen_bridge.vacuumtube import VacuumTubeHook
from component_peers import close, until
from dbus_next import Message, MessageType, Variant
from dbus_next.aio import MessageBus
from dbus_next.constants import PropertyAccess
from dbus_next.service import ServiceInterface, dbus_property, method, signal
from test_local import execute, local, start  # noqa: F401  (`local` is a fixture)

TAKE = '{"release_audio": true, "resume": true}'


class Film:
    """What both kinds share: the viewer may pause right after a given read of the bridge, or while
    the bridge's own pause is on its way."""

    pause_after = None
    pause_first = False

    def reached(self, command):
        if self.pause_first and command == "pause":
            self.pause_first = False
            self.change("paused")

    def read(self):
        if self.pause_after is not None:
            self.pause_after -= 1
            if self.pause_after == 0:
                self.pause_after = None
                asyncio.get_running_loop().call_soon(self.change, "paused")


class HookFilm(Film, ServiceInterface):
    """Stremio TV: its control interface, with a device that only `release_audio` closes."""

    bus_name, path = BUS_NAME, OBJECT_PATH

    def __init__(self):
        super().__init__(BUS_NAME)
        self.playback, self.audio_open, self.calls = "playing", True, []

    @method()
    def Execute(self, request: "s") -> "s":  # noqa: F821
        data = json.loads(request)
        if data["command"] != "get_state":
            self.reached(data["command"])
            self.calls.append(data["command"])
            self.audio_open = data["command"] == "play" or not data.get("release_audio")
            self.change({"play": "playing", "pause": "paused"}[data["command"]])
        else:
            self.read()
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
    def __init__(self, identity="Film"):
        super().__init__(ROOT)
        self.identity = identity

    @dbus_property(access=PropertyAccess.READ)
    def Identity(self) -> "s":  # noqa: F821
        return self.identity


class MprisFilm(Film, ServiceInterface):
    """Any other player."""

    bus_name, path = ROOT + ".film", MPRIS_PATH

    def __init__(self):
        super().__init__(PLAYER)
        self.playback, self.calls = "playing", []

    @dbus_property(access=PropertyAccess.READ)
    def PlaybackStatus(self) -> "s":  # noqa: F821
        self.read()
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
        self.reached("pause")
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
    b.stremio.on_change = functools.partial(b.sessions.noticed, b.stremio)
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
    await asyncio.sleep(0.05)  # until the surface is mapped and has the focus
    film.change("paused")
    if busy:
        await asyncio.sleep(0.05)
        b.lock.release()
    await call("Interruptions", "End", interruption(reply))
    assert film.calls == ["play"] and film.playback == "playing"


# --- the moment of the viewer's pause ------------------------------------------------------------

CALLS = {"Begin": ("Begin",), "Guard": ("Guard",), "Begin+release": ("Begin", TAKE)}
STAYS = "stays paused"
# Why a film is played at the end although the viewer pressed pause.
CONTRACT = "after the answer it looks like a film that lost the focus, which has to go on"
ROUND_TRIP = "the bridge's own pause is on its way already"
NOTHING = "the film was paused already, so the application has nothing to tell"
BEGINS, ALL = ("Begin", "Begin+release"), tuple(CALLS)
MOMENTS = [
    # when, through what, which calls, at `End`
    ("before the call", "application", ALL, STAYS),
    ("before the call", "bridge", ALL, STAYS),
    ("while it reads, before the answer", "application", ALL, STAYS),
    ("while it reads, before the answer", "bridge", ALL, STAYS),
    ("while it waits for a launch, before the answer", "application", ALL, STAYS),
    ("while it waits for a launch, before the answer", "bridge", ALL, STAYS),
    ("while it waits for a launch, after the answer", "application", ALL, CONTRACT),
    ("while it waits for a launch, after the answer", "bridge", ALL, STAYS),
    ("after its first read", "application", ALL, STAYS),
    ("after its last read", "application", ("Guard",), STAYS),
    ("while its pause is on its way", "application", BEGINS, ROUND_TRIP),
    ("after its pause", "application", BEGINS, NOTHING),
    ("after its pause", "bridge", BEGINS, STAYS),
    ("after its pause, played first", "application", BEGINS, STAYS),
    ("after the answer", "application", ("Guard",), CONTRACT),
    ("after the answer", "bridge", ("Guard",), STAYS),
]


async def slow_player(address, seconds):
    """Another MPRIS player, which takes its time to answer; `quick()` ends that."""
    connection = await MessageBus(bus_address=address).connect()
    quick = asyncio.Event()

    def answer(message):
        if message.message_type != MessageType.METHOD_CALL:
            return None
        reply = Message.new_error(message, "org.example.Error", "no")
        asyncio.get_running_loop().call_later(0 if quick.is_set() else seconds, connection.send, reply)
        return True

    connection.add_message_handler(answer)
    await connection.request_name(ROOT + ".slow")
    return connection, quick.set


@pytest.mark.parametrize(
    "when,through,member,at_end",
    [(when, through, member, at_end) for when, through, members, at_end in MOMENTS for member in members],
)
async def test_the_moment_of_the_viewers_pause(watching, private_bus, when, through, member, at_end):
    b, film, call = watching
    loop = asyncio.get_running_loop()
    deadline = 3 if member == "Begin+release" else 1

    async def viewer_pauses():
        if through == "application":
            film.change("paused")
        elif isinstance(film, HookFilm):
            assert (await execute(call, {"id": "p", "command": "pause", "app": "stremio"}))["ok"]
        else:
            await b.execute({"id": "p", "command": "pause_all"})

    def begin():
        name, *options = CALLS[member]
        return asyncio.create_task(call("Interruptions", name, "glance", "why", *options))

    slow = None
    started = loop.time()
    if when == "before the call":
        await viewer_pauses()
        taking = begin()
    elif when.startswith("while it reads"):
        slow, quick = await slow_player(private_bus, deadline + 0.2)  # it must not hold up the answer
        started = loop.time()
        taking = begin()
        await asyncio.sleep(0.3)
        pausing = asyncio.create_task(viewer_pauses())
    elif when.startswith("while it waits"):
        await b.lock.acquire()
        taking = begin()
        await asyncio.sleep(deadline + 0.2 if when.endswith("after the answer") else 0.3)
        pausing = asyncio.create_task(viewer_pauses())
        await asyncio.sleep(0.1)
        if not when.endswith("after the answer"):
            await taking
            await asyncio.sleep(0.05)
        b.lock.release()
    else:
        if when.endswith("read"):
            film.pause_after = 1 if "first" in when else 2
        film.pause_first = when.endswith("on its way")
        taking = begin()
    reply = await taking
    if when.startswith("while it reads"):
        assert loop.time() - started < deadline + 0.15
        quick()
    if when.startswith(("while it reads", "while it waits")):
        await pausing
    if when.startswith(("after its pause", "after the answer")):
        await asyncio.sleep(0.05)
        if when.endswith("played first"):
            film.change("playing")
            await asyncio.sleep(0.05)
        await viewer_pauses()
        await asyncio.sleep(0.05)
    await call("Interruptions", "End", interruption(reply))
    if slow:
        await close(slow)
    assert ("play" in film.calls) == (at_end != STAYS), film.calls
    assert film.playback == ("paused" if at_end == STAYS else "playing")
    assert b.sessions.receipts == {} or through == "bridge"  # `pause_all` keeps its own


# --- an application whose control socket trails what it does ---------------------------------------


class TubeFilm(MprisFilm):
    """VacuumTube: its page publishes the state once a second and after a command, and `get_state`
    answers with what was published last. Here it is published when the test says so."""

    bus_name = ROOT + ".chromium.instance1"
    published = "playing"

    def publish(self):
        self.published = self.playback

    async def answer(self, reader, writer):
        data = json.loads(await reader.readline())
        if data["command"] != "get_state":
            self.calls.append(data["command"])
            self.change({"play": "playing", "pause": "paused"}[data["command"]])
            self.publish()
        result = {
            "protocol": 1,
            "ready": True,
            "content_types": ["video"],
            "capabilities": ["play", "pause"],
            "media": {"state": self.published, "content_id": "v1"},
        }
        writer.write(json.dumps({"id": data["id"], "ok": True, "result": result}).encode() + b"\n")
        await writer.drain()
        writer.close()


@pytest.fixture
async def tube(bus, private_bus):
    """VacuumTube as the bridge has seen it, playing: `(sessions, film, signals)`."""
    connection = await MessageBus(bus_address=private_bus).connect()
    film = TubeFilm()
    connection.export(MPRIS_PATH, MprisRoot("VacuumTube"))
    connection.export(MPRIS_PATH, film)
    await connection.request_name(film.bus_name)
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:  # a socket path has to be short
        path = Path(directory) / "tube.sock"
        server = await asyncio.start_unix_server(film.answer, path)
        path.chmod(0o600)
        hook = VacuumTubeHook(True, path)
        bridge = SimpleNamespace(lock=asyncio.Lock(), vacuumtube=hook, snapshot=lambda: {})
        registry = MprisRegistry(bus)
        sessions = SessionController(bridge, registry)
        registry.changed = sessions.transition
        registry.follow("vacuumtube", hook)
        hook.on_change = functools.partial(sessions.noticed, hook)
        await registry.initialize()
        await sessions.observe()
        assert {key: player["state"] for key, player in sessions.players.items()} == {TUBE: "playing"}
        yield sessions, film, registry
        await until(lambda: not sessions._tasks)
        server.close()
        await server.wait_closed()
    await close(connection)


TUBE = "app:vacuumtube"


async def beginning(sessions, how):
    if how == "release":
        return (await sessions.begin_release("glance", "camera"))["interruption_id"]
    return await sessions.begin("glance", "camera", pause=how == "begin")


@pytest.mark.parametrize("how", ["begin", "guard", "release"])
@pytest.mark.parametrize("hangs", [False, True])
async def test_a_pause_that_only_the_mpris_player_shows_is_the_viewers(tube, bus, how, hangs):
    """The control socket still says playing when the bridge asks, before and after the answer."""
    sessions, film, _ = tube
    loop = asyncio.get_running_loop()
    if hangs:
        loop.remove_reader(bus._fd)
    film.change("paused")
    await asyncio.sleep(0.05)
    if hangs:
        loop.add_reader(bus._fd, bus._message_reader)
    interruption = await beginning(sessions, how)
    await asyncio.sleep(0.05)
    film.publish()
    await sessions.observe()
    await sessions.end(interruption)
    assert "play" not in film.calls and film.playback == "paused"


@pytest.mark.parametrize("how", ["begin", "release"])
async def test_a_pause_announced_during_the_read_right_before_the_bridges_own_is_the_viewers(tube, how):
    sessions, film, registry = tube
    hook = sessions.bridge.vacuumtube
    refresh, reads = hook.refresh, 0

    async def paused_meanwhile():
        nonlocal reads
        await refresh()
        reads += 1
        if reads == 2:
            film.change("paused")
            await until(lambda: [player["state"] for player in registry.players.values()] == ["paused"])

    hook.refresh = paused_meanwhile
    interruption = await beginning(sessions, how)
    await sessions.end(interruption)
    assert reads > 2 and film.calls == ["pause"]


@pytest.mark.parametrize("hangs", [False, True])
@pytest.mark.parametrize("again", [False, True])
async def test_a_film_played_and_paused_between_two_publications_is_the_viewers(tube, bus, hangs, again):
    """After the bridge's pause; the control socket says paused all the time. `again`: for a second one."""
    sessions, film, _ = tube
    loop = asyncio.get_running_loop()
    interruptions = [await sessions.begin("glance", "camera")]
    if again:
        interruptions.append(await sessions.begin("assist", "speech"))
    await asyncio.sleep(0.05)
    if hangs:
        loop.remove_reader(bus._fd)
    film.change("playing")
    film.change("paused")
    await asyncio.sleep(0.05)
    if hangs:
        loop.add_reader(bus._fd, bus._message_reader)
        await asyncio.sleep(0.05)
    for interruption in interruptions:
        await sessions.end(interruption)
    assert film.calls == ["pause"] and film.playback == "paused"


@pytest.mark.parametrize("how", ["begin", "guard", "release"])
async def test_an_application_with_trailing_state_goes_on_after_a_pause_that_is_not_the_viewers(tube, how):
    sessions, film, _ = tube
    for _ in range(2):  # the second time everything known about the first one is out of date
        film.calls.clear()
        interruption = await beginning(sessions, how)
        assert TUBE in sessions.interruptions[interruption]["players"]
        await asyncio.sleep(0.05)
        if how == "guard":
            film.change("paused")  # it lost the focus
            await asyncio.sleep(0.05)
            film.publish()
        await sessions.end(interruption)
        assert film.calls[-1:] == ["play"] and film.calls.count("play") == 1
        await asyncio.sleep(0.05)


@pytest.mark.parametrize("how", ["begin", "guard"])
async def test_without_an_mpris_player_the_trailing_state_is_all_there_is(tube, bus, how):
    """The limit that docs/protocol.md states: a pause it does not show yet is undone at the end."""
    sessions, film, registry = tube
    registry.players.clear()
    registry.refresh = lambda: asyncio.sleep(0)
    film.change("paused")
    interruption = await beginning(sessions, how)
    await asyncio.sleep(0.05)
    film.publish()
    await sessions.end(interruption)
    assert film.calls[-1:] == ["play"]


async def test_a_pause_announced_while_another_player_is_slow_to_answer_is_kept(tube, private_bus):
    """All players are read together; the answer of this one is old by the time the slow one is there."""
    _, film, registry = tube
    slow, _ = await slow_player(private_bus, 0.3)
    reading = asyncio.create_task(registry.refresh())
    await asyncio.sleep(0.15)
    film.change("paused")
    await reading
    assert [player["state"] for player in registry.players.values()] == ["paused"]
    await close(slow)


async def test_an_mpris_player_that_was_slow_once_is_read_again_before_the_bridges_pause(tube):
    _, film, registry = tube
    read, delays = registry._read, [0.6]

    async def slow_once(name):
        if delays:
            await asyncio.sleep(delays.pop())
        return await read(name)

    registry._read = slow_once
    (key,) = registry.players
    assert (await registry.control(key, "pause"))["changed"]
    state, asked, sent = registry.found
    assert film.calls == ["pause"] and state == "playing" and sent - asked < 0.5


# --- a bridge that is really stopped -------------------------------------------------------------


@pytest.mark.parametrize("cls", [HookFilm, MprisFilm], ids=["hook", "mpris"])
@pytest.mark.parametrize(
    "command,read,seconds",
    [
        ("begin", 1, 1.5),  # past the bridge's deadline
        ("guard", 1, 1.5),
        ("take", 1, 3.5),
        ("begin", 1, 0.6),  # within it
        ("guard", 2, 1.5),  # the last read before the answer
        ("begin", 2, 0.8),  # the read right before its own pause
        ("take", 2, 0.8),
    ],
)
async def test_a_film_paused_while_the_bridge_is_stopped_inside_begin(
    private_bus, cls, command, read, seconds
):
    """SIGSTOP as the bridge has sent its `read`-th read of the film, which still says playing."""
    connection = await MessageBus(bus_address=private_bus).connect()
    film = cls()
    film.export(connection)
    await connection.request_name(film.bus_name)
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(Path(__file__).with_name("bridge_process.py")),
        private_bus,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )

    async def answer():
        return json.loads(await asyncio.wait_for(process.stdout.readline(), 15))

    stopped, reads = asyncio.Event(), 0

    def seen(message):
        nonlocal reads
        if message.member == "Execute" or (message.member == "GetAll" and message.body == [PLAYER]):
            reads += 1
            if reads == read:
                os.kill(process.pid, signals.SIGSTOP)
                stopped.set()

    try:
        assert await answer() == ["playing"]
        connection.add_message_handler(seen)
        process.stdin.write(command.encode() + b"\n")
        await asyncio.wait_for(stopped.wait(), 5)
        await asyncio.sleep(0.1)
        assert film.calls == []
        film.change("paused")
        await asyncio.sleep(seconds)
        os.kill(process.pid, signals.SIGCONT)
        await answer()
        await asyncio.sleep(0.3)
        process.stdin.write(b"end\n")
        await answer()
        assert "play" not in film.calls and film.playback == "paused"
    finally:
        process.kill()
        await process.wait()
        await close(connection)
