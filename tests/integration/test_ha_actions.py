"""The integration's actions against the real bridge: schemas, targets, commands and errors."""

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import voluptuous as vol
import yaml
from bigscreen_bridge.adapters import BridgeError
from custom_components.bigscreen_bridge import async_setup, services
from custom_components.bigscreen_bridge.const import DOMAIN
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

INTEGRATION = Path(services.__file__).parent
# An integration with the actions for Assist 0.5 and Ambient 0.5's settings (an older one has none).
NEWER = "toggle_assistant" in services.ACTIONS
# An integration with the Couchloom Cast actions (an older checkout has none).
CAST = "cast_send" in services.ACTIONS
# The assistant's actions, which answer (an older integration has none).
ANSWERS = getattr(services, "ANSWERS", {})


def recorder(b, error=None):
    """Replace the bridge's command execution with a recording one."""
    sent = []

    async def execute(request):
        sent.append({k: v for k, v in request.items() if k != "id"})
        if error:
            raise BridgeError(error, "refused")
        return {}

    b.execute = execute
    return sent


def install(coordinator, *others):
    """Set the coordinator (and stand-in televisions) up as loaded entries, with the actions."""
    coordinator.entry.runtime_data = coordinator
    coordinator.entry.title = "TV"
    entries = [coordinator.entry, *(SimpleNamespace(runtime_data=other) for other in others)]
    entries.append(SimpleNamespace(runtime_data=None))  # an entry that failed to set up
    coordinator.hass.config_entries = SimpleNamespace(async_entries=lambda domain=None: entries)
    services.async_register(coordinator.hass)
    return coordinator.hass


def television(device_id):
    return SimpleNamespace(
        data={"device_id": device_id},
        entry=SimpleNamespace(entry_id=f"entry-{device_id}", options={}, title=device_id),
        client=SimpleNamespace(command=AsyncMock(return_value={})),
        sent_cameras=set(),
    )


async def call(hass, action, data=None):
    await hass.services.async_call(DOMAIN, action, data or {}, blocking=True)


async def test_actions_are_registered_once(coordinator):
    hass = coordinator.hass
    assert await async_setup(hass, {})
    assert await async_setup(hass, {})  # a second call changes nothing
    assert set(hass.services.async_services_for_domain(DOMAIN)) == {*services.ACTIONS, *ANSWERS}
    assert len(services.ACTIONS) == (13 if NEWER else 10) + (4 if CAST else 0)


ACTIONS = [
    (
        "show_overlay",
        {"notification": {"title": "Washer", "message": "Done"}, "duration": 10, "priority": 70.0},
        {
            "command": "glance_show",
            "content": {"type": "notification", "title": "Washer", "message": "Done"},
            "duration": 10,
            "priority": 70,
        },
    ),
    (
        "show_overlay",
        {"image_url": "https://images.example/a.jpg", "title": "A", "position": "center", "width": 0.5},
        {
            "command": "glance_show",
            "content": {"type": "image", "url": "https://images.example/a.jpg", "title": "A"},
            "position": "center",
            "width": 0.5,
        },
    ),
    (
        "show_overlay",
        {"video_url": "http://media.example:8080/clip.mp4", "muted": False},
        {
            "command": "glance_show",
            "content": {"type": "video", "url": "http://media.example:8080/clip.mp4"},
            "muted": False,
        },
    ),
    (
        "show_overlay",
        {"title": "Climate", "sensor_items": [{"label": "Inside", "value": 21.5, "unit": "°C"}]},
        {
            "command": "glance_show",
            "content": {
                "type": "sensor",
                "title": "Climate",
                "items": [{"label": "Inside", "value": 21.5, "unit": "°C"}],
            },
        },
    ),
    (
        "open_experience",
        {"experience": "tv-controls", "presentation": "interactive"},
        {"command": "glance_open", "experience": "tv-controls", "presentation": "interactive"},
    ),
    (
        "open_experience",
        {"experience": "dashboard", "url": "http://ha.example:8123/lovelace/0", "pause_media": True},
        {
            "command": "glance_open",
            "experience": "dashboard",
            "params": {"url": "http://ha.example:8123/lovelace/0"},
            "pause_media": True,
        },
    ),
    ("expand_overlay", {"overlay_id": "ov-1"}, {"command": "glance_expand", "overlay_id": "ov-1"}),
    ("minimize_overlay", {}, {"command": "glance_minimize"}),
    ("dismiss_overlay", {"all": True}, {"command": "glance_dismiss", "all": True}),
    ("start_ambient", {"reason": "evening"}, {"command": "ambient_start", "reason": "evening"}),
    ("stop_ambient", {}, {"command": "ambient_stop"}),
    (
        "configure_ambient",
        {"style": "pan", "interval": 60, "taken_after": "2020-01-31", "albums": ["a1", "a2"]},
        {
            "command": "ambient_configure",
            "style": "pan",
            "interval": 60,
            "taken_after": "2020-01-31",
            "albums": ["a1", "a2"],
        },
    ),
    ("activate_assistant", {}, {"command": "assist_activate", "source": "home_assistant"}),
    ("launch_application", {"application": "stremio"}, {"command": "focus", "app": "stremio"}),
]
if NEWER:
    ACTIONS += [
        (
            "configure_ambient",
            {
                "burn_in_protection": "strong",
                "clock_position": "top_right",
                "text_color": "white",
                "relocate_minutes": 10,
                "min_resolution": "screen",
                "overscan": 3,
                "taken_after": None,
            },
            {
                "command": "ambient_configure",
                "burn_in_protection": "strong",
                "clock_position": "top_right",
                "text_color": "white",
                "relocate_minutes": 10,
                "min_resolution": "screen",
                "overscan": 3,
                "taken_after": None,
            },
        ),
        (
            "activate_assistant",
            {"mode": "hold"},
            {"command": "assist_activate", "source": "home_assistant", "mode": "hold"},
        ),
        ("toggle_assistant", {}, {"command": "assist_toggle", "source": "home_assistant"}),
        ("finish_assistant", {}, {"command": "assist_finish"}),
        ("cancel_assistant", {}, {"command": "assist_cancel"}),
    ]
