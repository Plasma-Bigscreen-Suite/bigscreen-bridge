"""The MPRIS registry's Sendspin pause and the signals it ignores, against a stand-in session bus."""

import pytest
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.mpris import MprisRegistry
from dbus_next import Message
from test_dbus_edges import FakeMpris, player

SENDSPIN = "org.mpris.MediaPlayer2.sendspin"


def sendspin(owner=":1.20", status="Playing", **extra):
    return player(owner, status=status, identity="Sendspin", desktop="", **extra)


async def registry_with(players):
    bus = FakeMpris(players)
    registry = MprisRegistry(bus)
    await registry.initialize()
    return registry, bus


async def test_sendspin_is_paused_when_it_plays():
    registry, bus = await registry_with({SENDSPIN: sendspin()})
    (key,) = registry.players
    assert registry.players[key]["role"] == "music_assistant"
    assert await registry.pause_music(key) == {"changed": True}
    assert bus.calls[-1] == "Pause" and bus.players[SENDSPIN]["player"]["PlaybackStatus"] == "Paused"


async def test_sendspin_that_is_not_playing_is_left_alone():
    registry, bus = await registry_with({SENDSPIN: sendspin(status="Paused")})
    (key,) = registry.players
    assert await registry.pause_music(key) == {"changed": False, "state": "paused"}
    assert "Pause" not in bus.calls


@pytest.mark.parametrize(
    ("change", "code", "message"),
    [
        (lambda r, b, key: r.players.clear(), "not_ready", "Sendspin's player is unavailable"),
        (lambda r, b, key: r.players[key].update(role="other"), "not_ready", "player is unavailable"),
        (lambda r, b, key: b.players[SENDSPIN].update(owner=":1.99"), "not_ready", "player changed"),
        (lambda r, b, key: b.players.pop(SENDSPIN), "not_ready", "player changed"),
        (
            lambda r, b, key: b.players[SENDSPIN]["player"].update(CanPause=False),
            "unsupported",
            "does not offer pause",
        ),
    ],
)
async def test_sendspin_pause_refusals(change, code, message):
    registry, bus = await registry_with({SENDSPIN: sendspin()})
    (key,) = registry.players
    change(registry, bus, key)
    with pytest.raises(BridgeError, match=message) as caught:
        await registry.pause_music(key)
    assert caught.value.code == code and "Pause" not in bus.calls


async def test_method_calls_and_replies_are_not_signals():
    registry, bus = await registry_with({"org.mpris.MediaPlayer2.vlc": player(":1.10")})
    registry.dirty = False
    call = Message(
        destination="org.mpris.MediaPlayer2.vlc",
        path="/org/mpris/MediaPlayer2",
        interface="org.freedesktop.DBus.Properties",
        member="PropertiesChanged",
    )
    call.sender = ":1.10"
    for handler in bus.handlers:
        handler(call)
    assert registry.dirty is False
