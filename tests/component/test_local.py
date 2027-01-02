"""The local interfaces on a private session bus, called by a second connection."""

import asyncio
import functools
import json
import logging

import pytest
from bigscreen_bridge.components import Components
from bigscreen_bridge.local import (
    CONTROL_COMMANDS,
    ControlInterface,
    InterruptionsInterface,
    RequestsInterface,
    envelope,
)
from bigscreen_bridge.sessions import SessionController
from bigscreen_bridge.status import PATH
from bigscreen_bridge.stremio import StremioHook
from component_peers import CARDS, close, state_of, until
from dbus_fast import Message, MessageType
from dbus_fast.aio import MessageBus
from dbus_fast.constants import MessageFlag
from test_release_audio import FakeStremio
from test_sessions import Registry

AUTH = {"Authorization": "Bearer " + "a" * 48}
BRIDGE = "org.bigscreen.Bridge"


def playing():
    return {"id": "mpris::1", "app": None, "state": "playing", "available": True, "role": "video"}


@pytest.fixture
async def local(bridge, bus, private_bus):
    """The bridge's three interfaces exported as `serve()` does, and a caller on the same bus."""
    b, http = bridge
    b.components = Components(bus)
    for name, hook in b.components.hooks.items():
        await hook.subscribe()
        hook.on_owner_lost = functools.partial(b.owner_lost, name)
    b.sessions = SessionController(b, Registry({"mpris::1": playing()}))
    await b.sessions.observe()
    listing = b.sessions.listing
    interruptions = InterruptionsInterface(b.interruption_begin, b.interruption_end, listing, b.owned)
    interruptions.export(bus, PATH)
    bus.export(PATH, ControlInterface(b.local))
    bus.export(PATH, RequestsInterface(b.glance_request))
    await bus.request_name(BRIDGE)
    caller = await MessageBus(bus_address=private_bus).connect()

    async def call(interface, member, *body):
        signature = "".join("s" for _ in body)
        message = Message(
            destination=BRIDGE,
            path=PATH,
            interface=f"{BRIDGE}.{interface}",
            member=member,
            signature=signature,
            body=list(body),
        )
        return await asyncio.wait_for(caller.call(message), 5)

    yield b, http, call
    await close(caller)


async def start(b, peers, name, state=None):
    peer = await peers(name, state)
    hook = b.components.hooks[name]
    await until(lambda: hook.owner is not None)
    await hook.refresh()
    return peer


async def test_introspection_lists_exactly_the_contract(local, private_bus):
    caller = await MessageBus(bus_address=private_bus).connect()
    node = await caller.introspect(BRIDGE, PATH)
    await close(caller)
    found = {
        interface.name: [
            (
                method.name,
                "".join(a.signature for a in method.in_args),
                "".join(a.signature for a in method.out_args),
            )
            for method in interface.methods
        ]
        for interface in node.interfaces
        if interface.name.startswith(BRIDGE)
    }
    assert found == {
        # The forms without options come last: a client that binds by name alone keeps those.
        "org.bigscreen.Bridge.Interruptions": [
            ("Begin", "sss", "s"),
            ("Begin", "ss", "s"),
            ("End", "ss", ""),
            ("End", "s", ""),
            ("Guard", "ss", "s"),
            ("List", "", "s"),
        ],
        "org.bigscreen.Bridge.Control": [("Execute", "s", "s")],
        "org.bigscreen.Bridge.Requests": [("Glance", "s", "s")],
    }
    assert not any(interface.properties for interface in node.interfaces if interface.name.startswith(BRIDGE))


async def test_begin_from_an_owner_that_is_not_on_the_bus_is_an_error(local, peers):
    b, _, call = local
    reply = await call("Interruptions", "Begin", "glance", "camera")
    assert reply.message_type == MessageType.ERROR
    assert reply.error_name == "org.bigscreen.Bridge.Error.UnknownOwner"
    reply = await call("Interruptions", "Guard", "home_assistant", "camera")
    assert reply.error_name == "org.bigscreen.Bridge.Error.InvalidOwner"
    await start(b, peers, "glance")
    reply = await call("Interruptions", "Begin", "glance", "r" * 129)
    assert reply.error_name == "org.freedesktop.DBus.Error.InvalidArgs"
    assert b.sessions.interruptions == {} and b.sessions.mpris.calls == []


