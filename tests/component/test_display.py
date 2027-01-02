"""A film that has the whole display (`org.bigscreen.ExclusiveDisplay`), against a stand-in service
on a private bus: interruptions, changing the application, the screen, and what clients are told."""

import asyncio
import json
import logging
import os
import signal
from types import SimpleNamespace

import aiohttp
import pytest
from bigscreen_bridge import display as display_module
from bigscreen_bridge import server
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.display import ExclusiveDisplay
from bigscreen_bridge.power import PowerManager
from bigscreen_bridge.sessions import SessionController
from component_peers import until
from dbus_fast import Message
from dbus_fast.aio import MessageBus
from display_peer import FakeDisplay
from test_handover_matrix import AUTH
from test_power_audio import Bus, Display
from test_release_audio import PLAIN, PLAY, RELEASE, FakeStremio
from test_service_edges import lifecycle, until_healthy  # noqa: F401  (fixture)
from test_sessions import Hook, Registry

STREMIO = "io.github.shreyasajj.StremioTV"
VACUUMTUBE = "rocks.shy.VacuumTube"


class Film(FakeStremio):
    """Stremio TV with a Dolby Vision film: it takes the display to play and loses it to a yield."""

    def __init__(self, display, state="playing"):
        super().__init__(state)
        self.display, self.waits = display, False
        display.film = self

    async def transport(self, payload):
        if json.loads(payload)["command"] == "play" and not self.display.acquire():
            self.sent.append(("refused", {}))  # the film waits until the desktop is free
            self.waits = True
            return json.dumps({"id": json.loads(payload)["id"], "ok": True, "result": {}})
        return await super().transport(payload)

    def yielded(self):
        self.waits = self.playback == "playing"
        self.playback, self.open_device = "paused", False

    async def yield_ended(self):
        if self.waits and self.display.acquire():
            self.waits, self.playback = False, "playing"


@pytest.fixture
async def service(private_bus):
    fake = await FakeDisplay().start(private_bus)
    yield fake
    await fake.stop()


@pytest.fixture
async def display(bus):
    watched = ExclusiveDisplay(bus)
    await watched.subscribe()
    return watched


@pytest.fixture
async def tv(bridge, service, display):
    """The bridge with a film that plays and has the display."""
    b, _ = bridge
    service.acquire()
    await until(lambda: display.state == "active")
    b.display, b.stremio = display, Film(service)
    b.sessions = SessionController(b, Registry(), display=display)
    await b.sessions.observe()
    b.wm.windows = [
        {"id": "film", "desktop": STREMIO, "active": True},
        {"id": "tube", "desktop": VACUUMTUBE, "active": False},
    ]
    yield b
    await until(lambda: not b.background)


def yields(service):
    return [call for call in service.calls if call[0] == "Yield"]


# ---- following the service ----


async def test_without_the_service_the_display_is_free_and_nothing_is_called(bus):
    called = []

    async def record(message):
        called.append(message)
        return await bus.call(message)

    watched = ExclusiveDisplay(SimpleNamespace(call=record, add_message_handler=bus.add_message_handler))
    await watched.subscribe()
    assert (watched.in_use, watched.state, watched.holder) == (False, "free", None)
    async with watched.desktop("focus") as interrupted:
        assert interrupted is False
    await watched.end("y1", True)
    # Only the bus itself was asked: a call to the name would start the service.
    assert {message.destination for message in called} == {"org.freedesktop.DBus"}


async def test_a_service_found_at_the_start_is_read(bus, service):
    service.acquire()
    watched = ExclusiveDisplay(bus)
    await watched.subscribe()
    assert (watched.in_use, watched.state, watched.holder) == (True, "active", "stremio")


async def test_every_change_is_told_once(display, private_bus):
    told = []
    display.on_change = lambda: told.append((display.state, display.holder))
    service = await FakeDisplay().start(private_bus)
    await until(lambda: display.owner and not display._tasks)
    service.acquire()
    service.become("active", "stremio")  # nothing new
    await service.give_back()
    service.acquire()
    await until(lambda: len(told) == 6)
    await service.stop()  # with its name the display is free
    await until(lambda: not display.in_use)
    film = ("stremio",)
    assert told == [
        ("starting", *film),
        ("active", *film),
        ("returning", *film),
        ("free", None),
        ("starting", *film),
        ("active", *film),
        ("free", None),
    ]


async def test_an_answer_older_than_an_announcement_is_not_believed(bus, service, display, monkeypatch):
    read = display_module.properties
    reads = []

    async def slow(*args):
        values = await read(*args)
        reads.append(values["State"])
        if len(reads) == 1:
            service.acquire()
            await until(lambda: display.in_use)
        return values

    monkeypatch.setattr(display_module, "properties", slow)
    await display.refresh()
    assert reads == ["free", "active"] and display.state == "active"


