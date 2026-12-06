"""The self-updater's version ordering, channel choice and playback check."""

from bigscreen_bridge.update import (
    is_playing,
    parse_version,
    pick_release,
)

STABLE = {"tag_name": "v0.3.1", "prerelease": False, "draft": False}


def test_versions_order_prereleases_before_final():
    assert (
        parse_version("v0.3.1rc1")
        < parse_version("0.3.1rc2")
        < parse_version("0.3.1")
        < parse_version("0.3.2rc1")
    )
    assert (
        parse_version("0.3") is None and parse_version("latest") is None and parse_version("0.3.1-x") is None
    )


def test_stable_channel_skips_prereleases_and_drafts():
    releases = [
        {"tag_name": "v0.4.0rc1", "prerelease": True, "draft": False},
        {"tag_name": "v0.3.2", "prerelease": False, "draft": True},
        STABLE,
        {"tag_name": "nightly", "prerelease": False, "draft": False},
    ]
    assert pick_release(releases, "stable", "0.3.0")["tag_name"] == "v0.3.1"
    assert pick_release(releases, "prerelease", "0.3.0")["tag_name"] == "v0.4.0rc1"
    assert pick_release(releases, "stable", "0.3.1") is None
    assert (
        pick_release(releases, "stable", "unknown")["tag_name"] == "v0.3.1"
    )  # a dev install takes any release


def test_playing_is_read_from_apps_and_sessions():
    assert is_playing({"snapshot": {"apps": [{"state": "playing"}], "sessions": []}})
    assert is_playing({"snapshot": {"apps": [], "sessions": [{"state": "playing"}]}})
    assert not is_playing({"snapshot": {"apps": [{"state": "paused"}]}})
    assert not is_playing({})
