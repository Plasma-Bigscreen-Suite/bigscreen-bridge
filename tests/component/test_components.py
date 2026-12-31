"""Glance, Ambient and Assist on a private session bus: what the bridge reports and forwards."""

import asyncio
import contextlib
import copy
import json
from unittest.mock import Mock

import pytest
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.components import NAMES, STATE_LIMIT, Components
from bigscreen_bridge.server import significant
from bigscreen_bridge.sessions import SessionController
from component_peers import CARDS, state_of, until
from test_sessions import Registry

FEATURES = [
    "cards",
    "cast",
    "components",
    "events",
    "interruption_list",
    "interruptions",
    "overlay_lifecycle",
]


async def on_bus(connection):
    components = Components(connection)
    for hook in components.hooks.values():
        await hook.subscribe()
    return components


async def refresh(components):
    for hook in components.hooks.values():
        await hook.refresh()


async def test_a_component_on_the_bus_appears_in_the_snapshot(bridge, bus, peers):
    b, _ = bridge
    glance = await peers("glance")
    b.components = await on_bus(bus)
    await refresh(b.components)
    snapshot = b.snapshot()
    assert snapshot["components"] == {"glance": glance.state}
    assert snapshot["features"] == FEATURES
    assert b.components.state("glance") == "idle"
    assert b.components.state("ambient") is None


async def test_a_bridge_without_the_module_has_neither_key(bridge):
    b, _ = bridge
    assert b.components is None
    snapshot = b.snapshot()
    assert "components" not in snapshot and "features" not in snapshot


async def test_an_absent_component_has_no_key_and_is_not_called(bridge, bus):
    b, _ = bridge
    b.components = await on_bus(bus)
    sent = []
    for hook in b.components.hooks.values():
        hook.transport = sent.append
    await refresh(b.components)
    assert b.snapshot()["components"] == {}
    assert sent == []
    assert all(hook.owner is None and hook.state is None for hook in b.components.hooks.values())


async def test_a_component_that_leaves_disappears_at_once(bus, peers):
    assistant = await peers("assist")
    components = await on_bus(bus)
    hook = components.hooks["assist"]
    await hook.refresh()
    assert hook.owner and hook.state
    hook.on_change, hook.on_owner_lost = Mock(), Mock()
    assistant.stop()
    await until(lambda: hook.owner is None)
    assert hook.state is None
    assert components.snapshot() == {}
    hook.on_change.assert_called_once_with()
    hook.on_owner_lost.assert_called_once_with()


async def test_a_component_that_starts_later_appears(bus, peers):
    components = await on_bus(bus)
    hook = components.hooks["ambient"]
    hook.on_change, hook.on_owner_lost = Mock(), Mock()
    ambient = await peers("ambient")
    await until(lambda: hook.owner is not None)
    hook.on_change.assert_called_once_with()
    hook.on_owner_lost.assert_not_called()  # arriving is not leaving
    assert hook.dirty
    await hook.refresh()
    assert components.snapshot() == {"ambient": ambient.state}
    ambient.change(state="active")
    await until(lambda: hook.on_change.call_count == 2)
    assert hook.pushed and hook.stale
    await hook.refresh()
    assert components.state("ambient") == "active"


INVALID = {
    "not an object": lambda state: ["glance"],
    "protocol 2": lambda state: {**state, "protocol": 2},
    "wrong component": lambda state: {**state, "component": "ambient"},
    "unknown state": lambda state: {**state, "state": "cancelled"},
    "ready not a boolean": lambda state: {**state, "ready": 1},
    "capabilities not a list": lambda state: {**state, "capabilities": "show"},
    "capabilities not strings": lambda state: {**state, "capabilities": ["show", 1]},
    "too large": lambda state: {**state, "padding": "x" * STATE_LIMIT},
}


