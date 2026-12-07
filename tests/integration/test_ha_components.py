"""Entities for Glance, Ambient and Assist, against the real bridge, added only for present components."""

import copy
import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bigscreen_bridge.adapters import BridgeError
from component_peers import until
from custom_components.bigscreen_bridge import binary_sensor, components, sensor, switch
from homeassistant.exceptions import HomeAssistantError

INTEGRATION = Path(components.__file__).parent
PLATFORMS = ("switch", "select", "button", "binary_sensor", "sensor", "event")
STATES = {
    "glance": {"component": "glance", "state": "passive", "experience": None},
    "ambient": {
        "component": "ambient",
        "state": "idle",
        "enabled": True,
        "source": "scenic",
        "collection": "earth",
        "collections": [{"id": "earth", "name": "Earth"}, {"id": "sea", "name": "Sea"}, "broken"],
        "style": "pan",
    },
    "assist": {
        "component": "assist",
        "state": "listening",
        "wake_word": {"enabled": True, "mode": "local", "phrases": ["hey tv"]},
    },
}
KEYS = {
    "glance": {
        "glance_expand",
        "glance_minimize",
        "glance_dismiss",
        "glance_active",
        "glance_experience",
        "glance_events",
    },
    "ambient": {
        "ambient_enabled",
        "ambient_source",
        "ambient_collection",
        "ambient_style",
        "ambient_start",
        "ambient_stop",
        "ambient_next",
        "ambient_active",
        "ambient_events",
    },
    "assist": {
        "assist_wake_word",
        "assist_wake_word_mode",
        "assist_activate",
        "assist_state",
        "assist_events",
    },
}


def recorder(b):
    sent = []

    async def execute(request):
        sent.append({k: v for k, v in request.items() if k != "id"})
        return {}

    b.execute = execute
    return sent


def with_components(coordinator, *names):
    data = copy.deepcopy(coordinator.data)
    data.pop("components", None)
    if names:
        data["components"] = {name: copy.deepcopy(STATES[name]) for name in names}
    coordinator.async_set_updated_data(data)


async def set_up(coordinator):
    """Every platform's setup on one entry; the component entities it added, by key."""
    added = []
    entry = SimpleNamespace(runtime_data=coordinator, async_on_unload=Mock())
    for platform in PLATFORMS:
        module = importlib.import_module(f"custom_components.bigscreen_bridge.{platform}")
        await module.async_setup_entry(coordinator.hass, entry, added.extend)
    found = [e for e in added if isinstance(e, components.ComponentEntity)]
    assert len({e.key for e in found}) == len(found)  # nothing added twice
    return {e.key: e for e in found}, entry


async def test_no_component_no_entities(coordinator):
    with_components(coordinator)
    before = {
        module.__name__: [e.unique_id for e in module.entities(coordinator)]
        for module in (switch, sensor, binary_sensor)
    }
    found, _ = await set_up(coordinator)
    assert found == {}
    assert {
        module.__name__: [e.unique_id for e in module.entities(coordinator)]
        for module in (switch, sensor, binary_sensor)
    } == before


@pytest.mark.parametrize("names", [("glance",), ("ambient",), ("assist",), ("glance", "ambient", "assist")])
async def test_entities_exist_only_for_present_components(coordinator, names):
    with_components(coordinator, *names)
    found, _ = await set_up(coordinator)
    assert set(found) == set().union(*(KEYS[name] for name in names))
    assert all(e.unique_id == f"test-device_{e.key}" for e in found.values())


async def test_a_component_that_appears_later_gets_its_entities_once(coordinator):
    with_components(coordinator)
    added = []
    entry = SimpleNamespace(runtime_data=coordinator, async_on_unload=Mock())
    await importlib.import_module("custom_components.bigscreen_bridge.button").async_setup_entry(
        coordinator.hass, entry, added.extend
    )
    assert added == []
    with_components(coordinator, "ambient")
    assert {e.key for e in added} == {"ambient_start", "ambient_stop", "ambient_next"}
    with_components(coordinator, "ambient")
    with_components(coordinator)
    with_components(coordinator, "ambient", "glance")
    assert len(added) == 6
    remove = entry.async_on_unload.call_args.args[0]
    remove()  # unloading stops the listener
    with_components(coordinator, "ambient", "glance", "assist")
    assert len(added) == 6


async def test_entities_are_unavailable_while_their_component_is_away(coordinator):
    with_components(coordinator, "glance", "ambient", "assist")
    found, _ = await set_up(coordinator)
    assert all(e.available for e in found.values())
    with_components(coordinator, "glance")
    away = {key for key, e in found.items() if not e.available}
    assert away == (KEYS["ambient"] | KEYS["assist"]) - {"ambient_events", "assist_events"}
    coordinator.last_update_success = False
    assert not any(e.available for e in found.values())


