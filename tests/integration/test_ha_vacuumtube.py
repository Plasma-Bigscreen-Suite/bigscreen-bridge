from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bigscreen_bridge.adapters import APPS, BridgeError
from custom_components.bigscreen_bridge.media_player import BigscreenPlayer
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.exceptions import HomeAssistantError

VIDEO = "M7lc1UVf-VE"


def hook():
    return SimpleNamespace(
        enabled=True,
        content_types=["video"],
        refresh=AsyncMock(),
        state={
            "ready": True,
            "capabilities": ["pause", "seek"],
            "media": {
                "state": "playing",
                "type": "video",
                "title": "YouTube test",
                "content_id": VIDEO,
                "video_id": VIDEO,
                "duration": 100,
                "position": 5,
                "poster": f"https://i.ytimg.com/vi/{VIDEO}/hqdefault.jpg",
                "updated_at": "2026-11-16T18:00:00Z",
            },
        },
        open=AsyncMock(return_value={"delivery": "video_selected"}),
        control=AsyncMock(return_value={"delivery": "player_called"}),
    )


async def test_bridge_and_native_youtube_entity(bridge):
    b, _ = bridge
    b.vacuumtube = hook()
    b.wm.windows = [{"id": "youtube", "desktop": APPS[3].flatpak, "active": True}]
    coordinator = SimpleNamespace(
        data=b.snapshot(),
        last_update_success=True,
        config_entry=None,
        async_contexts=lambda: (),
        command=AsyncMock(),
    )
    player = BigscreenPlayer(coordinator, "vacuumtube")
    assert player.name == "YouTube" and player.media_title == "YouTube test"
    assert player.media_content_type == "video" and player.media_content_id == VIDEO
    assert player.media_duration == 100 and player.media_position == 5
    assert player.media_image_url.endswith("/hqdefault.jpg")
    assert player.supported_features & MediaPlayerEntityFeature.SEEK
    assert not player.supported_features & MediaPlayerEntityFeature.VOLUME_SET
    await player.async_play_media("youtube_video", VIDEO)
    coordinator.command.assert_awaited_with("open", app="vacuumtube", content_type="video", content_id=VIDEO)
    await b.execute(dict(id="open", command="open", app="vacuumtube", content_type="video", content_id=VIDEO))
    b.vacuumtube.open.assert_awaited_once_with("open", "video", VIDEO)
    await b.execute(dict(id="seek", command="seek", app="vacuumtube", position=12))
    b.vacuumtube.control.assert_awaited_once_with("seek", "seek", position=12)
    with pytest.raises(HomeAssistantError):
        await player.async_play_media("flimmer_channel", "channel-" + "a" * 64)


async def test_youtube_volume_uses_only_advertised_controller(bridge):
    b, _ = bridge
    b.vacuumtube = hook()
    b.vacuumtube.state["capabilities"] += ["volume_set", "volume_mute"]
    b.vacuumtube.state["media"].update(volume=0.5, muted=True)
    b.wm.windows = [{"id": "youtube", "desktop": APPS[3].flatpak, "active": True}]
    coordinator = SimpleNamespace(
        data=b.snapshot(),
        last_update_success=True,
        config_entry=None,
        async_contexts=lambda: (),
        command=AsyncMock(),
    )
    player = BigscreenPlayer(coordinator, "vacuumtube")
    assert player.volume_level == 0.5 and player.is_volume_muted is True
    assert player.supported_features & MediaPlayerEntityFeature.VOLUME_SET
    assert player.supported_features & MediaPlayerEntityFeature.VOLUME_MUTE
    await player.async_set_volume_level(0.25)
    coordinator.command.assert_awaited_with("volume_set", app="vacuumtube", volume_level=0.25)
    await player.async_mute_volume(False)
    coordinator.command.assert_awaited_with("volume_mute", app="vacuumtube", muted=False)
    await b.execute(dict(id="level", command="volume_set", app="vacuumtube", volume_level=0.25))
    b.vacuumtube.control.assert_awaited_with("level", "volume_set", volume_level=0.25)
    for request in [
        dict(id="bad", command="volume_mute", app="vacuumtube", muted=1),
        dict(id="bad2", command="volume_set", app="vacuumtube", volume_level=True),
    ]:
        with pytest.raises(BridgeError):
            await b.execute(request)