@pytest.mark.parametrize("change", INVALID.values(), ids=INVALID.keys())
async def test_an_invalid_state_is_not_published(bridge, bus, peers, change, recorder):
    b, _ = bridge
    await peers("glance", change(state_of("glance")))
    b.components = await on_bus(bus)
    hook = b.components.hooks["glance"]
    hook.recorder = recorder
    await hook.refresh()
    assert hook.owner is not None and hook.state is None
    assert b.snapshot()["components"] == {}
    assert recorder.hooks["glance"]["last_read_ok"] is False
    assert recorder.hooks["glance"]["last_error"]["code"] == "invalid_response"


async def test_a_valid_read_is_recorded(bus, peers, recorder):
    await peers("glance")
    components = await on_bus(bus)
    hook = components.hooks["glance"]
    hook.recorder = recorder
    await hook.refresh()
    assert recorder.hooks["glance"]["last_read_ok"] is True


def test_component_state_is_compared_verbatim():
    snapshot = {"type": "state", "components": {name: state_of(name) for name in NAMES}}
    original = copy.deepcopy(snapshot)
    changed = copy.deepcopy(snapshot)
    changed["components"]["assist"]["state"] = "listening"
    assert significant(snapshot) == significant(copy.deepcopy(snapshot))
    assert significant(snapshot) != significant(changed)
    assert snapshot == original


def test_take_changes_remembers_what_it_returned():
    components = Components(None)
    hook = components.hooks["glance"]
    hook.owner, hook.state = ":1.9", state_of("glance")
    assert components.take_changes() == ({}, {"glance": hook.state})
    hook.state = None
    assert components.take_changes() == ({"glance": state_of("glance")}, {})


AUTH = {"Authorization": "Bearer " + "a" * 48}
NOTE = {"type": "notification", "title": "Washer done"}


async def ask(ws, request):
    """Send one command; return its result frame and the state frames that came before it."""
    await ws.send_json(request)
    states = []
    while True:
        frame = await asyncio.wait_for(ws.receive_json(), 5)
        if frame["type"] == "result":
            return frame, states
        states.append(frame)


@pytest.fixture
async def wired(bridge, bus, peers):
    """The in-process bridge with every component hook on the private bus."""
    b, http = bridge
    b.components = await on_bus(bus)
    started = {}

    async def start(name, state=None):
        started[name] = await peers(name, state)
        hook = b.components.hooks[name]
        await until(lambda: hook.owner is not None)
        await hook.refresh()
        await b.notify()  # the bridge has seen it, and announced its arrival
        return started[name]

    return b, http, start


async def test_a_command_is_forwarded_as_one_execute(wired):
    _, http, start = wired
    glance = await start("glance")
    glance.replies["show"] = {"overlay_id": "ov-1"}
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        reply, states = await ask(ws, {"id": "c1", "command": "glance_show", "content": NOTE, "duration": 5})
    assert reply == {"type": "result", "id": "c1", "ok": True, "result": {"overlay_id": "ov-1"}}
    assert glance.requests == [{"id": "c1", "command": "show", "content": NOTE, "duration": 5}]
    assert [frame["type"] for frame in states] == ["state"]
    assert states[0]["components"]["glance"] == glance.state


CARD = {
    "type": "card",
    "schema": 1,
    "layout": "list",
    "title": "Über \U0001f3ac",
    "summary": "Zwei Filme",
    "expires": 300,
    "items": [{"label": "Alien", "detail": "1979", "ref": "A" * 22}, {"label": "Aliens"}],
    "actions": [{"label": "Weiter", "ref": "b_-" + "0" * 19}],
}


async def test_card_is_forwarded_unchanged(wired):
    _, http, start = wired
    glance = await start("glance", state_of("glance", **CARDS))
    glance.replies["show"] = {"overlay_id": "ov-1"}
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        reply, _ = await ask(ws, {"id": "c1", "command": "glance_show", "content": CARD, "key": "couchloom"})
    assert reply["ok"] and reply["result"] == {"overlay_id": "ov-1"}
    assert glance.requests == [{"id": "c1", "command": "show", "content": CARD, "key": "couchloom"}]


