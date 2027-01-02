"""A film that has the whole display, in Home Assistant: the television is on and plays."""

from types import SimpleNamespace

from bigscreen_bridge.display import ExclusiveDisplay
from bigscreen_bridge.power import PowerManager
from component_peers import until
from custom_components.bigscreen_bridge import binary_sensor
from custom_components.bigscreen_bridge.media_player import BigscreenPlayer
from display_peer import FakeDisplay
from ha_helpers import by_key
from homeassistant.components.media_player import MediaPlayerEntityFeature, MediaPlayerState

FILM = {
    "ready": True,
    "capabilities": ["play", "pause", "stop", "seek"],
    "media": {
        "state": "playing",
        "title": "A Film",
        "duration": 7200,
        "position": 60,
        "exclusive_display": True,
    },
}


async def test_the_television_stays_on_and_playing_while_a_film_has_the_display(
    coordinator, bridge, bus, private_bus
):
    b, _ = bridge
    screen = ["dpms mode for screen HDMI-A-1: on\n"]

    async def kscreen_doctor(*argv, **kwargs):
        return screen[0]

    service = await FakeDisplay().start(private_bus)
    b.display = ExclusiveDisplay(bus)
    await b.display.subscribe()
    b.power = PowerManager(bus, None, runner=kscreen_doctor, display_command="kscreen", exclusive=b.display)
    b.stremio = SimpleNamespace(enabled=True, state=FILM, content_types=["movie"])
    await b.power.refresh()

    async def read():
        await b.power.refresh()
        coordinator.async_set_updated_data(await coordinator._async_update_data())
        display = by_key(binary_sensor.entities(coordinator))["display"]
        return BigscreenPlayer(coordinator), display.is_on

    service.acquire()
    await until(lambda: b.display.state == "active")
    screen[0] = ""  # the desktop has no screen, and no window is active
    player, on = await read()
    assert on is True and player.state == MediaPlayerState.PLAYING
    assert player.source == "Stremio TV" and player.media_title == "A Film"
    assert player.supported_features & MediaPlayerEntityFeature.PAUSE
    assert player.supported_features & MediaPlayerEntityFeature.TURN_OFF

    await service.give_back()
    await until(lambda: not b.display.in_use)
    player, on = await read()
    assert on is None  # from the screen itself again
    await service.stop()
