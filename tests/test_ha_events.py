"""Bridge events reach Home Assistant's event bus and the integration's listeners."""

import asyncio
import logging

from custom_components.bigscreen_bridge.coordinator import EVENT
from component_peers import until

SHOWN = {
    "overlay_id": "ov-1",
    "key": "doorbell",
    "content_type": "camera",
    "presentation": "passive",
    "priority": 80,
}


def event(name, data, at=1796000000.5):
    return {"type": "event", "event": name, "at": at, "data": data}


def capture(coordinator):
    fired, heard = [], []
    coordinator.hass.bus.async_listen(EVENT, lambda e: fired.append(dict(e.data)))
    coordinator.async_add_event_listener(lambda name, data: heard.append((name, data)))
    return fired, heard


async def test_an_event_frame_reaches_the_listener_and_the_bus(coordinator, bridge):
    b, _ = bridge
    fired, heard = capture(coordinator)
    await b.broadcast(event("overlay_shown", SHOWN))
    await until(lambda: fired and heard)
    assert heard == [("overlay_shown", SHOWN)]
    assert fired == [{"bridge_id": "test-device", "type": "overlay_shown", "at": 1796000000.5, **SHOWN}]


async def test_a_malformed_event_is_ignored_and_the_connection_stays(coordinator, bridge):
    b, _ = bridge
    fired, heard = capture(coordinator)
    await b.broadcast(event(7, {}))
    await b.broadcast(event("overlay_dismissed", ["ov-1"]))
    await b.broadcast(event("glance_request", {"request_id": "r"}))  # answered, never fired
    await b.broadcast(event("ambient_stopped", {}))
    await until(lambda: heard)
    assert heard == [("ambient_stopped", {})]
    assert [row["type"] for row in fired] == ["ambient_stopped"]
    assert not coordinator.client.ws.closed


async def test_a_listener_that_raises_does_not_drop_the_connection(coordinator, bridge, caplog):
    b, _ = bridge

    def broken(name, data):
        raise RuntimeError("private detail")

    remove = coordinator.async_add_event_listener(broken)
    fired, heard = capture(coordinator)
    with caplog.at_level(logging.WARNING):
        await b.broadcast(event("assist_activated", {}))
        await until(lambda: heard)
    assert "Event listener failed: RuntimeError" in caplog.text and "private detail" not in caplog.text
    assert not coordinator.client.ws.closed
    remove()
    remove()  # removing twice is harmless
    assert broken not in coordinator.event_listeners
    assert await coordinator.client.command("get_state")


async def test_unknown_frame_types_are_still_ignored(coordinator, bridge):
    b, _ = bridge
    fired, heard = capture(coordinator)
    await b.broadcast({"type": "progress", "value": 3})
    await b.broadcast(event("ambient_started", {"source": "scenic", "collection": "earth"}))
    await until(lambda: heard)
    assert heard == [("ambient_started", {"source": "scenic", "collection": "earth"})]
    assert not coordinator.client.ws.closed


async def test_an_old_client_without_a_handler_ignores_events(coordinator, bridge):
    b, _ = bridge
    coordinator.client.on_event = None
    await b.broadcast(event("assist_activated", {}))
    await asyncio.sleep(0.05)
    assert await coordinator.client.command("get_state")
