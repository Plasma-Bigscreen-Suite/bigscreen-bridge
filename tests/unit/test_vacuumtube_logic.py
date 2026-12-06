"""YouTube content IDs and volume values."""

import pytest
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.vacuumtube import validate_content

VIDEO = "M7lc1UVf-VE"


@pytest.mark.parametrize(
    "kind,value", [("video", VIDEO), ("playlist", "PLBCF2DAC6FFB574DE"), ("search", "KDE Bigscreen")]
)
def test_content_contract(kind, value):
    assert validate_content(kind, value) == (kind, value)


@pytest.mark.parametrize(
    "kind,value",
    [
        ("video", "https://youtube.com/watch"),
        ("video", True),
        ("playlist", "../secret"),
        ("search", "\nunsafe"),
        ("search", " "),
        ("unknown", VIDEO),
    ],
)
def test_invalid_content(kind, value):
    with pytest.raises(BridgeError):
        validate_content(kind, value)


@pytest.mark.parametrize("value", [-1, 2, True, "0.5", float("inf"), float("nan"), 10**400])
def test_invalid_volume(value):
    from bigscreen_bridge.vacuumtube import validate_volume

    with pytest.raises(BridgeError):
        validate_volume(value)
