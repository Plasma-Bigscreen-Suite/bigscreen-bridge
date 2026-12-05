"""Glance, Ambient and Assist on a private session bus: what the bridge reports and forwards."""

import copy
from unittest.mock import Mock

import pytest
from bigscreen_bridge.components import NAMES, STATE_LIMIT, Components
from bigscreen_bridge.server import significant
from component_peers import state_of, until

FEATURES = ["components", "events", "interruptions"]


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