if CAST:
    ACTIONS += [
        ("cast_send", {"url": "https://a.example/v"}, {"command": "cast_send", "url": "https://a.example/v"}),
        (
            "cast_send",
            {"url": "https://a.example/v", "action": "play_now", "start_time": 734},
            {"command": "cast_send", "url": "https://a.example/v", "action": "play_now", "start_time": 734},
        ),
        (
            "cast_enqueue",
            {"url": "https://a.example/v"},
            {"command": "cast_enqueue", "url": "https://a.example/v"},
        ),
        ("cast_stop", {}, {"command": "cast_stop"}),
        ("cast_control", {"action": "pause"}, {"command": "cast_control", "action": "pause"}),
    ]


@pytest.mark.parametrize("action,data,expected", ACTIONS)
async def test_each_action_sends_its_command(coordinator, bridge, action, data, expected):
    b, _ = bridge
    sent = recorder(b)
    hass = install(coordinator)
    await call(hass, action, data)
    assert sent == [expected]


async def test_show_overlay_with_a_camera_sends_signed_sources(cameras, bridge):
    coordinator, _ = cameras
    b, _ = bridge
    sent = recorder(b)
    hass = install(coordinator)
    door = {"camera_entity": "camera.front_door", "title": "Door", "snapshot_interval": 2}
    await call(hass, "show_overlay", door)
    content = sent[0]["content"]
    assert content["entity"] == "camera.front_door" and content["snapshot_interval"] == 2
    assert [source["kind"] for source in content["sources"]] == ["hls", "mjpeg", "snapshot"]
    assert coordinator.sent_cameras == {"camera.front_door"}
    grid = {"experience": "cameras", "camera_entities": ["camera.front_door", "camera.garage"]}
    await call(hass, "open_experience", grid)
    assert [len(c["sources"]) for c in sent[1]["params"]["cameras"]] == [3, 2]
    await call(hass, "open_experience", {"experience": "camera", "camera_entity": "camera.garage"})
    assert sent[2]["params"]["entity"] == "camera.garage"
    assert coordinator.sent_cameras == {"camera.front_door", "camera.garage"}


async def test_a_request_from_the_television_after_show_overlay_is_answered(cameras, bridge):
    from component_peers import until

    coordinator, _ = cameras
    b, _ = bridge
    sent = recorder(b)
    hass = install(coordinator)
    await call(hass, "show_overlay", {"camera_entity": "camera.front_door", "duration": 0})
    content = {"type": "camera", "entity": "camera.front_door"}
    request = {"request_id": "r", "command": "show", "arguments": {"content": content}}
    await b.broadcast({"type": "event", "event": "glance_request", "at": 1.0, "data": request})
    await until(lambda: len(sent) == 2)
    assert len(sent[1]["content"]["sources"]) == 3


