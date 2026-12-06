"""The discovery record and the MQTT settings rules."""

import pytest
from bigscreen_bridge import discovery
from bigscreen_bridge.mqtt import settings


def test_discovery_publishes_identity_but_never_on_loopback():
    config = {
        "device_id": "0123456789abcdef",
        "name": "Living room",
        "host": "0.0.0.0",
        "port": 8765,
        "token": "s" * 48,
    }
    record = discovery.service_record(config, "tv")
    assert record["instance"] == "Living room (01234567)" and record["port"] == 8765
    assert set(record["txt"]) == {b"device_id=0123456789abcdef", b"name=Living room", b"protocol=1"}
    assert not any(b"s" * 48 in entry for entry in record["txt"])
    for change in ({"host": "127.0.0.1"}, {"host": "::1"}, {"host": "localhost"}, {"discovery": False}):
        assert discovery.service_record({**config, **change}, "tv") is None
    assert discovery.service_record({"device_id": "x" * 8, "host": "0.0.0.0"}, "tv")["instance"].startswith(
        "tv ("
    )


def test_mqtt_settings_are_optional_and_validated():
    base = {"device_id": "tv-1", "token": "a" * 48}
    assert settings(base) is None
    options = settings({**base, "mqtt": {"host": "broker.local"}})
    assert options["base"] == "bigscreen/tv-1" and options["port"] == 1883 and options["commands"] is False
    for bad in (
        {"host": ""},
        {"host": "b", "port": 0},
        {"host": "b", "base_topic": "a/#"},
        {"host": "b", "base_topic": "/a"},
        {"host": "b", "commands": "yes"},
        {"host": "b", "password": 5},
        ["b"],
    ):
        with pytest.raises(ValueError):
            settings({**base, "mqtt": bad})
    with pytest.raises(ValueError):
        settings({"device_id": "tv/+", "mqtt": {"host": "b"}})