CONTROLS = [
    ("ambient_enabled", "async_turn_on", (), {"command": "ambient_configure", "enabled": True}),
    ("ambient_enabled", "async_turn_off", (), {"command": "ambient_configure", "enabled": False}),
    ("assist_wake_word", "async_turn_on", (), {"command": "assist_set_wake_word", "enabled": True}),
    ("assist_wake_word", "async_turn_off", (), {"command": "assist_set_wake_word", "enabled": False}),
    (
        "ambient_source",
        "async_select_option",
        ("immich",),
        {"command": "ambient_configure", "source": "immich"},
    ),
    (
        "ambient_collection",
        "async_select_option",
        ("sea",),
        {"command": "ambient_configure", "collection": "sea"},
    ),
    ("ambient_style", "async_select_option", ("still",), {"command": "ambient_configure", "style": "still"}),
    (
        "assist_wake_word_mode",
        "async_select_option",
        ("home_assistant",),
        {"command": "assist_set_wake_word", "enabled": True, "mode": "home_assistant"},
    ),
    (
        "assist_wake_word_mode",
        "async_select_option",
        ("off",),
        {"command": "assist_set_wake_word", "enabled": False},
    ),
    ("ambient_start", "async_press", (), {"command": "ambient_start"}),
    ("ambient_stop", "async_press", (), {"command": "ambient_stop"}),
    ("ambient_next", "async_press", (), {"command": "ambient_next"}),
    ("glance_expand", "async_press", (), {"command": "glance_expand"}),
    ("glance_minimize", "async_press", (), {"command": "glance_minimize"}),
    ("glance_dismiss", "async_press", (), {"command": "glance_dismiss"}),
    ("assist_activate", "async_press", (), {"command": "assist_activate", "source": "home_assistant"}),
]


@pytest.mark.parametrize("key,method,args,expected", CONTROLS, ids=[f"{c[0]}-{c[1]}{c[2]}" for c in CONTROLS])
async def test_each_control_sends_its_command(coordinator, bridge, key, method, args, expected):
    b, _ = bridge
    with_components(coordinator, "glance", "ambient", "assist")
    found, _ = await set_up(coordinator)
    sent = recorder(b)
    await getattr(found[key], method)(*args)
    assert sent == [expected]


def test_every_control_is_in_the_table():
    controls = {k for k, *_ in CONTROLS}
    reads_only = {"glance_active", "ambient_active", "glance_experience", "assist_state"}
    events = {"glance_events", "ambient_events", "assist_events"}
    assert controls == set().union(*KEYS.values()) - reads_only - events


async def test_a_refused_control_raises_a_translated_error(coordinator, bridge):
    b, _ = bridge
    with_components(coordinator, "ambient")
    found, _ = await set_up(coordinator)

    async def refuse(request):
        raise BridgeError("unsupported", "no")

    b.execute = refuse
    with pytest.raises(HomeAssistantError) as caught:
        await found["ambient_start"].async_press()
    assert caught.value.translation_key == "component_unavailable"


async def test_selects_offer_what_the_component_reports(coordinator):
    with_components(coordinator, "ambient", "assist")
    found, _ = await set_up(coordinator)
    assert found["ambient_source"].options == ["scenic", "immich"]
    assert found["ambient_style"].options == ["kenburns", "pan", "crossfade", "still"]
    assert found["ambient_collection"].options == ["earth", "sea"]
    assert found["ambient_collection"].extra_state_attributes == {"names": {"earth": "Earth", "sea": "Sea"}}
    assert found["ambient_source"].extra_state_attributes is None
    assert found["assist_wake_word_mode"].options == ["local", "home_assistant", "off"]


async def test_values_follow_the_snapshot(coordinator):
    with_components(coordinator, "glance", "ambient", "assist")
    found, _ = await set_up(coordinator)
    values = lambda: {  # noqa: E731
        "glance_active": found["glance_active"].is_on,
        "ambient_active": found["ambient_active"].is_on,
        "ambient_enabled": found["ambient_enabled"].is_on,
        "ambient_source": found["ambient_source"].current_option,
        "ambient_collection": found["ambient_collection"].current_option,
        "ambient_style": found["ambient_style"].current_option,
        "assist_wake_word": found["assist_wake_word"].is_on,
        "assist_wake_word_mode": found["assist_wake_word_mode"].current_option,
        "assist_state": found["assist_state"].native_value,
        "glance_experience": found["glance_experience"].native_value,
    }
    assert values() == {
        "glance_active": True,
        "ambient_active": False,
        "ambient_enabled": True,
        "ambient_source": "scenic",
        "ambient_collection": "earth",
        "ambient_style": "pan",
        "assist_wake_word": True,
        "assist_wake_word_mode": "local",
        "assist_state": "listening",
        "glance_experience": None,
    }
    data = copy.deepcopy(coordinator.data)
    data["components"]["glance"].update(state="fullscreen", experience="camera")
    data["components"]["ambient"].update(state="active", enabled=False, source="immich", style="still")
    data["components"]["assist"].update(state="idle", wake_word={"enabled": False, "mode": "local"})
    coordinator.async_set_updated_data(data)
    assert values() == {
        "glance_active": True,
        "ambient_active": True,
        "ambient_enabled": False,
        "ambient_source": "immich",
        "ambient_collection": "earth",
        "ambient_style": "still",
        "assist_wake_word": False,
        "assist_wake_word_mode": "off",
        "assist_state": "idle",
        "glance_experience": "camera",
    }
    data["components"]["glance"].update(state="idle", experience=None)
    coordinator.async_set_updated_data(data)
    assert found["glance_active"].is_on is False
    assert found["assist_state"].options == components.ASSIST_STATES


