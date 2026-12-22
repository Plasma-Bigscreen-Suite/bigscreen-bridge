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
# An integration with the entities for Ambient 0.5 and Assist 0.5 (an older checkout has none).
NEWER = hasattr(components, "AMBIENT_SELECTS")
# An integration with the overlay on screen and the camera buttons (an older checkout has none).
try:
    from custom_components.bigscreen_bridge import overlay
except ImportError:
    overlay = None
OVERLAY_KEYS = {"glance_overlay", "glance_dismiss_camera", "glance_expand_camera"} if overlay else set()
CAMERA_BUTTONS = {"glance_dismiss_camera", "glance_expand_camera"} & OVERLAY_KEYS  # only with a camera
# An integration with Ambient's scenery select and footage sensor (the Ambient release after 0.5.0).
SCENERY = "scenery" in getattr(components, "AMBIENT_SELECTS", {})
# An integration with the Couchloom Cast entities (an older checkout has none).
CAST = "cast" in components.NAMES
PLATFORMS = (
    "switch",
    "select",
    "button",
    "binary_sensor",
    "sensor",
    "event",
    *(("number",) if NEWER else ()),
)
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
        # Ambient 0.5
        "min_resolution": "hd",
        "picture_shape": "any",  # with the Ambient release after 0.5.0, as is the style "panorama"
        "burn_in_protection": "standard",
        "clock_position": "moving",
        "text_color": "shifting",
        "relocate_minutes": 5,
        "scenery": "photos",
        "footage": {"available": True, "scene": None, "offline": []},
        "pictures": {
            "total": 120,
            "eligible": 96,
            "too_small": 20,
            "unknown_size": 4,
            "not_panorama": 0,
            "showing_all": False,
        },
    },
    "assist": {
        "component": "assist",
        "state": "listening",
        "capabilities": ["activate", "prepare", "toggle", "cancel", "finish", "get_state"],
        "wake_word": {"enabled": True, "mode": "local", "phrases": ["hey tv"]},
        "mode": "hold",  # Assist 0.5
    },
}
NEWER_KEYS = {
    "ambient": {
        "ambient_min_resolution",
        "ambient_picture_shape",
        "ambient_burn_in_protection",
        "ambient_clock_position",
        "ambient_text_color",
        "ambient_relocate_minutes",
        "ambient_pictures",
    },
    "assist": {"assist_cancel", "assist_toggle"},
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
if SCENERY:
    NEWER_KEYS["ambient"] |= {"ambient_scenery", "ambient_footage"}
if NEWER:
    for _name, _keys in NEWER_KEYS.items():
        KEYS[_name] |= _keys
KEYS["glance"] |= OVERLAY_KEYS
# Couchloom Cast's view for Home Assistant (contracts.md section 14), shared, with stopping allowed.
STATES["cast"] = {
    "component": "cast",
    "state": "playing",
    "capabilities": ["get_state", "send", "enqueue", "stop"],
    "enabled": True,
    "now_playing": {"private": False, "status": "playing", "media_type": "video", "player": "vacuumtube"},
    "queue_length": 2,
    "controls": ["stop"],
    "cec": {"connected": True, "tv_power": "on", "active_source": "self"},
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
    assert len(added) == 6 + len(CAMERA_BUTTONS)
    for remove in [c.args[0] for c in entry.async_on_unload.call_args_list]:
        remove()  # unloading stops the listeners
    with_components(coordinator, "ambient", "glance", "assist")
    assert len(added) == 6 + len(CAMERA_BUTTONS)


async def test_entities_are_unavailable_while_their_component_is_away(coordinator):
    with_components(coordinator, "glance", "ambient", "assist")
    found, _ = await set_up(coordinator)
    # The camera buttons are there only while Glance shows a camera, which it does not here.
    assert {key for key, e in found.items() if not e.available} == CAMERA_BUTTONS
    with_components(coordinator, "glance")
    away = {key for key, e in found.items() if not e.available}
    assert away == (KEYS["ambient"] | KEYS["assist"] | CAMERA_BUTTONS) - {"ambient_events", "assist_events"}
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
if NEWER:
    CONTROLS += [
        *(
            (
                f"ambient_{field}",
                "async_select_option",
                (value,),
                {"command": "ambient_configure", field: value},
            )
            for field, value in (
                ("min_resolution", "4k"),
                ("picture_shape", "panorama"),
                ("style", "panorama"),
                ("burn_in_protection", "strong"),
                ("clock_position", "bottom_left"),
                ("text_color", "dim"),
                *((("scenery", "motion"),) if SCENERY else ()),
            )
        ),
        (
            "ambient_relocate_minutes",
            "async_set_native_value",
            (12.0,),
            {"command": "ambient_configure", "relocate_minutes": 12},
        ),
        ("assist_cancel", "async_press", (), {"command": "assist_cancel"}),
        ("assist_toggle", "async_press", (), {"command": "assist_toggle", "source": "home_assistant"}),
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
    reads_only = {"glance_active", "ambient_active", "glance_experience", "assist_state", "ambient_pictures"}
    reads_only.add("glance_overlay")
    reads_only |= {"ambient_footage"}
    events = {"glance_events", "ambient_events", "assist_events"}
    # The camera buttons act only while a camera is shown: test_the_camera_buttons below.
    assert controls == set().union(*KEYS.values()) - reads_only - events - CAMERA_BUTTONS


@pytest.mark.skipif(overlay is None, reason="an integration without the camera buttons")
async def test_the_camera_buttons_act_on_the_camera_on_screen(coordinator, bridge):
    b, _ = bridge
    with_components(coordinator, "glance")
    data = copy.deepcopy(coordinator.data)
    camera = {"overlay_id": "t-1", "key": "doorbell", "content_type": "camera", "presentation": "passive"}
    data["components"]["glance"].update(active={**camera, "expandable": True, "camera": "camera.door"})
    coordinator.async_set_updated_data(data)
    found, _ = await set_up(coordinator)
    assert found["glance_overlay"].native_value == "passive"
    assert found["glance_overlay"].extra_state_attributes["camera"] == "camera.door"
    sent = recorder(b)
    await found["glance_expand_camera"].async_press()
    await found["glance_dismiss_camera"].async_press()
    assert sent == [
        {"command": "glance_expand", "overlay_id": "t-1"},
        {"command": "glance_dismiss", "overlay_id": "t-1"},
    ]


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
    styles = ["kenburns", "pan", "crossfade", "still", *(["panorama"] if NEWER else [])]
    assert found["ambient_style"].options == styles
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
    with_components(coordinator, "glance", "ambient", "assist", *(("cast",) if CAST else ()))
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
        getattr(components, "ComponentNumber", None): "number",
        getattr(overlay, "CameraButton", None): "button",
        getattr(overlay, "OverlaySensor", None): "sensor",
    }
    for key, entity in found.items():
        platform = platform_of[type(entity)]
        assert entity.translation_key == key
        assert text[platform][key]["name"], key
        assert entity.has_entity_name
        if platform == "event":
            states = text[platform][key]["state_attributes"]["event_type"]["state"]
            assert set(states) == set(entity.event_types), key
        elif key in (
            "assist_state",
            "ambient_source",
            "ambient_style",
            "assist_wake_word_mode",
            "glance_overlay",
            "cast_state",
        ) or (
            platform == "select"
            and key.removeprefix("ambient_") in getattr(components, "AMBIENT_SELECTS", ())
        ):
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


newer_only = pytest.mark.skipif(not NEWER, reason="the integration predates Ambient 0.5 and Assist 0.5")


@newer_only
async def test_the_newer_settings_follow_the_snapshot(coordinator):
    with_components(coordinator, "ambient", "assist")
    found, _ = await set_up(coordinator)
    assert found["ambient_min_resolution"].current_option == "hd"
    assert found["ambient_min_resolution"].options == ["any", "hd", "4k", "screen"]
    assert found["ambient_burn_in_protection"].options == ["off", "standard", "strong"]
    assert found["ambient_clock_position"].options[:2] == ["moving", "top_left"]
    assert found["ambient_text_color"].current_option == "shifting"
    number = found["ambient_relocate_minutes"]
    assert (number.native_value, number.native_min_value, number.native_max_value) == (5, 1, 60)
    assert number.native_unit_of_measurement == "min" and number.native_step == 1
    pictures = found["ambient_pictures"]
    assert pictures.native_value == 96
    assert pictures.extra_state_attributes == {
        "total": 120,
        "too_small": 20,
        "unknown_size": 4,
        "not_panorama": 0,
        "showing_all": False,
    }
    assert found["ambient_picture_shape"].options == ["any", "panorama"]
    assert found["assist_state"].extra_state_attributes == {"mode": "hold"}
    data = copy.deepcopy(coordinator.data)
    data["components"]["ambient"].update(relocate_minutes="5", burn_in_protection="strong")
    coordinator.async_set_updated_data(data)
    assert number.native_value is None  # not a number: unknown, not an error
    assert found["ambient_burn_in_protection"].current_option == "strong"


@newer_only
async def test_an_older_ambient_and_assist_leave_the_newer_entities_unavailable(coordinator, caplog):
    """Ambient before 0.5 reports none of its newer settings; Assist before 0.5 lists no `finish`."""
    with_components(coordinator, "ambient", "assist")
    data = copy.deepcopy(coordinator.data)
    for key in (
        "min_resolution",
        "picture_shape",
        "burn_in_protection",
        "clock_position",
        "text_color",
        "relocate_minutes",
        "pictures",
        "scenery",
        "footage",
    ):
        data["components"]["ambient"].pop(key, None)
    data["components"]["assist"]["capabilities"] = [
        "activate",
        "cancel",
        "set_wake_word",
        "set_muted",
        "get_state",
    ]
    del data["components"]["assist"]["mode"]
    coordinator.async_set_updated_data(data)
    found, _ = await set_up(coordinator)
    unavailable = {key for key, entity in found.items() if not entity.available}
    assert unavailable == NEWER_KEYS["ambient"] | {"assist_toggle"}
    # What they would show is unknown rather than an error.
    assert found["ambient_burn_in_protection"].current_option is None
    assert found["ambient_relocate_minutes"].native_value is None
    assert found["ambient_pictures"].native_value is None
    assert found["ambient_pictures"].extra_state_attributes == dict.fromkeys(
        ("total", "too_small", "unknown_size", "not_panorama", "showing_all")
    )
    # An Ambient without picture_shape does not have the style "panorama" either: it is not offered.
    assert found["ambient_style"].options == ["kenburns", "pan", "crossfade", "still"]
    assert found["assist_state"].extra_state_attributes == {"mode": None}
    assert found["assist_cancel"].available  # every Assist can cancel
    data["components"]["assist"]["capabilities"] = "broken"
    coordinator.async_set_updated_data(data)
    assert not found["assist_toggle"].available
    assert "Traceback" not in caplog.text


@newer_only
async def test_the_fine_tuning_and_counts_are_hidden_by_default(coordinator):
    from homeassistant.const import EntityCategory

    with_components(coordinator, "ambient", "assist")
    found, _ = await set_up(coordinator)
    hidden = {key for key, entity in found.items() if not entity.entity_registry_enabled_default}
    assert hidden == {
        "ambient_clock_position",
        "ambient_text_color",
        "ambient_relocate_minutes",
        "ambient_pictures",
        "assist_toggle",
    } | ({"ambient_footage"} if SCENERY else set())
    category = {key: entity.entity_category for key, entity in found.items() if entity.entity_category}
    assert category == {
        "ambient_min_resolution": EntityCategory.CONFIG,
        "ambient_picture_shape": EntityCategory.CONFIG,
        "ambient_burn_in_protection": EntityCategory.CONFIG,
        "ambient_clock_position": EntityCategory.CONFIG,
        "ambient_text_color": EntityCategory.CONFIG,
        "ambient_relocate_minutes": EntityCategory.CONFIG,
        "ambient_pictures": EntityCategory.DIAGNOSTIC,
    } | (
        {"ambient_scenery": EntityCategory.CONFIG, "ambient_footage": EntityCategory.DIAGNOSTIC}
        if SCENERY
        else {}
    )


@newer_only
async def test_the_newer_controls_reach_the_real_bridge_and_a_refusal_is_translated(coordinator, bridge):
    """Through the real bridge's checks: a value Ambient does not have never leaves Home Assistant's side."""
    b, _ = bridge
    with_components(coordinator, "ambient")
    found, _ = await set_up(coordinator)

    async def refuse(request):
        raise BridgeError("invalid_request", "Unknown option")

    b.execute = refuse
    with pytest.raises(HomeAssistantError) as caught:
        await found["ambient_text_color"].async_select_option("dim")
    assert caught.value.translation_key


@pytest.mark.skipif(not CAST, reason="an integration without the Couchloom Cast entities")
async def test_couchloom_cast_entities_read_its_view_and_stop_through_the_real_bridge(coordinator, bridge):
    b, _ = bridge
    with_components(coordinator, "cast")
    found, _ = await set_up(coordinator)
    assert set(found) == {"cast_state", "cast_queue", "cast_active", "cast_stop", "cast_events"}
    assert found["cast_state"].native_value == "playing" and found["cast_queue"].native_value == 2
    assert found["cast_state"].extra_state_attributes["player"] == "vacuumtube"
    sent = recorder(b)
    await found["cast_stop"].async_press()
    assert sent == [{"command": "cast_stop"}]
    data = copy.deepcopy(coordinator.data)
    data["components"]["cast"].update(
        now_playing={"private": True, "status": "playing", "title": "leaked"}, controls=[]
    )
    coordinator.async_set_updated_data(data)
    attributes = found["cast_state"].extra_state_attributes
    assert attributes["private"] is True and attributes["title"] is None and attributes["player"] is None
    assert not found["cast_stop"].available
