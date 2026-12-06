"""The bigscreen:// link contract and the desktop entry that registers it."""

import pytest
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.deep_links import parse_uri
from bigscreen_bridge.open_link import desktop_entry


@pytest.mark.parametrize(
    "uri,expected",
    [
        ("bigscreen://couchside", {"command": "focus", "app": "couchside"}),
        ("bigscreen://flimmer/", {"command": "focus", "app": "flimmer"}),
        (
            "bigscreen://couchside/now_playing",
            {"command": "open", "app": "couchside", "content_type": "now_playing", "content_id": ""},
        ),
        (
            "bigscreen://couchside/album/library%3A%2F%2Falbum%2F123",
            {
                "command": "open",
                "app": "couchside",
                "content_type": "album",
                "content_id": "library://album/123",
            },
        ),
        (
            "bigscreen://stremio/movie/tt0133093",
            {"command": "open", "app": "stremio", "content_type": "movie", "content_id": "tt0133093"},
        ),
        (
            "bigscreen://stremio/episode/tt0944947/tt0944947%3A1%3A2?resume=true",
            {
                "command": "open",
                "app": "stremio",
                "content_type": "episode",
                "content_id": {"series_id": "tt0944947", "video_id": "tt0944947:1:2"},
                "resume": True,
            },
        ),
        (
            "bigscreen://vacuumtube/video/M7lc1UVf-VE",
            {"command": "open", "app": "vacuumtube", "content_type": "video", "content_id": "M7lc1UVf-VE"},
        ),
        (
            "bigscreen://vacuumtube/search/KDE%20Bigscreen",
            {"command": "open", "app": "vacuumtube", "content_type": "search", "content_id": "KDE Bigscreen"},
        ),
        (
            "bigscreen://flimmer/channel/channel-" + "a" * 64,
            {
                "command": "open",
                "app": "flimmer",
                "content_type": "channel",
                "content_id": "channel-" + "a" * 64,
            },
        ),
    ],
)
def test_shared_uri_contract(uri, expected):
    assert parse_uri(uri) == expected


@pytest.mark.parametrize(
    "uri",
    [
        None,
        True,
        "",
        "http://example.org",
        "file:///tmp/private",
        "bigscreen://unknown",
        "bigscreen://user:password@vacuumtube/video/M7lc1UVf-VE",
        "bigscreen://vacuumtube:8765",
        "bigscreen://vacuumtube/video/%FF",
        "bigscreen://vacuumtube/video/%xx",
        "bigscreen://vacuumtube//video/M7lc1UVf-VE",
        "bigscreen://vacuumtube/search/%00",
        "bigscreen://vacuumtube/video/https%3A%2F%2Fexample.org",
        "bigscreen://couchside#fragment",
        "bigscreen://couchside?resume=true",
        "bigscreen://stremio/movie/tt1?url=https://example.org",
        "bigscreen://stremio/movie/tt1?resume=true&resume=false",
        "bigscreen://stremio/movie/tt1?resume=True",
        "bigscreen://couchside/album/library://album/1",
        "bigscreen://vacuumtube/search/" + "x" * 9000,
    ],
)
def test_invalid_links(uri):
    with pytest.raises(BridgeError):
        parse_uri(uri)


@pytest.mark.parametrize(
    ("uri", "code", "message"),
    [
        ("bigscreen://stremio/movie", "invalid_request", "Invalid Stremio URI path"),
        ("bigscreen://stremio/episode/tt0944947", "invalid_request", "Invalid Stremio URI path"),
        ("bigscreen://couchside/album/a/b", "invalid_request", "one path segment"),
        ("bigscreen://flimmer/search/news", "unsupported", "channel ID"),
        ("bigscreen://flimmer/channel", "unsupported", "channel ID"),
        ("bigscreen://vacuumtube/video", "invalid_request", "one content ID"),
        ("bigscreen://vacuumtube/video/a/b", "invalid_request", "one content ID"),
    ],
)
def test_links_with_the_wrong_number_of_path_segments(uri, code, message):
    with pytest.raises(BridgeError, match=message) as caught:
        parse_uri(uri)
    assert caught.value.code == code


def test_desktop_entry_quotes_program_and_keeps_uri_as_one_field():
    entry = desktop_entry("/home/me/a path/bin/open")
    assert len(entry.splitlines()) == 8
    assert "MimeType=x-scheme-handler/bigscreen;" in entry
    assert 'Exec="/home/me/a path/bin/open" --notify %u' in entry
    assert "%%u" in desktop_entry("/home/me/percent%u/open")