async def test_a_call_with_options_that_fails_unexpectedly_is_answered(local, peers, monkeypatch, caplog):
    b, _, call = local
    await start(b, peers, "glance")

    async def broken(*args, **kwargs):
        raise RuntimeError("private detail")

    monkeypatch.setattr(b.sessions, "end", broken)
    reply = await call("Interruptions", "End", "some-id", "{}")
    assert reply.message_type == MessageType.ERROR and reply.body == ["RuntimeError"]
    assert "End with options failed" in caplog.text


async def test_options_work_without_an_interface_and_without_a_reply(local, private_bus, peers):
    """D-Bus lets a caller leave out the interface, and say that it does not want an answer."""
    b, _, _ = local
    await start(b, peers, "glance")
    caller = await MessageBus(bus_address=private_bus).connect()
    begin = Message(
        destination=BRIDGE, path=PATH, member="Begin", signature="sss", body=["glance", "camera", "{}"]
    )
    interruption = json.loads((await caller.call(begin)).body[0])["interruption_id"]
    answers = []
    caller.add_message_handler(lambda message: answers.append(message) if message.reply_serial else None)
    end = Message(
        destination=BRIDGE, path=PATH, interface=f"{BRIDGE}.Interruptions", member="End",
        flags=MessageFlag.NO_REPLY_EXPECTED, signature="ss", body=[interruption, "{}"],
    )  # fmt: skip
    await caller.send(end)
    await until(lambda: b.sessions.interruptions == {})
    await asyncio.sleep(0.05)
    assert answers == []
    await close(caller)


async def test_begin_end_and_list_over_the_bus(local, peers):
    b, _, call = local
    await start(b, peers, "glance")
    reply = await call("Interruptions", "Begin", "glance", "camera")
    interruption = reply.body[0]
    assert b.sessions.mpris.calls == [("mpris::1", "pause")]
    listed = json.loads((await call("Interruptions", "List")).body[0])
    assert listed == [{"id": interruption, "owner": "glance", "reason": "camera", "players": ["mpris::1"]}]
    reply = await call("Interruptions", "End", interruption)
    assert reply.message_type == MessageType.METHOD_RETURN and reply.body == []
    assert b.sessions.mpris.calls == [("mpris::1", "pause"), ("mpris::1", "play")]
    assert json.loads((await call("Interruptions", "List")).body[0]) == []
    guard = (await call("Interruptions", "Guard", "glance", "tv-controls")).body[0]
    assert b.sessions.interruptions[guard]["players"]["mpris::1"]["settled"] is False
    await call("Interruptions", "End", guard)
    assert len(b.sessions.mpris.calls) == 2


async def test_begin_and_end_with_options_over_the_bus(local, peers):
    b, _, call = local
    await start(b, peers, "cast")
    reply = await call("Interruptions", "Begin", "cast", "mirror", '{"release_audio": true}')
    result = json.loads(reply.body[0])
    interruption = result["interruption_id"]
    assert result["players"] == [{"player": "mpris::1", "app": None, "released": None}]
    assert json.loads((await call("Interruptions", "List")).body[0]) == [
        {
            "id": interruption,
            "owner": "cast",
            "reason": "mirror",
            "players": ["mpris::1"],
            "release_audio": True,
            "released": {"mpris::1": None},
        }
    ]
    reply = await call("Interruptions", "End", interruption, '{"resume": false}')
    assert reply.message_type == MessageType.METHOD_RETURN
    assert b.sessions.mpris.calls == [("mpris::1", "pause")] and b.sessions.interruptions == {}
    reply = await call("Interruptions", "Begin", "cast", "mirror", "{}")
    assert set(json.loads(reply.body[0])) == {"interruption_id"}