async def test_others_cannot_speak_for_the_service(display, service, private_bus):
    service.acquire()
    await until(lambda: display.state == "active")
    stranger = FakeDisplay()
    stranger.connection = await MessageBus(bus_address=private_bus).connect()
    stranger.connection.export("/org/bigscreen/ExclusiveDisplay", stranger)
    stranger.become("free", "")
    await stranger.stop()
    display._signal(Message(destination="a.b", path="/", interface="a.b", member="Call"))  # no signal
    await display.refresh()
    assert display.state == "active"


async def test_a_reason_is_made_printable_and_short(display, service):
    service.acquire()
    await until(lambda: display.in_use)
    await display.ask("one\u2028two " + "x" * 300)
    reason = service.calls[0][2]
    assert reason.startswith("one two x") and len(reason) == 200


# ---- interruptions ----


@pytest.mark.parametrize("pause", [True, False], ids=["begin", "guard"])
async def test_an_interruption_gets_the_desktop_and_the_film_goes_on_after_it(tv, service, pause):
    begun = await tv.interruption_begin("glance", "glance_interactive", pause)
    await until(lambda: service.state == "free")
    assert tv.stremio.sent == [PLAIN]
    assert service.calls == [("Yield", "bridge", "glance:glance_interactive", True)]
    await tv.interruption_end(begun["interruption_id"])
    assert service.calls[1:] == [("EndYield", "y1", True)]
    assert tv.stremio.sent == [PLAIN, PLAY]  # after the yield: nothing was refused
    assert service.state == "active" and tv.stremio.playback == "playing"


async def test_a_guard_pauses_only_the_film_that_has_the_display(tv):
    tv.vacuumtube = Hook()
    begun = await tv.interruption_begin("glance", "why", False)
    await tv.sessions.interruptions[begun["interruption_id"]]["task"]
    assert tv.stremio.sent == [PLAIN] and tv.vacuumtube.calls == []
    await tv.interruption_end(begun["interruption_id"])


@pytest.mark.parametrize("where", ["begin", "end"])
async def test_a_film_that_is_to_stay_paused_stays_paused(tv, service, where):
    begun = await tv.interruption_begin("cast", "mirror", resume=False if where == "begin" else None)
    await tv.interruption_end(begun["interruption_id"], False if where == "end" else None)
    assert yields(service) == [("Yield", "bridge", "cast:mirror", where == "end")]
    assert service.calls[-1] == ("EndYield", "y1", False)
    assert service.state == "free" and tv.stremio.sent == [PLAIN]


async def test_a_film_the_viewer_paused_gives_way_and_stays_paused(tv, service):
    tv.stremio.playback = "paused"
    await tv.sessions.observe()
    begun = await tv.interruption_begin("glance", "why")
    await tv.interruption_end(begun["interruption_id"])
    assert len(yields(service)) == 1 and service.state == "free"
    assert tv.stremio.sent == [] and tv.stremio.playback == "paused"


@pytest.mark.parametrize("resume", [True, False])
async def test_the_desktop_is_kept_until_the_last_interruption_ends(tv, service, resume):
    first = await tv.interruption_begin("glance", "why")
    await until(lambda: service.state == "free")
    second = await tv.interruption_begin("assist", "assist_speech", release_audio=True)
    await tv.interruption_end(first["interruption_id"], resume)
    assert len(service.calls) == 1 and service.yields  # asked for once, and still held
    await tv.interruption_end(second["interruption_id"])
    assert service.calls[1:] == [("EndYield", "y1", resume)]
    assert tv.stremio.playback == ("playing" if resume else "paused")


async def test_two_interruptions_at_once_ask_once(tv, service):
    both = await asyncio.gather(
        tv.interruption_begin("glance", "why"), tv.interruption_begin("cast", "pairing")
    )
    for begun in both:
        await tv.interruption_end(begun["interruption_id"])
    assert len(yields(service)) == 1 and tv.stremio.playback == "playing"


async def test_keep_pauses_the_film_and_leaves_it_the_display(tv, service):
    reply = await tv.interruption_begin("assist", "assist_speech", release_audio=True, display="keep")
    assert reply["players"][0]["released"] is True
    assert service.calls == [] and service.state == "active"
    assert tv.stremio.sent == [RELEASE] and tv.sessions.listing()[0]["display"] == "keep"
    await tv.interruption_end(reply["interruption_id"])
    assert tv.stremio.sent[-1] == PLAY and service.calls == []


