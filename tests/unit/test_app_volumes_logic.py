"""Reading `pactl --format=json list sink-inputs` for application volumes: which streams are off 100%."""

from bigscreen_bridge.app_volumes import FULL, NAME_LIMIT, RETRY_SECONDS, parse_sink_inputs


def row(index, *values, name="App", percent=None, mute=False):
    channels = ["front-left", "front-right"]
    volume = {
        channel: {"value": value, "value_percent": f"{round(value * 100 / FULL)}%"}
        for channel, value in zip(channels, values, strict=False)
    }
    if percent is not None:
        volume = {"mono": {"value_percent": percent}}
    return {"index": index, "mute": mute, "volume": volume, "properties": {"application.name": name}}


def test_full_is_pulseaudio_s_normal_volume():
    assert FULL == 65536
    assert RETRY_SECONDS >= 10


def test_a_stream_is_full_only_when_every_channel_is_at_100_percent():
    rows = [row(1, FULL, FULL), row(2, FULL, 13107), row(3, 98304, 98304), row(4, 13107, 13107)]
    assert parse_sink_inputs(rows) == [
        {"index": 1, "name": "App", "full": True},
        {"index": 2, "name": "App", "full": False},  # one channel turned down is enough
        {"index": 3, "name": "App", "full": False},  # above 100% is not 100% either
        {"index": 4, "name": "App", "full": False},
    ]


def test_a_channel_without_a_raw_value_is_read_from_its_percentage():
    rows = [row(1, percent="100%"), row(2, percent="20%"), row(3, percent="loud")]
    assert [stream["full"] for stream in parse_sink_inputs(rows)] == [True, False]


def test_the_name_is_the_application_s_bounded_or_unknown():
    long = {"index": 5, "volume": {"mono": {"value": FULL}}, "properties": {"application.name": "x" * 500}}
    bare = {"index": 6, "volume": {"mono": {"value": FULL}}}
    odd = {"index": 7, "volume": {"mono": {"value": FULL}}, "properties": {"application.name": 42}}
    names = [stream["name"] for stream in parse_sink_inputs([long, bare, odd])]
    assert names == ["x" * NAME_LIMIT, "unknown", "unknown"]


def test_anything_unreadable_is_skipped_rather_than_guessed():
    rows = [
        "not a stream",
        {"volume": {"mono": {"value": 1}}},  # no index
        {"index": "seven", "volume": {"mono": {"value": 1}}},
        {"index": True, "volume": {"mono": {"value": 1}}},
        {"index": 8},  # no volume: nothing to compare
        {"index": 9, "volume": {}},
        {"index": 10, "volume": {"mono": "loud"}},
        {"index": 11, "volume": {"mono": {"value": True}}},
        {"index": 12, "volume": "loud"},
        {"index": 13, "volume": {"mono": {"value": 1}}, "properties": "none"},
    ]
    assert parse_sink_inputs(rows) == [{"index": 13, "name": "unknown", "full": False}]
    assert parse_sink_inputs({"not": "a list"}) == []
    assert parse_sink_inputs(None) == []