async def test_a_card_never_reaches_a_glance_without_cards(wired):
    _, http, start = wired
    glance = await start("glance")
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        reply, _ = await ask(ws, {"id": "c1", "command": "glance_show", "content": CARD})
    assert reply["error"]["code"] == "unsupported"
    assert glance.requests == []


async def test_a_card_with_half_a_character_in_a_key_is_answered(wired):
    _, http, start = wired
    glance = await start("glance", state_of("glance", **CARDS))
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        content = {**CARD, "\ud83d": "x"}
        reply, _ = await ask(ws, {"id": "c1", "command": "glance_show", "content": content})
    assert reply["id"] == "c1" and reply["error"] == {"code": "invalid_request", "message": "Invalid card"}
    assert glance.requests == []


async def test_the_largest_card_fits_what_glance_reads(wired):
    """Glance reads at most 16 KiB, which a card at its own limit would exceed if it were escaped."""
    b, http, start = wired
    glance = await start("glance", state_of("glance", **CARDS))
    hook, sent = b.components.hooks["glance"], []
    transport = hook.transport

    async def measured(payload):
        sent.append(payload)
        return await transport(payload)

    hook.transport = measured
    card = {**CARD, "items": [{"label": "\u6620" * 120, "detail": "\u753b" * 40}] * 22}
    request = {"id": "c1", "command": "glance_show", "content": card}
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        await ws.send_str(json.dumps(request, ensure_ascii=False))
        async with asyncio.timeout(5):
            while (reply := await ws.receive_json())["type"] != "result":
                pass
    assert reply["ok"], reply
    assert glance.requests == [{"id": "c1", "command": "show", "content": card}]
    assert len(json.dumps(card)) > 16384 > len(sent[0].encode()) > 11000


async def test_half_a_character_in_another_command_still_reaches_glance(wired):
    b, _, start = wired
    glance = await start("glance")
    note = {**NOTE, "message": "\ud83d"}  # valid JSON as an escape, but not UTF-8
    await b.execute({"id": "c1", "command": "glance_show", "content": note})
    assert glance.requests == [{"id": "c1", "command": "show", "content": note}]


@pytest.mark.parametrize(
    "name,request_,forwarded",
    [
        (
            "ambient",
            {"command": "ambient_configure", "burn_in_protection": "strong", "min_resolution": "hd"},
            {"command": "configure", "burn_in_protection": "strong", "min_resolution": "hd"},
        ),
        (
            "ambient",
            {"command": "ambient_configure", "picture_shape": "panorama", "style": "panorama"},
            {"command": "configure", "picture_shape": "panorama", "style": "panorama"},
        ),
        (
            "ambient",
            {"command": "ambient_configure", "scenery": "motion"},
            {"command": "configure", "scenery": "motion"},
        ),
        (
            "ambient",
            {
                "command": "ambient_configure",
                "clock_position": "top",
                "text_color": "dim",
                "relocate_minutes": 2,
            },
            {"command": "configure", "clock_position": "top", "text_color": "dim", "relocate_minutes": 2},
        ),
        (
            "assist",
            {"command": "assist_toggle", "source": "home_assistant"},
            {"command": "toggle", "source": "home_assistant"},
        ),
        (
            "assist",
            {"command": "assist_activate", "source": "home_assistant", "mode": "hold"},
            {"command": "activate", "source": "home_assistant", "mode": "hold"},
        ),
        ("assist", {"command": "assist_finish"}, {"command": "finish"}),
    ],
)
async def test_the_newer_settings_and_commands_are_forwarded(wired, name, request_, forwarded):
    _, http, start = wired
    component = await start(name)
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        reply, _ = await ask(ws, {"id": "c1", **request_})
    assert reply["ok"], reply
    assert component.requests == [{"id": "c1", **forwarded}]


async def test_a_value_ambient_does_not_have_never_reaches_it(wired):
    _, http, start = wired
    ambient = await start("ambient")
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        reply, _ = await ask(ws, {"id": "c1", "command": "ambient_configure", "clock_position": "center"})
    assert reply["error"] == {"code": "invalid_request", "message": "Unknown option"}
    assert ambient.requests == []