def event(name, data):
    return {"type": "event", "event": name, "at": 1796000000.5, "data": data}


async def test_event_entities_receive_only_their_components_events(coordinator, bridge):
    b, _ = bridge
    with_components(coordinator, "glance", "ambient", "assist")
    found, _ = await set_up(coordinator)
    heard = {}
    for name in ("glance", "ambient", "assist"):
        entity = found[f"{name}_events"]
        entity.hass = coordinator.hass
        entity.async_write_ha_state = Mock()
        await entity.async_added_to_hass()
        heard[name] = entity
    assert "component_unavailable" in heard["glance"].event_types
    frames = [
        event("overlay_shown", {"overlay_id": "ov-1"}),
        event("ambient_started", {"reason": "idle"}),
        event("assist_completed", {"outcome": "done"}),
        event("component_unavailable", {"component": "glance"}),
        event("now_playing", {}),  # not a component event
    ]
    for frame in frames:
        await b.broadcast(frame)
    await until(lambda: heard["glance"].async_write_ha_state.call_count == 2)
    await until(lambda: heard["assist"].async_write_ha_state.call_count == 1)
    assert heard["glance"].state_attributes == {"event_type": "component_unavailable", "component": "glance"}
    assert heard["ambient"].state_attributes == {"event_type": "ambient_started", "reason": "idle"}
    assert heard["assist"].state_attributes == {"event_type": "assist_completed", "outcome": "done"}
    assert heard["ambient"].async_write_ha_state.call_count == 1
    with_components(coordinator)
    assert heard["glance"].available  # it still tells that the component left


def strings():
    return json.loads((INTEGRATION / "strings.json").read_text())


# An integration with the Camera on screen select (an older checkout has none).
CAMERA_SELECT = getattr(components, "CameraSelect", None)


async def test_every_entity_has_a_translated_name(coordinator):
    with_components(coordinator, "glance", "ambient", "assist")
    # A Glance that shows cameras, so the camera select is there too.
    data = copy.deepcopy(coordinator.data)
    data["components"]["glance"].update(capabilities=["show"], experiences=[{"id": "camera"}])
    coordinator.async_set_updated_data(data)
    found, _ = await set_up(coordinator)
    assert ("glance_camera" in found) is (CAMERA_SELECT is not None)
    text = strings()["entity"]
    platform_of = {
        CAMERA_SELECT: "select",
        components.ComponentSwitch: "switch",
        components.ComponentSelect: "select",
        components.ComponentButton: "button",
        components.ComponentActive: "binary_sensor",
        components.ComponentSensor: "sensor",
        components.ComponentEvents: "event",
    }
    for key, entity in found.items():
        platform = platform_of[type(entity)]
        assert entity.translation_key == key
        assert text[platform][key]["name"], key
        assert entity.has_entity_name
        if platform == "event":
            states = text[platform][key]["state_attributes"]["event_type"]["state"]
            assert set(states) == set(entity.event_types), key
        elif key in ("assist_state", "ambient_source", "ambient_style", "assist_wake_word_mode"):
            # Ambient's collections are named by the television, so that select has no state strings.
            assert set(text[platform][key]["state"]) == set(entity.options), key
    # The bridge's own update entity is not a component's (test_ha_update.py checks its name).
    assert {k for platform, keys in text.items() if platform != "update" for k in keys} == set(found)


EXISTING = {
    "switch": ["test-device_ledfx_playing", "test-device_music_auto_pause"],
    "sensor": [
        "test-device_version",
        "test-device_started",
        "test-device_clients",
        "test-device_discovery",
        "test-device_mqtt",
        "test-device_volume",
        "test-device_focused_app",
        "test-device_windows",
        "test-device_warnings",
        "test-device_playing_app",
        "test-device_now_playing",
        "test-device_sendspin",
        "test-device_ledfx_devices",
        "test-device_hyperhdr_grabber",
    ],
    "binary_sensor": [
        "test-device_health",
        "test-device_display",
        "test-device_sendspin_connection",
        "test-device_sendspin_stream",
        "test-device_ledfx_service",
        "test-device_hyperhdr_service",
        "test-device_hyperhdr_output",
    ],
}


async def test_existing_unique_ids_are_unchanged(coordinator):
    data = copy.deepcopy(coordinator.data)
    data["sendspin"] = {"auto_pause": True}
    data["lights"] = {"ledfx": {"available": True}, "hyperhdr": {"available": True}}
    data["components"] = copy.deepcopy(STATES)
    coordinator.async_set_updated_data(data)
    for module in (switch, sensor, binary_sensor):
        name = module.__name__.rsplit(".", 1)[1]
        assert [e.unique_id for e in module.entities(coordinator)] == EXISTING[name]
