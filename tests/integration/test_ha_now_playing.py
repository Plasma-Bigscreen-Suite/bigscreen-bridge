"""What is playing on the TV, and Sendspin's status, in Home Assistant."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from custom_components.bigscreen_bridge import binary_sensor, sensor
from custom_components.bigscreen_bridge.media_player import BigscreenPlayer
from ha_helpers import by_key, music_assistant
from homeassistant.components.media_player import MediaPlayerEntityFeature, MediaPlayerState, MediaType

SENDSPIN_PLAYER = {
    "id": "mpris::1.41",
    "app": "couchside",
    "state": "playing",
    "available": True,
    "role": "music_assistant",
    "media": {
        "title": "Clair de Lune",
        "artist": "Claude Debussy",
        "album": "Suite bergamasque",
        "genre": "Classical",
        "image_url": "http://ma.local:8095/imageproxy?path=x",
        "position": 96.0,
        "duration": 302.0,
    },
}
SENDSPIN_STATE = {
    "available": True,
    "status": "connected",
    "listening": True,
    "port": 8937,
    "music_assistant_connected": True,
    "server_address": "192.0.2.20",
    "pairing_code": None,
    "pairing_error": None,
    "last_log": "Starting Sendspin daemon: tv",
}


async def music_on_a_stremio_screen(coordinator, bridge, stream=True):
    """Stremio is focused and idle; Couchside's UI is closed; Sendspin plays music."""
    b, _ = bridge
    b.wm.windows = [{"id": "live", "desktop": "io.github.shreyasajj.StremioTV", "active": True}]
    b.sessions = SimpleNamespace(players={SENDSPIN_PLAYER["id"]: SENDSPIN_PLAYER}, receipts={}, listing=list)
    b.sendspin = SimpleNamespace(state=dict(SENDSPIN_STATE), lines=[])
    b.audio = SimpleNamespace(state={"streams": [{"role": "sendspin", "stream_active": stream}]})
    coordinator.async_set_updated_data(await coordinator._async_update_data())
    player = BigscreenPlayer(coordinator)
    player.hass = coordinator.hass
    return player


async def test_the_tv_player_shows_sendspin_music_while_another_app_is_focused(coordinator, bridge):
    player = await music_on_a_stremio_screen(coordinator, bridge)
    assert player.state == MediaPlayerState.PLAYING
    assert (player.media_title, player.media_artist, player.media_album_name) == (
        "Clair de Lune",
        "Claude Debussy",
        "Suite bergamasque",
    )
    assert player.media_image_url == "http://ma.local:8095/imageproxy?path=x"
    assert (player.media_position, player.media_duration) == (96.0, 302.0)
    assert player.media_content_type == MediaType.MUSIC
    assert player.extra_state_attributes["media_genre"] == "Classical"
    assert player.extra_state_attributes["playing_app"] == "couchside"
    assert player.source == "Stremio TV"  # the source stays the focused app
    assert not player.supported_features & MediaPlayerEntityFeature.PAUSE  # Sendspin is read-only


async def test_a_music_assistant_player_still_takes_over(coordinator, bridge, monkeypatch):
    b, _ = bridge
    b.couchside = SimpleNamespace(
        enabled=True, state={"ma_player_id": "local-ma-player"}, refresh=AsyncMock()
    )
    player = await music_on_a_stremio_screen(coordinator, bridge)
    await music_assistant(coordinator.hass, monkeypatch)
    assert player.media_title == "Be Mine"
    assert player.supported_features & MediaPlayerEntityFeature.PAUSE


async def test_app_players_do_not_follow_the_music(coordinator, bridge):
    await music_on_a_stremio_screen(coordinator, bridge)
    stremio = BigscreenPlayer(coordinator, "stremio")
    assert stremio.media_title is None
    assert stremio.extra_state_attributes["playing_app"] is None


async def test_now_playing_and_sendspin_entities(coordinator, bridge):
    await music_on_a_stremio_screen(coordinator, bridge)
    sensors = by_key(sensor.entities(coordinator))
    assert sensors["playing_app"].native_value == "Couchside"
    assert sensors["playing_app"].entity_category is None
    assert sensors["now_playing"].native_value == "Clair de Lune"
    attributes = sensors["now_playing"].extra_state_attributes
    assert (attributes["app"], attributes["genre"], attributes["state"]) == (
        "Couchside",
        "Classical",
        "playing",
    )
    assert sensors["sendspin"].native_value == "connected"
    assert sensors["sendspin"].extra_state_attributes["server_address"] == "192.0.2.20"
    assert sensors["sendspin"].entity_category.value == "diagnostic"
    binaries = by_key(binary_sensor.entities(coordinator))
    assert binaries["sendspin_connection"].is_on is True
    assert binaries["sendspin_stream"].is_on is True


async def test_long_titles_and_unknown_players(coordinator, bridge):
    b, _ = bridge
    long = {**SENDSPIN_PLAYER, "app": None, "media": {"title": "x" * 300}}
    b.sessions = SimpleNamespace(players={long["id"]: long}, receipts={}, listing=list)
    coordinator.async_set_updated_data(await coordinator._async_update_data())
    sensors = by_key(sensor.entities(coordinator))
    assert sensors["playing_app"].native_value == "Other player"
    assert len(sensors["now_playing"].native_value) == 255
    player = BigscreenPlayer(coordinator)
    assert player.state == MediaPlayerState.OFF  # nothing focused; an unknown player is not shown here


async def test_nothing_playing_and_older_bridges(coordinator, bridge):
    sensors = by_key(sensor.entities(coordinator))
    assert sensors["playing_app"].native_value == "Nothing playing"
    assert sensors["now_playing"].native_value is None
    assert "sendspin" not in sensors  # Couchside is installed, but this bridge has no Sendspin monitor
    assert "sendspin_connection" not in by_key(binary_sensor.entities(coordinator))
    del coordinator.data["now_playing"]  # a bridge from before now_playing
    assert sensors["playing_app"].native_value is None
    assert BigscreenPlayer(coordinator).state == MediaPlayerState.OFF


async def test_pause_music_for_video_switch(coordinator, bridge, tmp_path):
    from bigscreen_bridge.autopause import MusicAutoPause
    from custom_components.bigscreen_bridge import switch

    b, _ = bridge
    assert "music_auto_pause" not in by_key(switch.entities(coordinator))  # an older bridge
    b.auto_pause = MusicAutoPause(tmp_path / "sendspin.json")
    await music_on_a_stremio_screen(coordinator, bridge)
    toggle = by_key(switch.entities(coordinator))["music_auto_pause"]
    assert toggle.available and toggle.is_on is True
    await toggle.async_turn_off()
    coordinator.async_set_updated_data(await coordinator._async_update_data())
    assert toggle.is_on is False and b.auto_pause.enabled is False
    await toggle.async_turn_on()
    assert b.auto_pause.enabled is True


async def test_the_music_assistant_player_is_found_with_couchside_closed(coordinator, bridge, monkeypatch):
    b, _ = bridge
    player = await music_on_a_stremio_screen(coordinator, bridge)
    b.sendspin.state["player_id"] = "local-ma-player"
    coordinator.async_set_updated_data(await coordinator._async_update_data())
    await music_assistant(coordinator.hass, monkeypatch)
    assert player.media_title == "Be Mine"  # Music Assistant's entity, found through Sendspin's ID
    sensors = by_key(sensor.entities(coordinator))
    assert sensors["sendspin"].extra_state_attributes["player_id"] == "local-ma-player"
