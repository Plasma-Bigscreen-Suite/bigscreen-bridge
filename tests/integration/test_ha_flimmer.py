from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bigscreen_bridge.adapters import APPS
from custom_components.bigscreen_bridge.media_player import BigscreenPlayer
from homeassistant.components.media_player import MediaPlayerEntityFeature, MediaPlayerState
from homeassistant.exceptions import HomeAssistantError

CHANNEL = "channel-" + "a" * 64


def hook():
    return SimpleNamespace(
        enabled=True,
        refresh=AsyncMock(),
        state={
            "protocol": 1,
            "ready": True,
            "capabilities": ["pause", "stop"],
            "media": {
                "state": "playing",
                "channel": {
                    "id": CHANNEL,
                    "name": "News",
                    "current": {"title": "Current programme"},
                    "next": {"title": "Next programme"},
                },
            },
        },
        open=AsyncMock(return_value={"delivery": "player_accepted"}),
        control=AsyncMock(return_value={"delivery": "player_accepted"}),
        browse=AsyncMock(
            return_value={"items": [{"id": CHANNEL, "name": "News"}], "total": 1, "next_offset": None}
        ),
    )


async def test_native_entity_channel_metadata_and_paginated_browse(bridge):
    b, _ = bridge
    b.flimmer = hook()
    b.wm.windows = [{"id": "iptv", "desktop": APPS[2].flatpak, "active": True}]
    coordinator = SimpleNamespace(
        data=b.snapshot(),
        last_update_success=True,
        config_entry=None,
        async_contexts=lambda: (),
        command=AsyncMock(),
    )
    active, app = BigscreenPlayer(coordinator), BigscreenPlayer(coordinator, "flimmer")
    assert active.state == app.state == MediaPlayerState.PLAYING
    assert app.media_title == "Current programme" and app.media_channel == "News"
    assert app.media_content_id == CHANNEL and app.media_content_type == "channel"
    assert app.media_duration is None and app.media_position is None and app.media_image_url is None
    assert app.supported_features & MediaPlayerEntityFeature.BROWSE_MEDIA
    assert app.supported_features & MediaPlayerEntityFeature.PAUSE
    assert not app.supported_features & (MediaPlayerEntityFeature.SEEK | MediaPlayerEntityFeature.VOLUME_SET)
    await app.async_play_media("flimmer_channel", CHANNEL)
    coordinator.command.assert_awaited_with("open", app="flimmer", content_type="channel", content_id=CHANNEL)
    await app.async_media_pause()
    coordinator.command.assert_awaited_with("pause", app="flimmer")
    coordinator.command.return_value = {"items": [{"id": CHANNEL, "name": "News"}], "next_offset": 50}
    page = await app.async_browse_media()
    assert page.children[0].media_content_type == "flimmer_channel"
    assert page.children[1].media_content_id == "flimmer:50"
    await active.async_browse_media("flimmer_channels", "flimmer:50")
    coordinator.command.assert_awaited_with("browse", app="flimmer", offset=50, limit=50)
    with pytest.raises(HomeAssistantError):
        await app.async_play_media("stremio_movie", "tt123")
    with pytest.raises(HomeAssistantError):
        await BigscreenPlayer(coordinator, "stremio").async_play_media("flimmer_channel", CHANNEL)
    coordinator.data["active_app"] = "couchside"
    # Still playing in the background: the main player stays on it.
    assert active.supported_features & MediaPlayerEntityFeature.PAUSE
    coordinator.data["now_playing"] = None  # once nothing plays, it follows the focused app
    assert not active.supported_features & MediaPlayerEntityFeature.PAUSE
