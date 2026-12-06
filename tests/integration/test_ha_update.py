"""The integration's update entity against the real bridge: the bridge's `update` state and its
`update_check` and `update_install` commands, with GitHub on loopback and systemd a stand-in."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bigscreen_bridge.adapters import APPS
from bigscreen_bridge.update_control import Updates
from homeassistant.exceptions import HomeAssistantError

# An integration checkout from before the update entity (its main, while this branch is new).
ha_update = pytest.importorskip("custom_components.bigscreen_bridge.update")

from update_fakes import Server, Systemd  # noqa: E402


@pytest.fixture
def github(monkeypatch):
    server = Server(monkeypatch, "0.4.1", "0.5.0")
    yield server
    server.close()


@pytest.fixture
def updates(coordinator, bridge, tmp_path):
    b, _ = bridge
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"update": {"channel": "stable"}}))
    systemd = Systemd()
    b.updates = Updates(config, root=tmp_path / "share", installed="0.4.1", run=systemd)
    return SimpleNamespace(bridge=b, systemd=systemd)


async def entities(coordinator):
    added = []
    entry = SimpleNamespace(runtime_data=coordinator, async_on_unload=Mock())
    await ha_update.async_setup_entry(coordinator.hass, entry, added.extend)
    return added, entry


async def test_an_older_bridge_gets_no_entity_and_no_command(coordinator, bridge, tmp_path):
    b, _ = bridge
    sent = []
    real = b.execute

    async def execute(request):
        sent.append(request["command"])
        return await real(request)

    b.execute = execute
    await coordinator.async_refresh()
    assert "update" not in coordinator.data
    added, _ = await entities(coordinator)
    assert added == [] and not [c for c in sent if c.startswith("update_")]
    # The bridge is updated to a version that reports updates: the entity appears, once.
    b.updates = Updates(tmp_path / "config.json", root=tmp_path / "share", installed="0.5.0", run=Systemd())
    await coordinator.async_refresh()
    await coordinator.async_refresh()
    assert len(added) == 1 and added[0].installed_version == "0.5.0"
    assert not [c for c in sent if c.startswith("update_")]


async def test_check_and_install_through_the_real_bridge(coordinator, updates, github):
    await coordinator.async_refresh()
    added, _ = await entities(coordinator)
    (entity,) = added
    assert entity.available and entity.installed_version == "0.4.1"
    assert entity.latest_version is None, "not checked yet"

    await entity.async_update()
    await coordinator.async_refresh()
    assert entity.latest_version == "0.5.0" and github.asked == 1
    assert entity.release_url == (
        "https://github.com/Plasma-Bigscreen-Suite/bigscreen-bridge/releases/tag/v0.5.0"
    )

    # Something plays: Install is the confirmation, so the bridge goes ahead.
    b = updates.bridge
    b.stremio = SimpleNamespace(
        enabled=True,
        content_types=["movie"],
        state={"ready": True, "capabilities": [], "media": {"state": "playing"}},
    )
    b.wm.windows = [{"id": "s", "desktop": APPS[1].flatpak, "active": True}]
    await entity.async_install(None, False)
    assert updates.systemd.calls[-1] == ("start", "--no-block", "bigscreen-bridge-update.service")
    await coordinator.async_refresh()
    assert entity.in_progress is True

    # The unit runs; asking again is refused with the bridge's reason.
    updates.systemd.active = True
    with pytest.raises(HomeAssistantError) as caught:
        await entity.async_install(None, False)
    assert caught.value.translation_placeholders == {
        "code": "busy",
        "message": "An update is already running",
    }


async def test_up_to_date_is_refused_in_words(coordinator, updates, monkeypatch):
    server = Server(monkeypatch, "0.4.1")
    try:
        await coordinator.async_refresh()
        (entity,), _ = await entities(coordinator)
        with pytest.raises(HomeAssistantError) as caught:
            await entity.async_install(None, False)
    finally:
        server.close()
    assert caught.value.translation_placeholders["code"] == "up_to_date"
    assert updates.systemd.calls == []


def test_the_entity_has_a_translated_name():
    import importlib

    integration = importlib.import_module("custom_components.bigscreen_bridge")
    from pathlib import Path

    from homeassistant.const import Platform

    folder = Path(integration.__file__).parent
    strings = json.loads((folder / "strings.json").read_text())
    assert strings == json.loads((folder / "translations/en.json").read_text())
    assert strings["entity"]["update"]["bridge_update"]["name"] == "Bridge"
    assert Platform.UPDATE in integration.PLATFORMS
    assert set(strings["exceptions"]["update_refused"]["message"].split("{")[1:]) == {"code}): ", "message}"}