@pytest.mark.parametrize(
    "options",
    [
        "",
        "[]",
        "{",
        '{"release_audio": 1}',
        '{"resume": null}',
        '{"release_audio": true, "resume": "no"}',
        '{"release_audio": true, "later": true}',
        '{"display": "yield"}',
        '{"display": true}',
        " " * 16385,
        '{"resume": ' + "9" * 5000 + "}",
        '{"resume": ' + "[" * 16000 + "}",
    ],
)
async def test_begin_refuses_options_it_does_not_know(local, peers, options):
    b, _, call = local
    await start(b, peers, "cast")
    reply = await call("Interruptions", "Begin", "cast", "mirror", options)
    assert reply.error_name == "org.freedesktop.DBus.Error.InvalidArgs"
    assert b.sessions.interruptions == {} and b.sessions.mpris.calls == []


async def test_begin_takes_keep_and_says_so_in_the_list(local, peers):
    b, _, call = local
    await start(b, peers, "assist")
    options = '{"release_audio": true, "display": "keep"}'
    reply = await call("Interruptions", "Begin", "assist", "assist_speech", options)
    assert set(json.loads(reply.body[0])) == {"interruption_id", "players"}
    assert json.loads((await call("Interruptions", "List")).body[0])[0]["display"] == "keep"
    reply = await call("Interruptions", "End", b.sessions.listing()[0]["id"], options)
    assert reply.error_name == "org.freedesktop.DBus.Error.InvalidArgs"  # not for `End`


async def test_an_owner_that_leaves_ends_its_release(local, peers):
    b, _, call = local
    cast = await start(b, peers, "cast")
    await call("Interruptions", "Begin", "cast", "mirror", '{"release_audio": true}')
    cast.stop()
    await until(lambda: not b.sessions.interruptions)
    assert b.sessions.mpris.calls == [("mpris::1", "pause"), ("mpris::1", "play")]


@pytest.mark.parametrize("options", [{"resume": False}, {"resume": False, "release_audio": True}])
async def test_an_owner_that_crashes_leaves_the_film_paused_if_begin_said_so(local, peers, options):
    b, _, call = local
    cast = await start(b, peers, "cast")
    reply = await call("Interruptions", "Begin", "cast", "mirror", json.dumps(options))
    assert ("players" in json.loads(reply.body[0])) == ("release_audio" in options)
    listed = json.loads((await call("Interruptions", "List")).body[0])
    assert [row["resume"] for row in listed] == [False]
    cast.stop()
    await until(lambda: not b.sessions.interruptions and not b.sessions.receipts)
    await until(lambda: not b.background)
    assert b.sessions.mpris.calls == [("mpris::1", "pause")]


async def test_end_over_the_bus_uses_what_begin_said_unless_it_says_otherwise(local, peers):
    b, _, call = local
    await start(b, peers, "cast")
    for end, expected in (((), ["pause"]), (('{"resume": true}',), ["pause", "play"])):
        b.sessions.mpris = Registry({"mpris::1": playing()})
        reply = await call("Interruptions", "Begin", "cast", "mirror", '{"resume": false}')
        await call("Interruptions", "End", json.loads(reply.body[0])["interruption_id"], *end)
        assert [command for _, command in b.sessions.mpris.calls] == expected


@pytest.mark.parametrize("options", [(), ('{"release_audio": true}',)])
async def test_an_explicit_pause_after_begin_keeps_the_film_paused_after_a_crash(local, peers, options):
    """What docs/protocol.md tells a caller to do with a bridge that does not know `resume` on `Begin`."""
    b, _, call = local
    b.sessions.mpris.players = {}
    b.stremio = film = FakeStremio()
    cast = await start(b, peers, "cast")
    await call("Interruptions", "Begin", "cast", "mirror", *options)
    assert len(film.sent) == 1
    reply = await execute(call, {"id": "p1", "command": "pause", "app": "stremio"})
    assert reply["ok"]
    cast.stop()
    await until(lambda: not b.sessions.interruptions)
    await until(lambda: not b.background)
    assert [command for command, _ in film.sent] == ["pause", "pause"]
    assert film.open_device is not bool(options)  # a plain pause does not open the device again