async def test_a_surface_opened_during_keep_takes_the_display_and_the_film_waits_for_both(tv, service):
    speech = await tv.interruption_begin("assist", "assist_speech", display="keep")
    card = await tv.interruption_begin("glance", "glance_interactive")
    await until(lambda: service.state == "free")
    await tv.interruption_end(card["interruption_id"])
    assert service.calls[-1] == ("EndYield", "y1", False) and tv.stremio.playback == "paused"
    await tv.interruption_end(speech["interruption_id"])
    assert tv.stremio.playback == "playing" and service.state == "active"


async def test_a_refusal_is_logged_and_the_interruption_runs(tv, service, caplog):
    service.refuses = "Limit"
    begun = await tv.interruption_begin("glance", "why")
    await tv.interruption_end(begun["interruption_id"])
    assert "The film did not give the display to glance: system_error" in caplog.text
    assert tv.stremio.sent == [PLAIN, PLAY] and len(service.calls) == 1


async def test_a_display_that_does_not_come_back_is_asked_for_again(tv, service, caplog):
    service.stuck = True
    first = await tv.interruption_begin("glance", "why")
    await tv.sessions.interruptions[first["interruption_id"]]["task"]
    assert "did not give the display to glance in time" in caplog.text
    second = await tv.interruption_begin("cast", "why")
    await tv.interruption_end(second["interruption_id"])
    await tv.interruption_end(first["interruption_id"])
    assert [call[:2] for call in service.calls] == [
        ("Yield", "bridge"),
        ("Yield", "bridge"),
        ("EndYield", "y1"),
        ("EndYield", "y2"),
    ]
    assert not service.yields


async def test_an_end_that_is_refused_is_logged(tv, service, caplog):
    begun = await tv.interruption_begin("glance", "why")
    await tv.sessions.interruptions[begun["interruption_id"]]["task"]
    service.refuses = "NotOwner"
    await tv.interruption_end(begun["interruption_id"])
    assert "did not take the end of a request: system_error" in caplog.text


async def test_keep_over_the_websocket(tv, service, bridge):
    _, client = bridge
    async with client.ws_connect("/ws", headers=AUTH) as ws:

        async def ask(**request):
            await ws.send_json(request)
            while (frame := await asyncio.wait_for(ws.receive_json(), 5))["type"] != "result":
                pass
            return frame

        for wrong in ("yield", True, None):
            refused = await ask(id=f"r{wrong}", command="interrupt_begin", display=wrong)
            assert refused["error"] == {"code": "invalid_request", "message": 'display must be "keep"'}
        begun = await ask(id="b", command="interrupt_begin", display="keep")
        assert begun["ok"] and tv.stremio.sent == [PLAIN] and service.calls == []
        late = await ask(id="l", command="interrupt_end", interruption_id="x", display="keep")
        assert late["error"]["code"] == "invalid_request"
        await ask(id="e", command="interrupt_end", interruption_id=begun["result"]["interruption_id"])
    assert tv.stremio.playback == "playing"


# ---- changing the application, and the screen ----


async def test_another_application_gets_the_desktop_first(tv, service):
    async def focus(window_id):
        assert service.state == "free" and service.yields  # nobody would have seen it before
        focused.append(window_id)

    focused, tv.wm.focus = [], focus
    assert await tv.focus("vacuumtube") == {"app": "vacuumtube"}
    assert focused == ["tube"]
    assert service.calls == [("Yield", "bridge", "focus", False), ("EndYield", "y1", False)]
    assert tv.stremio.playback == "paused"


async def test_the_application_of_the_film_is_in_front_already(tv, service):
    assert await tv.focus("stremio") == {"app": "stremio"}
    assert tv.wm.focused == [] and service.calls == []


async def test_the_application_of_the_film_waits_for_a_display_on_its_way_back(tv, service, monkeypatch):
    back = asyncio.create_task(service.give_back())
    await until(lambda: tv.display.state == "returning")
    assert await tv.focus("stremio") == {"app": "stremio"}
    await back
    assert tv.wm.focused == ["film"] and service.calls == []
    monkeypatch.setattr(display_module, "FREE_TIMEOUT", 0.05)
    service.become("returning", "stremio")
    await until(lambda: tv.display.in_use)
    with pytest.raises(BridgeError) as caught:
        await tv.focus("stremio")
    assert caught.value.code == "busy"


@pytest.mark.parametrize(
    "trouble", [{"stuck": True}, {"refuses": "Limit"}, {"answer": "[]"}, {"answer": "{"}], ids=str
)
async def test_a_film_that_does_not_give_way_makes_the_change_busy(tv, service, trouble):
    for name, value in trouble.items():
        setattr(service, name, value)
    with pytest.raises(BridgeError) as caught:
        await tv.focus("vacuumtube")
    assert caught.value.code == "busy" and tv.wm.focused == [] and not service.yields