REFUSALS = [
    ("show_overlay", {"image_url": "https://a.example/a.jpg", "video_url": "https://a.example/a.mp4"}),
    ("show_overlay", {}),
    ("show_overlay", {"sensor_items": [{"label": "a", "value": 1}]}),
    ("show_overlay", {"notification": {"title": "x"}, "width": 2}),
    ("show_overlay", {"notification": {"title": "x"}, "duration": -1}),
    ("show_overlay", {"notification": {"title": "x"}, "duration": True}),
    ("show_overlay", {"notification": {"title": "x"}, "priority": 50.5}),
    ("show_overlay", {"notification": {"title": "x", "message": "m" * 501}}),
    ("show_overlay", {"notification": {"title": "line\nbreak"}}),
    ("show_overlay", {"image_url": "ftp://a.example/a.jpg"}),
    ("show_overlay", {"image_url": "http://user:pw@a.example/a.jpg"}),
    ("show_overlay", {"image_url": "http://a.example/" + "a" * 2048}),
    ("show_overlay", {"camera_entity": "light.porch"}),
    ("launch_application", {"application": "kodi"}),
    ("open_experience", {"experience": "cameras", "camera_entities": ["camera.a"]}),
    ("open_experience", {"experience": "bad id"}),
    ("configure_ambient", {}),
    ("configure_ambient", {"interval": 4}),
    ("start_ambient", {"reason": "Evening"}),
    ("dismiss_overlay", {"floor_id": "ground"}),
]
if NEWER:
    REFUSALS += [
        ("configure_ambient", {"burn_in_protection": "max"}),
        ("configure_ambient", {"clock_position": "center"}),
        ("configure_ambient", {"text_color": "black"}),
        ("configure_ambient", {"min_resolution": "8k"}),
        ("configure_ambient", {"relocate_minutes": 0}),
        ("configure_ambient", {"relocate_minutes": 61}),
        ("configure_ambient", {"relocate_minutes": 2.5}),
        ("configure_ambient", {"overscan": 2.5}),
        ("activate_assistant", {"mode": "press"}),
        ("finish_assistant", {"source": "remote"}),
    ]
if CAST:
    REFUSALS += [
        ("cast_send", {}),
        ("cast_send", {"url": "ftp://media.example/v"}),
        ("cast_send", {"url": "https://a.example/v", "action": "later"}),
        ("cast_send", {"url": "https://a.example/v", "start_time": -1}),
        ("cast_enqueue", {"url": "http://user:pw@media.example/v"}),
        ("cast_control", {"action": "seek"}),
    ]


@pytest.mark.parametrize("action,data", REFUSALS)
async def test_schema_refusals(coordinator, bridge, action, data):
    b, _ = bridge
    sent = recorder(b)
    hass = install(coordinator)
    with pytest.raises((vol.Invalid, ServiceValidationError)):
        await call(hass, action, data)
    assert sent == []


def registries(monkeypatch, devices, entities, areas):
    """Stand-ins for the device and entity registries, as the existing tests stand in for others."""
    device_registry = SimpleNamespace(async_get=devices.get)
    entity_registry = SimpleNamespace(async_get=entities.get)
    monkeypatch.setattr(
        services,
        "dr",
        SimpleNamespace(
            async_get=lambda hass: device_registry,
            async_entries_for_area=lambda registry, area: [d for d in devices.values() if d.area == area],
        ),
    )
    monkeypatch.setattr(
        services,
        "er",
        SimpleNamespace(
            async_get=lambda hass: entity_registry,
            async_entries_for_area=lambda registry, area: areas.get(area, []),
        ),
    )


def device(device_id, identifier, domain=DOMAIN, area=None):
    return SimpleNamespace(id=device_id, identifiers={(domain, identifier)}, area=area)


async def test_targets(coordinator, bridge, monkeypatch):
    b, _ = bridge
    sent = recorder(b)
    second = television("tv-2")
    hass = install(coordinator, second)
    devices = {
        "dev-1": device("dev-1", "test-device", area="living_room"),
        "dev-2": device("dev-2", "tv-2"),
        "dev-other": device("dev-other", "abc", domain="hue", area="kitchen"),
    }
    entities = {
        "media_player.tv": SimpleNamespace(device_id="dev-1"),
        "sensor.loose": SimpleNamespace(device_id=None),
    }
    areas = {"bedroom": [SimpleNamespace(device_id="dev-2"), SimpleNamespace(device_id=None)]}
    registries(monkeypatch, devices, entities, areas)

    await call(hass, "stop_ambient", {"device_id": "dev-1"})
    assert len(sent) == 1 and not second.client.command.called
    await call(hass, "stop_ambient", {"entity_id": "media_player.tv"})
    assert len(sent) == 2
    await call(hass, "stop_ambient", {"area_id": "bedroom"})
    assert len(sent) == 2 and second.client.command.await_count == 1
    await call(hass, "stop_ambient", {"area_id": "living_room"})
    assert len(sent) == 3
    await call(hass, "stop_ambient", {"device_id": ["dev-1", "dev-2"]})
    assert len(sent) == 4 and second.client.command.await_count == 2
    for target in (
        {},
        {"device_id": "dev-other"},
        {"area_id": "kitchen"},
        {"device_id": "dev-missing"},
        {"entity_id": "sensor.loose"},
        {"entity_id": "sensor.unknown"},
    ):
        with pytest.raises(ServiceValidationError) as caught:
            await call(hass, "stop_ambient", target)
        assert caught.value.translation_key == "no_target", target
    assert len(sent) == 4


