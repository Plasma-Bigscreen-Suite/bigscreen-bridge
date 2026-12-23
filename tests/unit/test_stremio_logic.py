"""Stremio content IDs and seek positions."""

import pytest
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.hooks import reported_audio
from bigscreen_bridge.stremio import validate_content, validate_seek


@pytest.mark.parametrize(
    "kind,value",
    [
        ("movie", "tt0133093"),
        ("series", "kitsu:42"),
        ("episode", {"series_id": "tt0944947", "video_id": "tt0944947:1:2"}),
    ],
)
def test_content_contract(kind, value):
    assert validate_content(kind, value) == (kind, value)


@pytest.mark.parametrize(
    "kind,value",
    [
        ("movie", "https://example.org"),
        ("movie", "tt1/../a"),
        ("episode", {"series_id": "tt1", "video_id": "tt1:1:2", "url": "file:///tmp/movie"}),
        ("episode", "tt1:1:2"),
        ("unknown", "tt1"),
    ],
)
def test_invalid_content_contract(kind, value):
    with pytest.raises(BridgeError):
        validate_content(kind, value)


@pytest.mark.parametrize("resume", ["true", 1, None])
def test_resume_must_be_a_boolean(resume):
    with pytest.raises(BridgeError, match="Resume must be boolean") as caught:
        validate_content("movie", "tt0133093", resume)
    assert caught.value.code == "invalid_request"


@pytest.mark.parametrize("position", [-1, float("nan"), float("inf"), True, "5", 10**400])
def test_invalid_seek(position):
    with pytest.raises(BridgeError):
        validate_seek(position)


@pytest.mark.parametrize(
    "state,expected",
    [
        ({"ready": True, "media": {"audio_open": True}}, True),
        ({"ready": True, "media": {"audio_open": False}}, False),
        ({"ready": True, "media": {}}, None),
        ({"ready": True}, None),
        ({"ready": True, "media": {"audio_open": "yes"}}, None),
        ({"ready": False, "media": {"audio_open": True}}, None),
        (None, None),
    ],
)
def test_only_a_ready_app_that_says_so_reports_its_audio_output(state, expected):
    assert reported_audio(state) is expected