async def test_clients_hear_about_the_pause(local, peers):
    b, http, call = local
    await start(b, peers, "ambient")
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        await call("Interruptions", "Begin", "ambient", "idle")
        frame = await asyncio.wait_for(ws.receive_json(), 5)
    assert frame["type"] == "state" and frame["paused_by_bridge"] == ["mpris::1"]


async def test_owner_leaving_the_bus_ends_its_interruptions(local, peers):
    b, _, call = local
    glance = await start(b, peers, "glance")
    await call("Interruptions", "Begin", "glance", "camera")
    glance.stop()  # crashed while holding a fullscreen overlay
    await until(lambda: ("mpris::1", "play") in b.sessions.mpris.calls)
    assert json.loads((await call("Interruptions", "List")).body[0]) == []


async def test_owner_lost_without_sessions_does_nothing(bridge):
    b, _ = bridge
    b.owner_lost("glance")
    assert b.background == set()


async def test_a_failed_background_update_is_logged_by_class(bridge, caplog):
    b, _ = bridge

    async def broken():
        raise ValueError("private detail")

    with caplog.at_level(logging.WARNING, "bigscreen_bridge.server"):
        b.later(broken())
        await asyncio.sleep(0.01)
    assert "Background update failed: ValueError" in caplog.text and "private detail" not in caplog.text
    assert b.background == set()


async def execute(call, request):
    reply = await call("Control", "Execute", request if isinstance(request, str) else json.dumps(request))
    return json.loads(reply.body[0])


async def test_control_accepts_only_the_allow_list(local):
    b, _, call = local
    seen = []

    async def record(request):
        seen.append(request["command"])
        return {}

    b.execute = record
    for command in sorted(CONTROL_COMMANDS):
        reply = await execute(call, {"id": f"ok-{command}", "command": command})
        assert reply == {"id": f"ok-{command}", "ok": True, "result": {}}
    assert seen == sorted(CONTROL_COMMANDS) and len(seen) == 11
    for command in ("screen_off", "open", "diagnostics", "pause_all", "glance_show", "interrupt_begin"):
        reply = await execute(call, {"id": f"no-{command}", "command": command})
        assert reply["ok"] is False and reply["error"]["code"] == "unsupported", command
    assert len(seen) == 11


async def test_control_uses_the_same_validation(local):
    b, _, call = local
    b.stremio = StremioHook(None, True)
    reply = await execute(call, {"id": "s1", "command": "seek", "app": "stremio", "position": -1})
    assert reply["error"]["code"] == "invalid_request"
    reply = await execute(call, {"id": "f1", "command": "focus", "app": "kodi"})
    assert reply["id"] == "f1" and reply["ok"] is False
    assert reply["error"] == {"code": "not_found", "message": "Unknown application"}
    reply = await execute(call, {"id": "v1", "command": "set_volume", "volume_level": 2})
    assert reply["error"]["code"] == "unsupported"  # no audio module in this bridge


async def test_control_answers_with_the_section_one_envelope(local):
    _, _, call = local
    reply = await execute(call, {"id": "g1", "command": "get_state"})
    assert set(reply) == {"id", "ok", "result"} and reply["result"]["type"] == "state"
    again = await execute(call, {"id": "g1", "command": "get_state"})
    assert again == reply  # a repeated id returns the first reply
    for bad in ("not json", json.dumps({"id": "x" * 20000, "command": "get_state"}), "[1]"):
        reply = await execute(call, bad)
        assert set(reply) == {"id", "ok", "error"}
        assert reply["id"] == "" and reply["error"]["code"] == "invalid_request"


# Within 16 KiB. Python refuses the first two with other errors than JSONDecodeError (3.12 at least).
UNREADABLE = {
    "a number of 5000 digits": '{"id": "u1", "x": ' + "9" * 5000 + "}",
    "nested 16000 deep": '{"id": "u1", "x": ' + "[" * 16000 + "}",
    "nested 8000 deep and closed": '{"id": "u1", "x": ' + "[" * 8000 + "]" * 8000 + "}",
}