async def test_no_target_with_one_television_uses_it(coordinator, bridge):
    b, _ = bridge
    sent = recorder(b)
    hass = install(coordinator)
    await call(hass, "activate_assistant")
    assert sent == [{"command": "assist_activate", "source": "home_assistant"}]


async def test_a_bridge_error_is_a_translated_error(coordinator, bridge):
    b, _ = bridge
    hass = install(coordinator)
    recorder(b, "unsupported")
    with pytest.raises(HomeAssistantError) as caught:
        await call(hass, "stop_ambient")
    assert caught.value.translation_key == "component_unavailable"
    recorder(b, "busy")
    with pytest.raises(HomeAssistantError) as caught:
        await call(hass, "stop_ambient")
    assert caught.value.translation_key == "command_failed"
    assert caught.value.translation_placeholders == {"code": "busy"}
    await coordinator.client.close()
    with pytest.raises(HomeAssistantError) as caught:
        await call(hass, "stop_ambient")
    assert caught.value.translation_placeholders == {"code": "unavailable"}


async def test_an_old_bridge_refuses_with_a_translated_error(coordinator):
    hass = install(coordinator)  # the real bridge, with no component on the bus
    with pytest.raises(HomeAssistantError) as caught:
        await call(hass, "show_overlay", {"notification": {"title": "x"}})
    assert caught.value.translation_key == "component_unavailable"


def strings():
    return json.loads((INTEGRATION / "strings.json").read_text())


def test_every_action_has_strings_icons_and_a_description():
    described = yaml.safe_load((INTEGRATION / "services.yaml").read_text())
    icons = json.loads((INTEGRATION / "icons.json").read_text())
    text = strings()
    actions = {*services.ACTIONS, *ANSWERS}
    assert set(described) == set(text["services"]) == set(icons["services"]) == actions
    assert text == json.loads((INTEGRATION / "translations" / "en.json").read_text())
    for action, body in described.items():
        assert body["target"] == {"entity": {"integration": DOMAIN}}
        assert set(body.get("fields", {})) == set(text["services"][action].get("fields", {})), action
        for field in text["services"][action].get("fields", {}).values():
            assert field["name"] and field["description"]
    raised = set()
    for source in INTEGRATION.glob("*.py"):
        raised |= set(re.findall(r'translation_key="([a-z_]+)"', source.read_text()))
    assert raised and raised <= set(text["exceptions"])


def example_actions(node):
    """Every `bigscreen_bridge.*` action step in a loaded YAML document."""
    if isinstance(node, dict):
        if str(node.get("action", "")).startswith(f"{DOMAIN}."):
            yield node
        for value in node.values():
            yield from example_actions(value)
    elif isinstance(node, list):
        for value in node:
            yield from example_actions(value)


def test_examples_validate():
    root = INTEGRATION.parent.parent
    documents = [yaml.safe_load((root / "examples" / "automations.yaml").read_text())]
    readme = (root / "README.md").read_text()
    documents += [yaml.safe_load(block) for block in re.findall(r"```yaml\n(.*?)```", readme, re.S)]
    steps = [step for document in documents for step in example_actions(document)]
    assert len(steps) >= 10
    used = set()
    for step in steps:
        action = step["action"].split(".", 1)[1]
        used.add(action)
        _, schema, build = services.ACTIONS[action]
        build(schema({**step.get("data", {}), **step.get("target", {})}))
    assert {"show_overlay", "open_experience", "configure_ambient", "start_ambient"} <= used


@pytest.mark.skipif(not NEWER, reason="the integration predates Ambient 0.5 and Assist 0.5")
async def test_a_value_an_older_ambient_does_not_have_is_a_normal_error(coordinator, bridge, caplog):
    """`configure_ambient` cannot know Ambient's version: an older one refuses, as the bridge reports."""
    b, _ = bridge

    async def refuse(request):
        raise BridgeError("invalid_request", "style must be one of: kenburns, pan, crossfade, still")

    b.execute = refuse
    hass = install(coordinator)
    with pytest.raises(HomeAssistantError) as caught:
        await call(hass, "configure_ambient", {"style": "panorama", "picture_shape": "panorama"})
    assert caught.value.translation_key
    assert "Traceback" not in caplog.text