# What the Home Assistant integration sends when a voice timer of this television finishes.
TIMER_FINISHED = {
    "content": {"type": "notification", "title": "Timer finished", "message": "Pasta"},
    "key": "timer.01jh2v3q4r5s6t7v8w9x0y1z2a",
}


async def test_a_finished_timer_is_announced_as_an_ordinary_notification(wired):
    _, http, start = wired
    glance = await start("glance")
    glance.replies["show"] = {"overlay_id": "ov-7"}
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        reply, _ = await ask(ws, {"id": "t1", "command": "glance_show", **TIMER_FINISHED})
    assert reply["ok"] and reply["result"] == {"overlay_id": "ov-7"}
    assert glance.requests == [{"id": "t1", "command": "show", **TIMER_FINISHED}]


@pytest.mark.parametrize(
    "change",
    [
        {"key": "timer." + "a" * 59},  # longer than a key may be
        {"key": "timer.01JH2V3Q"},  # keys are lower case
        {"content": {**TIMER_FINISHED["content"], "message": "x" * 501}},
        {"content": {**TIMER_FINISHED["content"], "message": "Pasta\n"}},
        {"priority": 101},  # if a client ever adds one, it is bounded like any other
    ],
)
async def test_a_timer_notification_out_of_bounds_never_reaches_glance(wired, change):
    _, http, start = wired
    glance = await start("glance")
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        reply, _ = await ask(ws, {"id": "t1", "command": "glance_show", **TIMER_FINISHED, **change})
    assert reply["error"]["code"] == "invalid_request"
    assert glance.requests == []


async def test_an_ambient_that_does_not_know_scenery_refuses_it_itself(wired):
    """`scenery` is checked and forwarded; an older Ambient's own refusal reaches the client."""
    _, http, start = wired
    ambient = await start("ambient")
    refusal = {"code": "invalid_request", "message": "Unknown setting: scenery"}
    ambient.replies["configure"] = {"error": refusal}
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        reply, _ = await ask(ws, {"id": "c1", "command": "ambient_configure", "scenery": "photos"})
    assert reply["ok"] is False and reply["error"] == refusal
    assert ambient.requests == [{"id": "c1", "command": "configure", "scenery": "photos"}]


async def test_a_scenery_ambient_does_not_have_never_reaches_it(wired):
    _, http, start = wired
    ambient = await start("ambient")
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        reply, _ = await ask(ws, {"id": "c1", "command": "ambient_configure", "scenery": "video"})
    assert reply["error"] == {"code": "invalid_request", "message": "Unknown option"}
    assert ambient.requests == []


async def test_scenery_and_footage_reach_the_client_as_ambient_reports_them(wired):
    b, http, start = wired
    ambient = await start("ambient")
    footage = {"available": True, "scene": "shore-1", "offline": ["shore-1", "creek-2"]}
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        first = await ws.receive_json()
        assert first["components"]["ambient"]["footage"] == ambient.state["footage"]
        ambient.change(scenery="motion", footage=footage)
        await until(lambda: b.components.hooks["ambient"].dirty)
        await b.components.hooks["ambient"].refresh()
        await b.notify()
        frame = await asyncio.wait_for(ws.receive_json(), 5)
    assert frame["components"]["ambient"]["scenery"] == "motion"
    assert frame["components"]["ambient"]["footage"] == footage


@pytest.mark.parametrize(
    "request_",
    [
        {"command": "glance_dismiss"},
        {"command": "ambient_stop"},
        {"command": "assist_cancel"},
    ],
)
async def test_a_command_for_an_absent_component_is_unsupported(wired, request_):
    _, http, _ = wired
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        reply, _ = await ask(ws, {"id": "c1", **request_})
    assert not reply["ok"] and reply["error"]["code"] == "unsupported"


async def test_without_the_module_a_command_is_unsupported(bridge):
    b, _ = bridge
    with pytest.raises(BridgeError) as caught:
        await b.execute({"id": "c1", "command": "glance_toggle"})
    assert caught.value.code == "unsupported"


