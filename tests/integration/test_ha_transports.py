"""Library browsing, network discovery and the optional MQTT transport."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from custom_components.bigscreen_bridge.media_player import BigscreenPlayer
from homeassistant.components.media_player import MediaPlayerEntityFeature

ALBUM = "library://album/12"


async def test_home_assistant_browses_sections_items_and_pages():
    apps = [
        {"id": "couchside", "name": "Couchside", "installed": True, "browse": True},
        {"id": "stremio", "name": "Stremio TV", "installed": True, "browse": True, "hook_installed": True},
        {"id": "vacuumtube", "name": "VacuumTube", "installed": True},
    ]
    pages = {
        None: {
            "items": [{"id": "album", "name": "Albums", "path": "album", "media_content_type": None}],
            "next_offset": None,
        },
        "album": {
            "items": [{"id": ALBUM, "name": "Album", "path": None, "media_content_type": "couchside_album"}],
            "next_offset": 50,
        },
    }

    async def command(name, **kwargs):
        if "app" not in kwargs:
            return {"items": [{"id": app["id"], "title": app["name"]} for app in apps]}
        return pages[kwargs.get("path")]

    coordinator = SimpleNamespace(
        data={"device_id": "d", "name": "TV", "apps": apps, "active_app": None},
        command=AsyncMock(side_effect=command),
        last_update_success=True,
    )
    player = BigscreenPlayer(coordinator)
    root = await player.async_browse_media()
    assert {child.media_content_id: child.can_expand for child in root.children} == {
        "couchside": True,
        "stremio": True,
        "vacuumtube": False,
    }
    sections = await player.async_browse_media("app", "couchside")
    assert sections.children[0].media_content_id == "couchside/album" and sections.children[0].can_expand
    albums = await player.async_browse_media("couchside_library", "couchside/album")
    item, more = albums.children
    assert (item.media_content_type, item.media_content_id, item.media_class, item.can_play) == (
        "couchside_album",
        ALBUM,
        "album",
        True,
    )
    assert more.media_content_id == "couchside/album:50"
    await player.async_browse_media("couchside_library", "couchside/album:50")
    coordinator.command.assert_awaited_with("browse", app="couchside", offset=50, limit=50, path="album")
    movies = BigscreenPlayer(coordinator, "stremio")
    assert movies.supported_features & MediaPlayerEntityFeature.BROWSE_MEDIA
    pages[None] = {"items": [], "next_offset": None}
    assert (await movies.async_browse_media()).title == "Stremio TV library"
    from homeassistant.exceptions import HomeAssistantError

    for player_, target in ((movies, "couchside"), (player, "vacuumtube"), (player, "couchside/../x")):
        with pytest.raises(HomeAssistantError):
            await player_.async_browse_media("x", target)


async def test_zeroconf_discovery_only_asks_for_the_token(bridge, monkeypatch):
    import aiohttp
    from custom_components.bigscreen_bridge.config_flow import ConfigFlow

    _, http = bridge
    async with aiohttp.ClientSession() as session:
        monkeypatch.setattr(
            "custom_components.bigscreen_bridge.config_flow.async_get_clientsession", lambda _: session
        )
        flow = ConfigFlow()
        flow.hass = None
        flow.context = {}

        async def set_unique_id(value):
            flow.context["unique_id"] = value

        flow.async_set_unique_id = set_unique_id
        flow._abort_if_unique_id_configured = Mock()
        flow.async_show_form = Mock(side_effect=lambda **kwargs: kwargs)
        flow.async_create_entry = Mock(side_effect=lambda **kwargs: kwargs)
        flow.async_abort = Mock(side_effect=lambda **kwargs: kwargs)
        found = SimpleNamespace(
            host=http.host,
            port=http.port,
            properties={"device_id": "test-device", "name": "TV", "protocol": "1"},
        )
        form = await flow.async_step_zeroconf(found)
        url = f"http://{http.host}:{http.port}"
        flow._abort_if_unique_id_configured.assert_called_once_with(updates={"url": url})
        assert form["step_id"] == "pair" and list(form["data_schema"].schema) == ["code"]
        assert (await flow.async_step_pair({"code": "b" * 48}))["errors"] == {"base": "invalid_auth"}
        created = await flow.async_step_pair({"code": "a" * 48})
        assert created == {"title": "TV", "data": {"url": url, "token": "a" * 48}}
        flow.context["unique_id"] = "another-device"
        assert (await flow.async_step_pair({"code": "a" * 48}))["errors"] == {"base": "wrong_device"}
        for properties in ({"name": "TV", "protocol": "1"}, {"device_id": "x", "protocol": "2"}):
            aborted = await flow.async_step_zeroconf(SimpleNamespace(host="h", port=1, properties=properties))
            assert aborted == {"reason": "not_supported"}
