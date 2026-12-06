"""Parsing of volume, stream, DPMS and inhibitor listings, and the power configuration rules."""

import pytest
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.audio import parse_streams, parse_volume
from bigscreen_bridge.power import PowerManager, blocked_inhibitors, parse_dpms


def test_dpms_and_inhibitors_keep_display_and_machine_distinct():
    assert parse_dpms("dpms mode for screen HDMI-A-1: off\n")["display_on"] is False
    assert not parse_dpms("not supported")["supported"]
    rows = [
        ["handle-power-key:handle-suspend-key", "PowerDevil", "handles keys", "block", 1000, 1],
        ["sleep", "NetworkManager", "drain", "delay", 0, 2],
        ["sleep:shutdown", "Recorder", "recording", "block", 1000, 3],
    ]
    assert [row["who"] for row in blocked_inhibitors(rows, "sleep")] == ["Recorder"]


def test_audio_parser_does_not_equate_uncorked_stream_with_nonzero_audio():
    assert parse_volume("Volume: 0.50 [MUTED]\n")["muted"] is True
    rows = [
        {
            "index": 1,
            "corked": False,
            "mute": False,
            "volume": {"front-left": {"value_percent": "50%"}},
            "properties": {"application.id": "org.sendspin.cli", "application.name": "Sendspin"},
        }
    ]
    stream = parse_streams(rows)[0]
    assert stream["role"] == "sendspin" and stream["app"] == "couchside"
    assert stream["stream_active"] is True and stream["producing_audio"] is None


@pytest.mark.parametrize("text", ["", "Volume: loud", "Volume: 0.4 [MUTED] extra"])
def test_unreadable_volume(text):
    with pytest.raises(BridgeError):
        parse_volume(text)


def test_streams_skip_malformed_rows():
    rows = [
        "not a row",
        {"properties": "nope"},
        {"properties": {}, "index": "x"},
        {
            "properties": {"application.name": "VLC"},
            "index": 3,
            "corked": False,
            "mute": False,
            "volume": {"front-left": {"value_percent": "50%"}},
        },
    ]
    assert parse_streams({"not": "a list"}) == []
    (stream,) = parse_streams(rows)
    assert stream["index"] == 3 and stream["volume"] == 0.5 and stream["stream_active"] is True


# --- display power, logind and the screen locker ----------------------------------------


def test_dpms_parsing():
    assert parse_dpms("garbage") == {"supported": False, "outputs": {}, "display_on": None}
    state = parse_dpms("dpms mode for screen HDMI-A-1: off\ndpms mode for screen DP-1: on\n")
    assert state["display_on"] is True and state["outputs"] == {"HDMI-A-1": "off", "DP-1": "on"}


def test_only_blocking_inhibitors_for_the_operation_count():
    rows = [
        ["sleep:shutdown", "Updater", "Installing", "block"],
        ["sleep", "Player", "Playing", "delay"],
        ["idle", "Video", "Watching", "block"],
        ["short"],
    ]
    assert [row["who"] for row in blocked_inhibitors(rows, "shutdown")] == ["Updater"]
    assert [row["who"] for row in blocked_inhibitors(rows, "sleep")] == ["Updater"]


def test_unknown_allowed_actions_are_a_configuration_error():
    with pytest.raises(ValueError):
        PowerManager(None, None, {"allowed_system_actions": ["format_disk"]})
    with pytest.raises(ValueError):
        PowerManager(None, None, {"allowed_system_actions": "suspend"})