class Screens(Display):
    """kscreen-doctor, which finds no screen while a film has the display and a moment after."""

    def __init__(self, service):
        super().__init__()
        self.service, self.late = service, 2

    async def __call__(self, *argv, **kwargs):
        text = await super().__call__(*argv, **kwargs)
        if self.service.state == "free" and self.late and self.service.calls:
            self.late -= 1
            return ""
        return text if self.service.state == "free" else ""


@pytest.fixture
async def power(service, display):
    async def no_delay(seconds):
        pass

    screens = Screens(service)
    manager = PowerManager(
        Bus(), Bus(), runner=screens, display_command="kscreen-doctor", delay=no_delay, exclusive=display
    )
    await manager.initialize()
    return manager, screens


async def test_the_screen_is_on_while_a_film_has_it(power, service, display, bridge):
    manager, screens = power
    b, _ = bridge
    b.power, b.display = manager, display
    await manager.display(False)
    assert b.snapshot()["power"]["display"]["display_on"] is False
    service.acquire()
    await until(lambda: display.in_use)
    on = {"supported": True, "display_on": True, "outputs": {"HDMI-A-1": "on"}}
    assert b.snapshot()["power"]["display"] == on  # at once, before anything is read
    asked = len(screens.calls)
    await manager.refresh()
    assert manager.state["display"] == on and "screen_off" in manager.state["capabilities"]
    result = await manager.display(True)
    assert result["completion_confirmed"] and not result["changed"]
    assert len(screens.calls) == asked and service.calls == []


async def test_a_screen_read_while_a_film_takes_it_counts_as_on(power, service, display):
    manager, screens = power

    async def runner(*argv, **kwargs):
        service.acquire()
        await until(lambda: display.in_use)
        return await screens(*argv, **kwargs)

    manager.runner = runner
    await manager.refresh()
    assert manager.state["display"]["display_on"] is True


async def test_switching_the_screen_off_takes_it_from_the_film(power, service, display):
    manager, screens = power
    service.acquire()
    await until(lambda: display.in_use)
    result = await manager.display(False)
    assert result["completion_confirmed"] and result["display_on"] is False and screens.mode == "off"
    assert service.calls == [("Yield", "bridge", "screen_off", False), ("EndYield", "y1", False)]


async def test_a_screen_that_cannot_be_switched_off_leaves_the_film_alone(service, display):
    manager = PowerManager(Bus(), Bus(), display_command=None, exclusive=display)
    manager.display_command = None
    service.acquire()
    await until(lambda: display.in_use)
    with pytest.raises(BridgeError) as caught:
        await manager.display(False)
    assert caught.value.code == "unsupported" and service.calls == []


# ---- what clients are told ----


async def test_the_film_is_the_active_application_whatever_window_is(tv, service):
    for window in tv.wm.windows:
        window["active"] = window["id"] == "tube"
    assert tv.snapshot()["active_app"] == "stremio"
    service.become("active", "another.player")  # one the bridge does not know
    await until(lambda: tv.display.holder == "another.player")
    assert tv.snapshot()["active_app"] == "vacuumtube"
    await service.give_back()
    await until(lambda: not tv.display.in_use)
    assert tv.snapshot()["active_app"] == "vacuumtube"


async def test_the_service_tells_its_clients_when_a_film_takes_the_display(
    lifecycle,  # noqa: F811
    bus,
    service,
    monkeypatch,
):
    task = asyncio.create_task(server.serve(lifecycle.config))
    started = ExclusiveDisplay
    monkeypatch.setattr(server, "ExclusiveDisplay", lambda _=None: started(bus))
    await until_healthy(lifecycle.port)
    async with aiohttp.ClientSession(headers=AUTH) as session:
        ws = await session.ws_connect(f"http://127.0.0.1:{lifecycle.port}/ws")
        assert (await ws.receive_json())["active_app"] is None
        service.acquire()
        while (await asyncio.wait_for(ws.receive_json(), 5))["active_app"] != "stremio":
            pass
        await service.give_back()
        while (await asyncio.wait_for(ws.receive_json(), 5))["active_app"] is not None:
            pass
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(task, 5)


async def test_the_journal_says_who_has_the_display(service, display, caplog):
    caplog.set_level(logging.INFO)
    service.acquire()
    await service.give_back()
    await until(lambda: "The display is free" in caplog.text)
    assert "The display is active (stremio)" in caplog.text
