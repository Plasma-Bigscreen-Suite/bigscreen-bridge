"""Flimmer channel IDs and browse pages."""

import pytest
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.flimmer import validate_channel, validate_page

CHANNEL = "channel-" + "a" * 64


@pytest.mark.parametrize("value", [None, True, "https://provider/secret", "a", "channel-" + "x" * 64])
def test_invalid_channel(value):
    with pytest.raises(BridgeError):
        validate_channel(value)
    assert validate_channel(CHANNEL) == CHANNEL


@pytest.mark.parametrize("offset,limit", [(True, 1), (-1, 1), (0, 51), (0, 0), (0, False), (0.5, 2)])
def test_invalid_pages(offset, limit):
    with pytest.raises(BridgeError):
        validate_page(offset, limit)
