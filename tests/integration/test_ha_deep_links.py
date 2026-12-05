from types import SimpleNamespace
from unittest.mock import AsyncMock

from custom_components.bigscreen_bridge.media_player import BigscreenPlayer


async def test_native_ha_uri_forwards_an_explicit_app_scope(bridge):
    b, _ = bridge
    coordinator = SimpleNamespace(
        data=b.snapshot(),
        last_update_success=True,
        config_entry=None,
        async_contexts=lambda: (),
        command=AsyncMock(),
    )
    main, youtube = BigscreenPlayer(coordinator), BigscreenPlayer(coordinator, "vacuumtube")
    await main.async_play_media("bigscreen_uri", "bigscreen://couchside")
    coordinator.command.assert_awaited_with("open_uri", uri="bigscreen://couchside")
    await youtube.async_play_media("bigscreen_uri", "bigscreen://vacuumtube/video/M7lc1UVf-VE")
    coordinator.command.assert_awaited_with(
        "open_uri", uri="bigscreen://vacuumtube/video/M7lc1UVf-VE", app="vacuumtube"
    )