@pytest.mark.parametrize("payload", UNREADABLE.values(), ids=UNREADABLE.keys())
async def test_json_that_cannot_be_read_is_an_invalid_request(local, peers, caplog, payload):
    b, http, call = local
    await start(b, peers, "glance", state_of("glance", **CARDS))
    assert (await glance(call, payload))["error"]["code"] == "invalid_request"
    assert (await execute(call, payload))["error"]["code"] in ("invalid_request", "unsupported")
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        await ws.send_str(payload)
        reply = await asyncio.wait_for(ws.receive_json(), 5)
    assert reply["error"]["code"] in ("invalid_request", "unsupported")
    assert "Request failed" not in caplog.text  # logged with a traceback: a fault of the bridge


@pytest.mark.parametrize(
    "code,expected",
    [
        ("invalid_request", "invalid_request"),
        ("unsupported", "unsupported"),
        ("not_ready", "not_ready"),
        ("busy", "busy"),
        ("locked", "locked"),
        ("untrusted", "untrusted"),
        ("not_found", "not_found"),
        ("timeout", "timeout"),
        ("internal", "internal"),
        ("internal_error", "internal"),
        ("command_timeout", "timeout"),
        ("readiness_timeout", "timeout"),
        ("state_not_confirmed", "timeout"),
        ("unknown_app", "not_found"),
        ("not_installed", "not_found"),
        ("launch_failed", "unavailable"),
        ("window_manager_unavailable", "unavailable"),
        ("focus_failed", "unavailable"),
        ("music_assistant_required", "unavailable"),
    ],
)
def test_envelope_maps_every_bridge_code(code, expected):
    reply = envelope({"type": "result", "id": None, "ok": False, "error": {"code": code, "message": "m"}})
    assert reply == {"id": "", "ok": False, "error": {"code": expected, "message": "m"}}
    success = envelope({"type": "result", "id": "a", "ok": True, "result": {}})
    assert success == {"id": "a", "ok": True, "result": {}}


CAMERA_REQUEST = {
    "request_id": "req-7",
    "command": "show",
    "arguments": {"content": {"type": "camera", "entity": "camera.front_door"}, "duration": 600},
}


async def glance(call, request):
    reply = await call("Requests", "Glance", request if isinstance(request, str) else json.dumps(request))
    return json.loads(reply.body[0])


async def test_a_request_reaches_every_client_as_an_event(local, peers):
    b, http, call = local
    await start(b, peers, "glance")
    async with (
        http.ws_connect("/ws", headers=AUTH) as first,
        http.ws_connect("/ws", headers=AUTH) as second,
    ):
        await first.receive_json()
        await second.receive_json()
        reply = await glance(call, CAMERA_REQUEST)
        frames = [await asyncio.wait_for(ws.receive_json(), 5) for ws in (first, second)]
    assert reply == {"id": "req-7", "ok": True, "result": {"delivered": True}}
    for frame in frames:
        assert set(frame) == {"type", "event", "at", "data"}
        assert frame["type"] == "event" and frame["event"] == "glance_request"
        assert frame["data"] == CAMERA_REQUEST and isinstance(frame["at"], float)


async def test_a_request_with_no_client_is_unavailable(local, peers):
    b, _, call = local
    assert (await glance(call, CAMERA_REQUEST))["error"]["code"] == "unsupported"  # Glance is not running
    await start(b, peers, "glance")
    reply = await glance(call, CAMERA_REQUEST)
    assert reply["id"] == "req-7" and reply["error"]["code"] == "unavailable"


async def test_an_invalid_request_is_not_broadcast(local, peers):
    b, http, call = local
    await start(b, peers, "glance")
    with_url = {**CAMERA_REQUEST, "arguments": {"content": {"type": "image", "url": "https://x.example/"}}}
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        assert (await glance(call, with_url))["error"]["code"] == "invalid_request"
        assert (await glance(call, "{"))["id"] == ""
        assert (await glance(call, "x" * 20000))["error"]["code"] == "invalid_request"
        reply = await glance(call, {**CAMERA_REQUEST, "request_id": "r" * 129})
        assert reply["id"] == "" and reply["error"]["code"] == "invalid_request"
        assert (await glance(call, ["camera.front_door"]))["error"]["code"] == "invalid_request"
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(ws.receive_json(), 0.2)