async def test_a_component_error_passes_through_with_its_code(wired, recorder):
    b, http, start = wired
    b.diagnostics = recorder
    glance = await start("glance")
    glance.replies["show"] = {"error": {"code": "untrusted", "message": "Origin is not trusted"}}
    content = {"type": "image", "url": "https://elsewhere.example/a.jpg"}
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        reply, _ = await ask(ws, {"id": "c1", "command": "glance_show", "content": content})
    assert reply["ok"] is False and reply["error"]["code"] == "untrusted"
    assert recorder.hooks["glance"]["last_error"]["code"] == "untrusted"
    assert len(glance.requests) == 1


CAMERA = {
    "type": "camera",
    "entity": "camera.front_door",
    "sources": [{"kind": "mjpeg", "url": "http://ha.lan:8123/api/camera_proxy_stream/camera.front_door"}],
}


@pytest.mark.parametrize(
    "error,expected",
    [
        ({"code": "untrusted", "message": "m", "origin": "http://ha.lan:8123"}, "http://ha.lan:8123"),
        ({"code": "untrusted", "message": "m", "origin": "javascript:alert(1)"}, None),
        ({"code": "busy", "message": "m", "origin": "http://ha.lan:8123"}, None),
        ({"code": "untrusted", "message": "m"}, None),
    ],
)
async def test_the_refused_origin_of_a_camera_is_passed_on(wired, recorder, error, expected):
    b, http, start = wired
    b.diagnostics = recorder
    glance = await start("glance")
    glance.replies["show"] = {"error": error}
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        reply, _ = await ask(ws, {"id": "c1", "command": "glance_show", "content": CAMERA})
    assert reply["ok"] is False and reply["error"]["code"] == error["code"]
    assert reply["error"].get("origin") == expected
    assert set(reply["error"]) == {"code", "message"} | ({"origin"} if expected else set())
    # Diagnostics keep the code only.
    assert "ha.lan" not in json.dumps(recorder.hooks["glance"])


async def test_an_invalid_command_never_reaches_the_component(wired):
    _, http, start = wired
    glance = await start("glance")
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        reply, _ = await ask(ws, {"id": "c1", "command": "glance_show", "content": {**NOTE, "x": 1}})
    assert reply["error"]["code"] == "invalid_request"
    assert glance.requests == []


async def test_a_slow_launch_does_not_delay_an_overlay(wired):
    b, _, start = wired
    glance = await start("glance")
    async with b.lock:  # held by a 25 s cold launch
        result = await asyncio.wait_for(b.execute({"id": "c1", "command": "glance_dismiss"}), 2)
    assert result == {}
    assert glance.requests == [{"id": "c1", "command": "dismiss"}]


async def test_new_commands_are_named_in_diagnostics(wired, recorder):
    b, http, start = wired
    b.diagnostics = recorder
    await start("assist")
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        await ask(ws, {"id": "c1", "command": "assist_activate", "source": "home_assistant"})
        await ask(ws, {"id": "c2", "command": "interrupt_end", "interruption_id": "x"})
    commands = recorder.to_dict(b)["commands"]
    assert [row["command"] for row in commands] == ["assist_activate", "interrupt_end"]
    components = recorder.to_dict(b)["components"]
    assert components["assist"] == {
        "present": True,
        "ready": True,
        "state": "idle",
        "last_read_ok": None,
        "last_error": None,
    }
    assert components["glance"]["present"] is False and components["glance"]["state"] is None


async def test_diagnostics_show_the_last_failed_read(wired, recorder):
    b, _, start = wired
    b.diagnostics = recorder
    await start("ambient", state_of("ambient", protocol=2))
    hook = b.components.hooks["ambient"]
    hook.recorder = recorder
    await hook.refresh()
    row = recorder.to_dict(b)["components"]["ambient"]
    assert row["present"] is False and row["last_read_ok"] is False
    assert row["last_error"]["code"] == "invalid_response"
    assert "diagnostics" not in json.dumps(b.snapshot())


