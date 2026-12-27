"""A camera overlay's life through the real bridge, with a stand-in Glance on a private bus.

Home Assistant shows a camera until it is dismissed, dismisses or expands it by its key, and hears
each step (shown, expanded, minimized, dismissed and why) as events after the state frame.
A client that connects later reads the overlay from the snapshot; nothing is replayed to it.
"""

import asyncio
import contextlib

import pytest
from bigscreen_bridge.components import Components
from component_peers import until

AUTH = {"Authorization": "Bearer " + "a" * 48}
SOURCES = [{"kind": "hls", "url": "http://ha.local:8123/api/hls/t/master.m3u8"}]
DOOR_CAMERA = {"type": "camera", "entity": "camera.front_door", "sources": SOURCES}
DOOR = {
    "overlay_id": "ov-1",
    "key": "doorbell",
    "content_type": "camera",
    "presentation": "passive",
    "title": "Front door",
    "priority": 80,
    "expandable": True,
    "camera": "camera.front_door",
    "expires_at": None,  # shown until dismissed
}
ABOUT = {key: DOOR[key] for key in ("overlay_id", "key", "content_type", "presentation", "camera")}
ABOUT["experience"] = None
RECORDS = ["key_targets", "overlay_events"]  # a Glance that takes `key` itself and records dismissals


@pytest.fixture
async def tv(bridge, bus, peers):
    """The bridge, its HTTP client, and a stand-in Glance it has already seen."""
    b, http = bridge
    b.components = Components(bus)
    for hook in b.components.hooks.values():
        await hook.subscribe()

    async def start(**state):
        glance = await peers("glance")
        glance.state.update(state)
        hook = b.components.hooks["glance"]
        await until(lambda: hook.owner is not None)
        await hook.refresh()
        await b.notify()
        return glance

    return b, http, start


async def frames(ws, wait=0.3):
    """Every frame that arrives until the connection has been quiet for `wait` seconds."""
    received = []
    with contextlib.suppress(TimeoutError):
        while True:
            received.append(await asyncio.wait_for(ws.receive_json(), wait))
    return received


def events(received):
    return [(frame["event"], frame["data"]) for frame in received if frame["type"] == "event"]


async def command(ws, request):
    await ws.send_json(request)
    received = await frames(ws)
    (reply,) = [frame for frame in received if frame["type"] == "result"]
    return reply, received


async def glance_changes(b, glance, **changes):
    """Glance changes its state and announces it; the bridge reads it as its loop would."""
    glance.change(**changes)
    hook = b.components.hooks["glance"]
    await until(lambda: hook.dirty)
    await hook.refresh()
    await b.notify()


async def test_a_camera_shown_until_dismissed_reaches_glance_and_is_announced(tv):
    b, http, start = tv
    glance = await start()
    glance.replies["show"] = {"overlay_id": "ov-1"}
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        show = {
            "id": "s1",
            "command": "glance_show",
            "content": DOOR_CAMERA,
            "duration": 0,
            "key": "doorbell",
        }
        reply, _ = await command(ws, show)
        assert reply["ok"] and reply["result"] == {"overlay_id": "ov-1"}
        assert glance.requests == [
            {"id": "s1", "command": "show", "content": DOOR_CAMERA, "duration": 0, "key": "doorbell"}
        ]
        await glance_changes(b, glance, state="passive", active=DOOR)
        received = await frames(ws)
    assert [frame["type"] for frame in received] == ["state", "event"]
    assert received[0]["components"]["glance"]["active"] == DOOR
    assert events(received) == [("overlay_shown", {**ABOUT, "priority": 80, "expires_at": None})]