SELECT = {
    "request_id": "req-8",
    "command": "select",
    "arguments": {"overlay_id": "ov-1", "ref": "Ab3_-" + "x" * 17},
}


async def test_select_request_is_broadcast(local, peers):
    b, http, call = local
    await start(b, peers, "glance", state_of("glance", **CARDS))
    async with (
        http.ws_connect("/ws", headers=AUTH) as first,
        http.ws_connect("/ws", headers=AUTH) as second,
    ):
        await first.receive_json()
        await second.receive_json()
        reply = await glance(call, SELECT)
        frames = [await asyncio.wait_for(ws.receive_json(), 5) for ws in (first, second)]
    assert reply == {"id": "req-8", "ok": True, "result": {"delivered": True}}
    for frame in frames:
        assert set(frame) == {"type", "event", "at", "data"}
        assert frame["type"] == "event" and frame["event"] == "glance_request"
        assert frame["data"] == SELECT


async def test_select_without_a_client_is_unavailable(local, peers):
    b, _, call = local
    await start(b, peers, "glance", state_of("glance", **CARDS))
    reply = await glance(call, SELECT)
    assert reply["id"] == "req-8" and reply["error"]["code"] == "unavailable"


async def test_a_refused_selection_is_not_broadcast(local, peers):
    b, http, call = local
    peer = await start(b, peers, "glance")
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        assert (await glance(call, SELECT))["error"]["code"] == "unsupported"  # a Glance without cards
        peer.state.update(CARDS)
        await b.components.hooks["glance"].refresh()
        bad = {**SELECT, "arguments": {**SELECT["arguments"], "ref": "short"}}
        assert (await glance(call, bad))["error"]["code"] == "invalid_request"
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(ws.receive_json(), 0.2)


async def test_camera_requests_are_unchanged(local, peers):
    b, http, call = local
    await start(b, peers, "glance", state_of("glance", **CARDS))
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        assert (await glance(call, CAMERA_REQUEST))["ok"]
        assert (await asyncio.wait_for(ws.receive_json(), 5))["data"] == CAMERA_REQUEST


async def test_interrupt_begin_and_end_over_the_websocket(local):
    b, http, _ = local
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        await ws.send_json({"id": "i1", "command": "interrupt_begin", "reason": "doorbell"})
        frames = [await asyncio.wait_for(ws.receive_json(), 5) for _ in range(2)]
        reply = next(frame for frame in frames if frame["type"] == "result")
        interruption = reply["result"]["interruption_id"]
        assert reply["ok"] and set(reply["result"]) == {"interruption_id"}
        assert b.sessions.listing() == [
            {"id": interruption, "owner": "home_assistant", "reason": "doorbell", "players": ["mpris::1"]}
        ]
        await ws.send_json({"id": "i2", "command": "interrupt_begin", "owner": "glance"})
        refused = await asyncio.wait_for(ws.receive_json(), 5)
        assert refused["error"]["code"] == "invalid_request"
        await ws.send_json({"id": "i3", "command": "interrupt_end", "interruption_id": 7})
        assert (await asyncio.wait_for(ws.receive_json(), 5))["error"]["code"] == "invalid_request"
        await ws.send_json({"id": "i4", "command": "interrupt_end", "interruption_id": interruption})
        frames = [await asyncio.wait_for(ws.receive_json(), 5) for _ in range(2)]
    assert {"type": "result", "id": "i4", "ok": True, "result": {}} in frames
    assert b.sessions.mpris.calls == [("mpris::1", "pause"), ("mpris::1", "play")]
    assert b.sessions.listing() == []


