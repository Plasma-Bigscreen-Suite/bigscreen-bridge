from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bigscreen_bridge.adapters import APPS
from custom_components.bigscreen_bridge.media_player import BigscreenPlayer
from homeassistant.components.media_player import MediaPlayerEntityFeature, MediaPlayerState
from homeassistant.exceptions import HomeAssistantError


def hook():
    return SimpleNamespace(
        enabled=True,
        content_types=["movie", "series", "episode"],
        refresh=AsyncMock(),
        state={
            "ready": True,
            "capabilities": ["play", "pause", "stop", "seek"],
            "media": {
                "state": "playing",
                "title": "Episode",
                "type": "series",
                "episode": "S02E03 — Title",
                "position": 42,
                "duration": 120,
                "poster": "https://example.org/poster.jpg",
                "updated_at": "2026-11-16T12:00:00Z",
                "content_id": "tt123",
            },
        },
        open=AsyncMock(return_value={"delivery": "detail", "type": "movie", "id": "tt123"}),
        control=AsyncMock(return_value={"command": "pause"}),
    )


async def test_native_entity_metadata_flags_and_owner_switch(bridge):
    b, _ = bridge
    b.stremio = hook()
    b.wm.windows = [{"id": "stremio", "desktop": APPS[1].flatpak, "active": True}]
    coordinator = SimpleNamespace(
        data=b.snapshot(),
        last_update_success=True,
        config_entry=None,
        async_contexts=lambda: (),
        command=AsyncMock(),
    )
    active = BigscreenPlayer(coordinator)
    app = BigscreenPlayer(coordinator, "stremio")
    assert active.state == app.state == MediaPlayerState.PLAYING
    assert app.unique_id == "test-device_stremio" and app.media_position == 42 and app.media_duration == 120
    assert (
        app.media_season == 2
        and app.media_episode == 3
        and app.media_image_url == "https://example.org/poster.jpg"
    )
    assert app.media_position_updated_at.utcoffset().total_seconds() == 0
    assert app.supported_features & MediaPlayerEntityFeature.SEEK
    assert not app.supported_features & MediaPlayerEntityFeature.VOLUME_SET
    await app.async_media_pause()
    coordinator.command.assert_awaited_with("pause", app="stremio")
    await app.async_play_media(
        "stremio_episode", '{"series_id":"tt123","video_id":"tt123:2:3"}', extra={"resume": True}
    )
    coordinator.command.assert_awaited_with(
        "open",
        app="stremio",
        content_type="episode",
        content_id={"series_id": "tt123", "video_id": "tt123:2:3"},
        resume=True,
    )
    coordinator.data["active_app"] = "couchside"
    # Still playing in the background: the main player stays on it.
    assert active.supported_features & MediaPlayerEntityFeature.PAUSE
    coordinator.data["now_playing"] = None  # once nothing plays, it follows the focused app
    assert not active.supported_features & MediaPlayerEntityFeature.PLAY
    assert app.supported_features & MediaPlayerEntityFeature.PLAY
    assert app.source == "Stremio TV" and app.source_list is None
    with pytest.raises(HomeAssistantError):
        await active.async_media_pause()
    with pytest.raises(HomeAssistantError):
        await app.async_play_media("couchside_search", "Music")


async def test_an_open_audio_device_changes_nothing_for_the_entity(bridge):
    """The bridge's additive `audio_open` and `release_audio` must not look like player features."""
    b, _ = bridge
    b.stremio = hook()
    b.wm.windows = [{"id": "stremio", "desktop": APPS[1].flatpak, "active": True}]
    coordinator = SimpleNamespace(
        data=b.snapshot(), last_update_success=True, config_entry=None, async_contexts=lambda: ()
    )
    before = BigscreenPlayer(coordinator, "stremio")
    features, state = before.supported_features, before.state
    b.stremio.state["capabilities"].append("release_audio")
    b.stremio.state["media"]["audio_open"] = True
    coordinator.data = b.snapshot()
    entry = next(app for app in coordinator.data["apps"] if app["id"] == "stremio")
    assert entry["audio_open"] is True and "release_audio" in entry["capabilities"]
    player = BigscreenPlayer(coordinator, "stremio")
    assert player.supported_features == features and player.state == state
