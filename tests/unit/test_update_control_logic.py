"""The `update` state: what a person and Home Assistant are told, from the updater's record."""

import pytest
from bigscreen_bridge.local import envelope
from bigscreen_bridge.update import release_url
from bigscreen_bridge.update_control import describe, iso

STABLE = {"channel": "stable", "auto": True}
NOW = 1_800_000_000.0


def state(status, installed="0.5.0", active=False, started_at=None, settings=STABLE):
    return describe(status, installed, settings, active, started_at, NOW)


def test_never_checked_is_unknown_not_up_to_date():
    assert state({}) == {
        "installed": "0.5.0",
        "latest": None,
        "available": None,
        "release_url": None,
        "channel": "stable",
        "auto": True,
        "checked_at": None,
        "check_error": None,
        "running": False,
        "phase": "idle",
        "target": None,
        "last_result": None,
    }


def test_a_newer_release_is_available_and_an_equal_or_older_one_is_not():
    url = "https://github.com/Plasma-Bigscreen-Suite/bigscreen-bridge/releases/tag/v0.5.1"
    newer = state({"latest": "0.5.1", "release_url": url, "checked_at": NOW - 60})
    assert newer["available"] is True and newer["latest"] == "0.5.1" and newer["release_url"] == url
    assert newer["checked_at"] == "2027-01-15T07:59:00.000Z"
    assert state({"latest": "0.5.0"})["available"] is False
    assert state({"latest": "0.4.9"})["available"] is False
    # A development install has no version to compare; any release is newer.
    assert state({"latest": "0.5.1"}, installed="unknown")["available"] is True


def test_values_that_are_not_what_the_updater_writes_are_dropped():
    odd = state(
        {
            "latest": "latest",
            "release_url": "https://example.org/evil",
            "checked_at": "yesterday",
            "check_error": "",
            "phase": "rm -rf",
            "target": "0.5.1",
            "last": {"outcome": "pwned", "version": 5, "message": "x" * 1000, "at": True},
        }
    )
    assert odd["latest"] is None and odd["available"] is None and odd["release_url"] is None
    assert odd["checked_at"] is None and odd["check_error"] is None
    assert odd["phase"] == "idle" and odd["target"] is None and odd["running"] is False
    assert odd["last_result"] == {
        "outcome": "failed",
        "version": None,
        "from": None,
        "message": "x" * 300,
        "at": None,
    }
    # A link only comes with a version it belongs to.
    assert state({"release_url": "https://github.com/x"})["release_url"] is None


@pytest.mark.parametrize(
    ("status", "active", "started_at", "phase", "running", "target"),
    [
        # The unit runs: the updater's own phase, and what it installs.
        ({"phase": "installing", "target": "0.5.1"}, True, None, "installing", True, "0.5.1"),
        ({"phase": "waiting", "target": "0.5.1"}, True, None, "waiting", True, "0.5.1"),
        # Just asked: systemd has not started the unit yet, or the updater has written nothing.
        ({"phase": "idle"}, False, NOW - 5, "starting", True, None),
        ({"phase": "idle"}, True, None, "starting", True, None),
        # Asked too long ago without systemd starting it: not running.
        ({}, False, NOW - 31, "idle", False, None),
        # A record from an updater that was stopped half way: not running.
        ({"phase": "installing", "target": "0.5.1"}, False, None, "idle", False, None),
    ],
)
def test_running_follows_systemd_not_a_stale_record(status, active, started_at, phase, running, target):
    described = state(status, active=active, started_at=started_at)
    assert (described["phase"], described["running"], described["target"]) == (phase, running, target)


def test_the_last_outcome_and_settings_are_reported():
    last = {"outcome": "rolled_back", "version": "0.5.1", "from": "0.5.0", "message": "m", "at": NOW}
    described = state({"last": last}, settings={"channel": "prerelease", "auto": False})
    assert described["last_result"] == {
        "outcome": "rolled_back",
        "version": "0.5.1",
        "from": "0.5.0",
        "message": "m",
        "at": "2027-01-15T08:00:00.000Z",
    }
    assert described["channel"] == "prerelease" and described["auto"] is False


def test_times_are_utc_with_milliseconds():
    assert iso(0) == "1970-01-01T00:00:00.000Z"
    assert iso(None) is None and iso(False) is None and iso("1") is None


def test_release_pages_come_from_github_only():
    assert release_url({"tag_name": "v0.5.1", "html_url": "https://github.com/o/r/releases/tag/v0.5.1"}) == (
        "https://github.com/o/r/releases/tag/v0.5.1"
    )
    for odd in ({}, {"html_url": "https://evil.example/x"}, {"html_url": 3}):
        assert release_url({"tag_name": "v0.5.1", **odd}) == (
            "https://github.com/Plasma-Bigscreen-Suite/bigscreen-bridge/releases/tag/v0.5.1"
        )


def test_update_refusals_map_to_the_components_codes_on_the_session_bus():
    for code, local in (("playing", "busy"), ("up_to_date", "not_found"), ("busy", "busy")):
        reply = envelope({"id": "u", "ok": False, "error": {"code": code, "message": "m"}})
        assert reply["error"]["code"] == local