async def test_existing_commands_answer_as_before(bridge, wired):
    plain, _ = bridge
    plain.components = None
    _, http, _ = wired
    replies = {}
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        for request in (
            {"id": "e1", "command": "get_state"},
            {"id": "e2", "command": "focus", "app": "kodi"},
            {"id": "e3", "command": "launch_rocket"},
            {"id": "e4", "command": "pause_all"},
        ):
            reply, _ = await ask(ws, request)
            replies[request["id"]] = reply
    assert replies["e1"]["ok"] and replies["e1"]["result"]["type"] == "state"
    assert replies["e2"]["error"] == {"code": "unknown_app", "message": "Unknown application"}
    assert replies["e3"]["error"] == {"code": "unsupported", "message": "Command is not supported"}
    assert replies["e4"]["error"]["code"] == "unsupported"


async def test_events_follow_the_state_frame(wired):
    b, http, start = wired
    glance = await start("glance")
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        glance.change(state="passive", active={"overlay_id": "ov-9", "presentation": "passive"})
        hook = b.components.hooks["glance"]
        await until(lambda: hook.dirty)
        await hook.refresh()
        await b.notify()
        state = await asyncio.wait_for(ws.receive_json(), 5)
        event = await asyncio.wait_for(ws.receive_json(), 5)
    assert state["type"] == "state" and state["components"]["glance"]["state"] == "passive"
    assert event["type"] == "event" and event["event"] == "overlay_shown"
    assert event["data"] == {
        "overlay_id": "ov-9",
        "key": None,
        "content_type": None,
        "presentation": "passive",
        "camera": None,
        "experience": None,
        "priority": None,
        "expires_at": None,
    }
    assert isinstance(event["at"], float)


async def test_the_same_change_is_announced_once(wired):
    b, http, start = wired
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        await start("assist")  # notifies once
        await b.notify()
        await b.notify()
        frames = []
        with contextlib.suppress(TimeoutError):
            while True:
                frames.append(await asyncio.wait_for(ws.receive_json(), 0.3))
    events = [frame for frame in frames if frame["type"] == "event"]
    assert [(e["event"], e["data"]) for e in events] == [("component_available", {"component": "assist"})]
    assert [frame["type"] for frame in frames] == ["state", "event", "state", "state"]


STREMIO = {"id": "w-stremio", "desktop": "io.github.shreyasajj.StremioTV"}
YOUTUBE = {"id": "w-youtube", "desktop": "rocks.shy.VacuumTube"}


def two_players(b):
    """Both apps play; without a focused app, VacuumTube would be picked as now playing."""
    players = {
        key: {"id": key, "app": app, "state": "playing", "available": True, "role": "video", "media": {}}
        for key, app in (("mpris::1", "vacuumtube"), ("mpris::2", "stremio"))
    }
    b.sessions = SessionController(b, Registry(players))
    return b.sessions


@pytest.mark.parametrize("mode", ["interactive", "fullscreen"])
async def test_a_fullscreen_overlay_keeps_the_application_active(wired, mode):
    b, _, start = wired
    sessions = two_players(b)
    b.wm.windows = [YOUTUBE, {**STREMIO, "active": True}]
    b.wm.last_active = "w-stremio"
    await start("glance", state_of("glance", state=mode))
    b.wm.windows = [YOUTUBE, STREMIO]  # the layer surface holds the keyboard
    await sessions.observe()
    snapshot = b.snapshot()
    assert snapshot["active_app"] == "stremio"
    assert snapshot["now_playing"]["app"] == "stremio"
    await sessions.execute("pause_active")
    assert sessions.mpris.calls == [("mpris::2", "pause")]


async def test_a_passive_overlay_changes_nothing(wired):
    b, _, start = wired
    b.wm.windows, b.wm.last_active = [STREMIO], "w-stremio"
    await start("glance", state_of("glance", state="passive"))
    assert b.snapshot()["active_app"] is None


