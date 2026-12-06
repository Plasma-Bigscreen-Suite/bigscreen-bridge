"""D-Bus variant unwrapping and the MPRIS metadata mapping."""

import json

import pytest
from bigscreen_bridge import runtime_io
from bigscreen_bridge.mpris import media_state
from dbus_next import Variant


def test_unwrap_nested_variants():
    value = Variant("a{sv}", {"a": Variant("as", ["x", "y"]), "b": Variant("v", Variant("i", 3))})
    assert runtime_io.unwrap([value, (Variant("s", "z"),)]) == [{"a": ["x", "y"], "b": 3}, ["z"]]


# --- MPRIS ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status,expected",
    [
        ("Playing", "playing"),
        ("Paused", "paused"),
        ("Stopped", "idle"),
        ("Weird", "unknown"),
        (None, "unknown"),
    ],
)
def test_every_playback_status_maps(status, expected):
    from bigscreen_bridge.mpris import STATES

    assert STATES.get(status, "unknown") == expected


def test_media_state_drops_bad_metadata_and_never_exposes_urls():
    state = media_state(
        {
            "Metadata": {
                "xesam:title": "T" * 3000,
                "mpris:length": 2_000_000,
                "xesam:url": "file:///home/private.mkv",
            },
            "Position": 1_000_000,
        }
    )
    assert len(state["title"]) == 2048 and state["duration"] == 2 and state["position"] == 1
    assert "file://" not in json.dumps(state)
    bad = media_state({"Metadata": "nonsense", "Position": -5})
    assert bad["title"] == "" and "position" not in bad and "duration" not in bad
