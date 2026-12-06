"""The shared adapter contract: change announcements, polling fallback and uniform routing."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bigscreen_bridge.adapters import APPS
from custom_components.bigscreen_bridge.media_player import BigscreenPlayer
from homeassistant.components.media_player import MediaPlayerEntityFeature, MediaPlayerState
from homeassistant.exceptions import HomeAssistantError


async def test_device_player_owns_system_volume_and_display(bridge):
    b, _ = bridge
    b.wm.windows = [{"id": "youtube", "desktop": APPS[3].flatpak, "active": True}]
    b.vacuumtube = SimpleNamespace(
        enabled=True,
        content_types=["video"],
        refresh=AsyncMock(),
        state={
            "ready": True,
            "capabilities": ["pause", "volume_set"],
            "media": {"state": "playing", "volume": 0.9, "muted": False},
        },
    )
    data = b.snapshot()
    data["audio"] = {
        "available": True,
        "capabilities": ["mute", "unmute", "set_volume"],
        "volume": 0.4,
        "muted": True,
    }
    data["power"] = {"capabilities": ["screen_off", "screen_on"], "display": {"display_on": True}}
    coordinator = SimpleNamespace(
        data=data, last_update_success=True, config_entry=None, async_contexts=lambda: (), command=AsyncMock()
    )
    device, app = BigscreenPlayer(coordinator), BigscreenPlayer(coordinator, "vacuumtube")
    assert device.volume_level == 0.4 and device.is_volume_muted is True and app.volume_level == 0.9
    wanted = (
        MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.TURN_ON
    )
    assert device.supported_features & wanted == wanted
    assert not app.supported_features & MediaPlayerEntityFeature.TURN_OFF
    await device.async_set_volume_level(0.2)
    coordinator.command.assert_awaited_with("set_volume", volume_level=0.2)
    await device.async_mute_volume(False)
    coordinator.command.assert_awaited_with("unmute")
    await device.async_turn_off()
    coordinator.command.assert_awaited_with("screen_off")
    await app.async_set_volume_level(0.3)
    coordinator.command.assert_awaited_with("volume_set", app="vacuumtube", volume_level=0.3)
    with pytest.raises(HomeAssistantError):
        await app.async_turn_off()
    assert device.state == MediaPlayerState.PLAYING
    data["power"]["display"]["display_on"] = False
    assert device.state == MediaPlayerState.OFF and app.state == MediaPlayerState.PLAYING
    data["audio"] = {"available": False, "capabilities": []}
    assert not device.supported_features & MediaPlayerEntityFeature.VOLUME_SET