async def test_expanding_and_minimizing_by_key_with_an_older_glance(tv):
    b, http, start = tv
    glance = await start(state="passive", active=DOOR)
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        reply, _ = await command(ws, {"id": "e1", "command": "glance_expand", "key": "doorbell"})
        assert reply["ok"], reply
        await glance_changes(b, glance, state="fullscreen", active={**DOOR, "presentation": "fullscreen"})
        expanded = events(await frames(ws))
        reply, _ = await command(ws, {"id": "m1", "command": "glance_minimize", "key": "doorbell"})
        await glance_changes(b, glance, state="passive", active=DOOR)
        minimized = events(await frames(ws))
        missing, _ = await command(ws, {"id": "x1", "command": "glance_dismiss", "key": "garden"})
    # The older Glance takes an overlay_id only: the bridge found it by the key.
    assert glance.requests == [
        {"id": "e1", "command": "expand", "overlay_id": "ov-1"},
        {"id": "m1", "command": "minimize", "overlay_id": "ov-1"},
    ]
    assert expanded == [("overlay_expanded", {**ABOUT, "presentation": "fullscreen"})]
    assert minimized == [("overlay_minimized", ABOUT)]
    assert missing["error"]["code"] == "not_found"


async def test_dismissing_by_key_is_reported_with_glance_s_reason(tv):
    b, http, start = tv
    glance = await start(state="passive", active=DOOR, features=RECORDS, last_dismissed=None)
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        reply, _ = await command(ws, {"id": "d1", "command": "glance_dismiss", "key": "doorbell"})
        assert reply["ok"], reply
        last = {**ABOUT, "cameras": ["camera.front_door"], "event": "dismissed", "reason": "command", "at": 1}
        await glance_changes(b, glance, state="idle", active=None, last_dismissed=last)
        received = await frames(ws)
    assert glance.requests == [{"id": "d1", "command": "dismiss", "key": "doorbell"}]  # Glance's own key
    assert received[0]["type"] == "state"
    assert received[0]["components"]["glance"]["last_dismissed"] == last
    assert events(received) == [("overlay_dismissed", {**ABOUT, "reason": "command"})]


@pytest.mark.parametrize("reason", ["timeout", "user", "error"])
async def test_a_dismissal_on_the_television_is_reported_with_its_reason(tv, reason):
    b, http, start = tv
    glance = await start(state="fullscreen", active={**DOOR, "presentation": "fullscreen"}, features=RECORDS)
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        last = {**ABOUT, "presentation": "fullscreen", "reason": reason, "at": 1}
        await glance_changes(b, glance, state="idle", active=None, last_dismissed=last)
        received = events(await frames(ws))
    assert received == [("overlay_dismissed", {**ABOUT, "presentation": "fullscreen", "reason": reason})]


async def test_glance_leaving_takes_its_overlay_with_it(tv):
    b, http, start = tv
    glance = await start(state="passive", active=DOOR)
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        glance.stop()
        hook = b.components.hooks["glance"]
        await until(lambda: hook.owner is None)
        await b.notify()
        received = await frames(ws)
    assert "glance" not in received[0]["components"]
    assert events(received) == [
        ("overlay_dismissed", {**ABOUT, "reason": "unavailable"}),
        ("component_unavailable", {"component": "glance"}),
    ]


async def test_a_client_that_connects_later_reads_the_overlay_and_hears_nothing_old(tv):
    b, http, start = tv
    last = {**ABOUT, "reason": "timeout", "at": 1}
    glance = await start(state="passive", active=DOOR, features=RECORDS, last_dismissed=None)
    # Shown and dismissed while no client was connected: announced to nobody, kept for nobody.
    await glance_changes(b, glance, state="idle", active=None, last_dismissed=last)
    await glance_changes(b, glance, state="passive", active={**DOOR, "overlay_id": "ov-2"})
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        first = await ws.receive_json()
        received = await frames(ws)
    assert first["type"] == "state"
    assert first["features"] == [
        "cards",
        "cast",
        "components",
        "events",
        "interruption_list",
        "interruptions",
        "overlay_lifecycle",
    ]
    assert first["components"]["glance"]["active"]["overlay_id"] == "ov-2"
    assert first["components"]["glance"]["last_dismissed"] == last
    assert received == []