async def test_release_audio_and_resume_over_the_websocket(local):
    b, http, _ = local

    async def ask(ws, **request):
        await ws.send_json(request)
        while True:
            frame = await asyncio.wait_for(ws.receive_json(), 5)
            if frame["type"] == "result":
                return frame

    async with http.ws_connect("/ws", headers=AUTH) as ws:
        for request in (
            {"command": "interrupt_begin", "release_audio": "yes"},
            {"command": "interrupt_begin", "resume": None},
            {"command": "interrupt_begin", "release_audio": True, "later": True},
            {"command": "interrupt_end", "interruption_id": "x", "resume": None},
            {"command": "interrupt_end", "interruption_id": "x", "release_audio": True},
        ):
            refused = await ask(ws, id="bad " + json.dumps(request), **request)
            assert refused["error"]["code"] == "invalid_request"
        reply = (await ask(ws, id="r1", command="interrupt_begin", release_audio=True))["result"]
        assert reply["players"] == [{"player": "mpris::1", "app": None, "released": None}]
        ended = await ask(
            ws, id="r2", command="interrupt_end", interruption_id=reply["interruption_id"], resume=False
        )
        assert ended["result"] == {}
        plain = (await ask(ws, id="r3", command="interrupt_begin", release_audio=False))["result"]
        assert set(plain) == {"interruption_id"}
    assert b.sessions.mpris.calls == [("mpris::1", "pause")]


@pytest.mark.parametrize("end,expected", [({}, ["pause"]), ({"resume": True}, ["pause", "play"])])
async def test_resume_at_begin_over_the_websocket(local, end, expected):
    b, http, _ = local
    async with http.ws_connect("/ws", headers=AUTH) as ws:

        async def ask(**request):
            await ws.send_json(request)
            while (frame := await asyncio.wait_for(ws.receive_json(), 5))["type"] != "result":
                pass
            return frame["result"]

        begun = await ask(id="r1", command="interrupt_begin", resume=False)
        assert set(begun) == {"interruption_id"} and b.sessions.listing()[0]["resume"] is False
        assert await ask(id="r2", command="interrupt_end", **begun, **end) == {}
    assert [command for _, command in b.sessions.mpris.calls] == expected


async def test_interruptions_need_the_sessions_module(bridge):
    b, http = bridge
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        for request in (
            {"id": "a", "command": "interrupt_begin"},
            {"id": "b", "command": "interrupt_end", "interruption_id": "x"},
        ):
            await ws.send_json(request)
            assert (await ws.receive_json())["error"]["code"] == "unsupported"
    assert not b.owned("glance")


async def test_local_commands_are_recorded_with_their_transport(local, recorder):
    b, _, call = local
    b.diagnostics = recorder
    await execute(call, {"id": "l1", "command": "get_state"})
    assert [(row["command"], row["transport"]) for row in recorder.to_dict(b)["commands"]] == [
        ("get_state", "local")
    ]


async def test_couchloom_cast_may_guard_while_its_name_is_on_the_bus(local, peers):
    b, _, call = local
    reply = await call("Interruptions", "Guard", "cast", "surface incoming_cast")
    assert reply.error_name == "org.bigscreen.Bridge.Error.UnknownOwner"
    cast = await start(b, peers, "cast")
    guard = (await call("Interruptions", "Guard", "cast", "surface incoming_cast")).body[0]
    assert b.sessions.interruptions[guard]["owner"] == "cast"
    assert b.sessions.mpris.calls == []  # a guard pauses nothing
    cast.stop()  # the receiver went away: its guard ends by itself
    await until(lambda: guard not in b.sessions.interruptions)


async def test_a_selection_that_reaches_no_client_is_not_delivered(local, peers):
    """One whose token was revoked, or whose connection broke, is still in the list until it is sent to."""
    b, http, call = local
    await start(b, peers, "glance", state_of("glance", **CARDS))
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        (client,) = b.clients
        b.client_auth[client] = "Bearer revoked"
        reply = await glance(call, SELECT)
    assert reply["error"]["code"] == "unavailable"


async def test_a_selection_that_reaches_one_of_two_clients_is_delivered(local, peers):
    b, http, call = local
    await start(b, peers, "glance", state_of("glance", **CARDS))
    async with (
        http.ws_connect("/ws", headers=AUTH) as first,
        http.ws_connect("/ws", headers=AUTH) as second,
    ):
        await first.receive_json()
        await second.receive_json()
        b.client_auth[next(iter(b.clients))] = "Bearer revoked"
        assert (await glance(call, SELECT))["result"] == {"delivered": True}
