"""Camera on screen, end to end: the integration's select, the real bridge, and a stand-in Glance
on a private session bus that shows, refuses or reports a camera."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bigscreen_bridge.components import Components
from component_peers import bus, peers, private_bus, until  # noqa: F401  (fixtures)
from custom_components.bigscreen_bridge import components, select
from ha_helpers import TV_URL
from homeassistant.exceptions import HomeAssistantError

pytestmark = pytest.mark.skipif(
    not hasattr(components, "CameraSelect"), reason="this integration checkout has no Camera on screen select"
)


@pytest.fixture
async def glance(cameras, bridge, bus, peers):  # noqa: F811
    """The coordinator, connected to the bridge, which sees a stand-in Glance on the bus."""
    coordinator, _ = cameras
    b, _ = bridge
    b.components = Components(bus)
    for hook in b.components.hooks.values():
        await hook.subscribe()
    peer = await peers("glance")
    hook = b.components.hooks["glance"]
    await until(lambda: hook.owner is not None)
    await hook.refresh()
    await b.notify()
    await until(lambda: "glance" in (coordinator.data.get("components") or {}))
    return coordinator, b, peer


async def camera_select(coordinator):
    added = []
    entry = SimpleNamespace(runtime_data=coordinator, async_on_unload=Mock())
    await select.async_setup_entry(coordinator.hass, entry, added.extend)
    (entity,) = [e for e in added if e.key == "glance_camera"]
    entity.hass = coordinator.hass
    entity.async_write_ha_state = Mock()
    return entity


async def change(coordinator, b, peer, **changes):
    """Glance changes its state and announces it; the bridge reads it and sends it on."""
    hook = b.components.hooks["glance"]
    peer.change(**changes)
    await until(lambda: hook.dirty)
    await hook.refresh()
    await b.notify()
    await until(lambda: all(coordinator.data["components"]["glance"].get(k) == v for k, v in changes.items()))


async def shows(coordinator, b, peer, active):
    await change(coordinator, b, peer, state="passive" if active else "idle", active=active)


async def test_a_chosen_camera_reaches_glance_and_the_option_follows_it(glance):
    coordinator, b, peer = glance
    entity = await camera_select(coordinator)
    assert entity.options == ["none", "front door", "garage"]
    assert entity.current_option == "none"
    peer.replies["show"] = {"overlay_id": "t-1"}
    await entity.async_select_option("front door")
    (request,) = peer.requests
    assert request["command"] == "show" and request["key"] == components.CAMERA_KEY
    assert request["content"]["entity"] == "camera.front_door"
    assert all(source["url"].startswith(TV_URL + "/api/") for source in request["content"]["sources"])
    assert set(request) == {"id", "command", "content", "key"}  # the television's own defaults
    active = {
        "overlay_id": "t-1",
        "key": components.CAMERA_KEY,
        "content_type": "camera",
        "camera": "camera.front_door",
    }
    await shows(coordinator, b, peer, active)
    await until(lambda: entity.current_option == "front door")
    # None closes it; when the overlay times out the option is None again.
    await entity.async_select_option("none")
    assert peer.requests[-1] == {"id": peer.requests[-1]["id"], "command": "dismiss", "overlay_id": "t-1"}
    await shows(coordinator, b, peer, None)
    await until(lambda: entity.current_option == "none")


@pytest.mark.parametrize(
    "error,origin",
    [
        (
            {"code": "untrusted", "message": "not trusted", "origin": "http://ha.example:8123"},
            "http://ha.example:8123",
        ),
        # An older Glance does not name it: the address Home Assistant sent is named instead.
        ({"code": "untrusted", "message": "not trusted"}, "http://ha.example:8123"),
    ],
)
async def test_a_refused_origin_is_named_in_home_assistant(glance, error, origin):
    coordinator, _, peer = glance
    entity = await camera_select(coordinator)
    peer.replies["show"] = {"error": error}
    with pytest.raises(HomeAssistantError) as caught:
        await entity.async_select_option("garage")
    assert caught.value.translation_key == "untrusted_origin"
    assert caught.value.translation_placeholders == {"origin": origin}
    entity.async_write_ha_state.assert_called()
    assert entity.current_option == "none"
    assert coordinator.sent_cameras == set()


async def test_without_the_camera_experience_there_is_no_select(glance):
    coordinator, b, peer = glance
    await change(coordinator, b, peer, experiences=[])
    added = []
    entry = SimpleNamespace(runtime_data=coordinator, async_on_unload=Mock())
    await select.async_setup_entry(coordinator.hass, entry, added.extend)
    assert added == []