async def test_going_home_still_clears_the_active_application(wired):
    b, _, start = wired
    b.wm.windows, b.wm.last_active = [STREMIO], "w-stremio"
    await start("glance")
    assert b.snapshot()["active_app"] is None


async def test_a_closed_window_is_not_kept(wired):
    b, _, start = wired
    b.wm.windows, b.wm.last_active = [YOUTUBE], "w-stremio"
    await start("glance", state_of("glance", state="fullscreen"))
    assert b.snapshot()["active_app"] is None


async def test_an_ordinary_window_in_front_wins(wired):
    b, _, start = wired
    ambient = {"id": "w-ambient", "desktop": "org.bigscreen.Ambient", "active": True}
    b.wm.windows, b.wm.last_active = [STREMIO, ambient], "w-stremio"
    await start("glance", state_of("glance", state="fullscreen"))
    assert b.snapshot()["active_app"] is None


async def test_without_glance_nothing_changes(bridge, wired):
    b, _, _ = wired
    b.wm.windows, b.wm.last_active = [STREMIO], "w-stremio"
    assert b.snapshot()["active_app"] is None
    plain, _ = bridge
    plain.components = None
    assert plain.snapshot()["active_app"] is None


async def test_a_window_report_without_an_active_window_reads_glance_first(wired):
    b, http, start = wired
    glance = await start("glance")
    b.wm.windows, b.wm.last_active = [{**STREMIO, "active": True}], "w-stremio"
    glance.state["state"] = "fullscreen"  # set before the surface is mapped, not yet announced
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        b.wm.windows = [STREMIO]
        await b.window_changed()
        frame = await asyncio.wait_for(ws.receive_json(), 5)
    assert frame["active_app"] == "stremio"
    assert frame["components"]["glance"]["state"] == "fullscreen"


async def test_a_window_report_with_an_active_window_does_not_read_glance(wired):
    b, _, start = wired
    await start("glance")
    hook = b.components.hooks["glance"]
    hook.request = Mock(side_effect=AssertionError("not called"))
    b.wm.windows = [{**STREMIO, "active": True}]
    await b.window_changed()
    assert b.snapshot()["active_app"] == "stremio"


async def test_couchloom_cast_is_a_component_and_its_commands_are_forwarded(wired):
    _, http, start = wired
    allowed = ["get_state", "send", "enqueue", "stop"]  # the owner did not allow play/pause/skip
    cast = await start("cast", state_of("cast", capabilities=allowed))
    cast.replies["send"] = {"command_id": "c-1", "status": "awaiting_approval", "action": "ask"}
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        first = await ws.receive_json()
        assert first["components"]["cast"] == cast.state
        assert "cast" in first["features"]
        reply, _ = await ask(
            ws, {"id": "h1", "command": "cast_send", "url": "https://youtu.be/x", "action": "play_now"}
        )
        refused, _ = await ask(ws, {"id": "h2", "command": "cast_control", "action": "pause"})
    assert reply["ok"] and reply["result"]["status"] == "awaiting_approval"
    sent = {"id": "h1", "command": "send", "url": "https://youtu.be/x", "action": "play_now"}
    assert cast.requests == [sent]
    assert refused["error"]["code"] == "unsupported"  # Cast does not list `control`


async def test_couchloom_cast_arriving_and_leaving_is_announced_and_nothing_else(wired):
    b, http, start = wired
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        cast = await start("cast")
        frames = [await asyncio.wait_for(ws.receive_json(), 5) for _ in range(2)]
        cast.change(state="paused", queue_length=4)
        await until(lambda: b.components.hooks["cast"].dirty)
        await b.components.hooks["cast"].refresh()
        await b.notify()
        changed = await asyncio.wait_for(ws.receive_json(), 5)
    assert [f["type"] for f in frames] == ["state", "event"]
    assert frames[1]["event"] == "component_available" and frames[1]["data"] == {"component": "cast"}
    assert changed["type"] == "state" and changed["components"]["cast"]["queue_length"] == 4
