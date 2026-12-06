"""Couchside's typed content IDs."""

import pytest
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.couchside import validate_content


@pytest.mark.parametrize(
    "kind,value",
    [
        ("track", "library://track/1"),
        ("album", "spotify--abc://album/1"),
        ("artist", "library://artist/1"),
        ("playlist", "library://playlist/1"),
        ("search", "Björk"),
        ("now_playing", ""),
    ],
)
def test_typed_content_validation(kind, value):
    assert validate_content(kind, value) == (kind, value)


@pytest.mark.parametrize(
    "kind,value",
    [
        ("track", "library://album/1"),
        ("track", "https://youtube.com/watch?v=a"),
        ("search", "a\n"),
        ("search", "x" * 513),
        ("eval", "process.exit()"),
    ],
)
def test_invalid_typed_content(kind, value):
    with pytest.raises(BridgeError):
        validate_content(kind, value)


def test_now_playing_takes_no_item():
    from bigscreen_bridge.couchside import validate_content

    with pytest.raises(BridgeError) as raised:
        validate_content("now_playing", "library://track/1")
    assert raised.value.code == "invalid_request"
