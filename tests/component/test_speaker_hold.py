"""The speaker hold: Couchside's `sendspin.hold` file, written while a video app is in front, and
the bridge pausing the music when it first places one."""

import asyncio
import json
import logging
import os
import stat
from types import SimpleNamespace

import pytest
from bigscreen_bridge.adapters import VIDEO_APPS, BridgeError
from bigscreen_bridge.speaker_hold import SpeakerHold

START = 1_800_000_000.25  # wall clock, seconds


class Clock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now


def couchside(tmp_path):
    """Couchside's Flatpak home with its state directory, as after Couchside has run once."""
    root = tmp_path / "app"
    (root / ".local/state/couchside").mkdir(parents=True)
    return root


def hold_file(root):
    return root / ".local/state/couchside/sendspin.hold"


def content(root):
    return json.loads(hold_file(root).read_text())


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def hold(tmp_path, clock):
    return SpeakerHold(root=couchside(tmp_path), clock=clock)


@pytest.mark.parametrize("app", ["stremio", "flimmer", "vacuumtube"])
def test_each_video_app_in_front_places_the_hold(hold, app, caplog):
    assert VIDEO_APPS == ("stremio", "flimmer", "vacuumtube")
    assert hold.state() == {"held": False, "reason": None}
    assert hold.placing(app) is True
    with caplog.at_level(logging.INFO, logger="bigscreen_bridge.speaker_hold"):
        assert hold.update(app) is True
    path = hold_file(hold.directory.parents[2])
    assert path.read_text() == json.dumps({"until": 1_800_000_060, "reason": app})
    assert json.loads(path.read_text()) == {"until": 1_800_000_060, "reason": app}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not path.with_name("sendspin.hold.tmp").exists()
    assert hold.state() == {"held": True, "reason": app}
    assert hold.placing(app) is False  # already held
    assert caplog.messages == [f"Speaker off while {app} is in front"]


@pytest.mark.parametrize("app", [None, "couchside", "unknown"])
def test_no_video_app_in_front_holds_nothing(hold, app):
    assert hold.placing(app) is False
    assert hold.update(app) is False
    assert not hold_file(hold.directory.parents[2]).exists()


def test_the_hold_is_written_again_every_20_seconds(hold, clock):
    root = hold.directory.parents[2]
    hold.update("stremio")
    clock.now = START + 19.9
    assert hold.update("stremio") is False
    assert content(root)["until"] == 1_800_000_060  # not rewritten before 20 s
    clock.now = START + 20
    assert hold.update("stremio") is False  # renewed, but the snapshot's view is unchanged
    assert content(root) == {"until": 1_800_000_080, "reason": "stremio"}
    clock.now = START + 39
    hold.update("stremio")
    assert content(root)["until"] == 1_800_000_080
    clock.now = START + 5  # the wall clock set back: written again, or the hold could run out
    hold.update("stremio")
    assert content(root)["until"] == 1_800_000_065


def test_another_video_app_in_front_is_written_at_once(hold, clock):
    hold.update("stremio")
    clock.now = START + 1
    assert hold.placing("vacuumtube") is False  # still held: not a new placement
    assert hold.update("vacuumtube") is True
    assert content(hold.directory.parents[2]) == {"until": 1_800_000_061, "reason": "vacuumtube"}
    assert hold.state() == {"held": True, "reason": "vacuumtube"}


@pytest.mark.parametrize("app", [None, "couchside"])
def test_leaving_the_video_app_releases_the_hold_at_once(hold, app, caplog):
    hold.update("flimmer")
    with caplog.at_level(logging.INFO, logger="bigscreen_bridge.speaker_hold"):
        assert hold.update(app) is True
    assert not hold_file(hold.directory.parents[2]).exists()
    assert hold.state() == {"held": False, "reason": None}
    assert caplog.messages == ["Speaker on again: no video app in front"]
    assert hold.update(app) is False  # nothing more to do
    assert hold.placing("flimmer") is True  # coming back is a new placement


def test_a_leftover_hold_is_removed_on_start_without_a_video_app(tmp_path, clock):
    root = couchside(tmp_path)
    hold_file(root).write_text('{"until": 1800000100, "reason": "stremio"}')
    hold = SpeakerHold(root=root, clock=clock)
    assert hold.update(None) is False  # it was never this bridge's hold
    assert not hold_file(root).exists()
    hold_file(root).write_text("{}")  # only the first look clears what an earlier run left
    hold.update(None)
    assert hold_file(root).exists()


def test_a_leftover_hold_is_replaced_with_a_video_app_in_front(tmp_path, clock):
    root = couchside(tmp_path)
    hold_file(root).write_text('{"until": 1800000100, "reason": "flimmer"}')
    stale = hold_file(root).with_name("sendspin.hold.tmp")
    stale.write_text("half")
    stale.chmod(0o644)  # a temporary file left by a crash
    hold = SpeakerHold(root=root, clock=clock)
    hold.update("vacuumtube")
    assert content(root) == {"until": 1_800_000_060, "reason": "vacuumtube"}
    assert stat.S_IMODE(hold_file(root).stat().st_mode) == 0o600
    hold.update(None)
    assert not hold_file(root).exists()


def test_shutdown_removes_the_hold_this_bridge_wrote(hold):
    hold.update("stremio")
    hold.release()
    assert not hold_file(hold.directory.parents[2]).exists()
    assert hold.state() == {"held": False, "reason": None}
    assert hold.placing("stremio") is True


def test_shutdown_leaves_a_file_this_bridge_never_wrote(tmp_path, clock):
    root = couchside(tmp_path)
    hold_file(root).write_text("{}")
    SpeakerHold(root=root, clock=clock).release()
    assert hold_file(root).exists()


def test_without_couchside_s_directory_nothing_is_written(tmp_path, clock):
    hold = SpeakerHold(root=tmp_path / "app", clock=clock)
    assert hold.update("stremio") is False
    assert hold.state() == {"held": False, "reason": None}
    assert not (tmp_path / "app").exists()  # Couchside's directories are never created
    assert hold.update(None) is False
    hold.release()
    assert not (tmp_path / "app").exists()


def test_a_failing_write_is_logged_once_per_streak_and_never_raises(hold, clock, caplog):
    path = hold_file(hold.directory.parents[2])
    path.mkdir()  # something Couchside's directory cannot have replaced
    (path / "blocker").write_text("")
    with caplog.at_level(logging.INFO, logger="bigscreen_bridge.speaker_hold"):
        assert hold.update("stremio") is False
        clock.now = START + 30
        assert hold.update("stremio") is False
        assert hold.update("stremio") is False
        assert [r.levelname for r in caplog.records] == ["WARNING"]
        assert caplog.messages[0].startswith("Could not write Couchside's speaker hold: ")
        assert not path.with_name("sendspin.hold.tmp").exists()  # cleaned up
        assert hold.state() == {"held": False, "reason": None}
        (path / "blocker").unlink()
        path.rmdir()
        assert hold.update("stremio") is True  # the next refresh succeeds
        assert content(hold.directory.parents[2])["reason"] == "stremio"
        path.unlink()
        path.mkdir()
        (path / "blocker").write_text("")
        clock.now = START + 60
        hold.update("stremio")  # a renewal fails: a new streak, logged again
    assert [r.levelname for r in caplog.records] == ["WARNING", "INFO", "WARNING"]
    assert hold.state() == {"held": True, "reason": "stremio"}  # the last file written still stands


def test_a_failing_delete_is_logged_once_per_streak_and_retried(hold, caplog):
    path = hold_file(hold.directory.parents[2])
    hold.update("stremio")
    path.unlink()
    path.mkdir()  # a file that cannot be unlinked
    (path / "blocker").write_text("")
    with caplog.at_level(logging.WARNING, logger="bigscreen_bridge.speaker_hold"):
        assert hold.update(None) is False  # the file, and so the hold, is still there
        assert hold.update(None) is False
        hold.release()
    assert caplog.messages == [caplog.messages[0]]
    assert caplog.messages[0].startswith("Could not delete Couchside's speaker hold: ")
    assert hold.state() == {"held": True, "reason": "stremio"}
    (path / "blocker").unlink()
    path.rmdir()
    assert hold.update(None) is True
    assert hold.state() == {"held": False, "reason": None}
    assert not hold.failing


def test_the_default_root_is_couchside_s_flatpak_home():
    hold = SpeakerHold()
    assert str(hold.path).endswith(
        ".var/app/io.github.shreyasajj.Couchside/.local/state/couchside/sendspin.hold"
    )


# -- the bridge ------------------------------------------------------------------------------

SENDSPIN = {"id": "mpris::1.41", "app": "couchside", "state": "playing", "role": "music_assistant"}
STREMIO = {"id": "live", "desktop": "io.github.shreyasajj.StremioTV", "active": True}


class Registry:
    def __init__(self, error=None):
        self.paused, self.error = [], error

    async def pause_music(self, key):
        self.paused.append(key)
        if self.error:
            raise self.error
        return {"changed": True}


def wire(b, tmp_path, music="playing", error=None):
    b.speaker_hold = SpeakerHold(root=couchside(tmp_path), clock=Clock())
    registry = Registry(error)
    b.sessions = SimpleNamespace(
        players={SENDSPIN["id"]: {**SENDSPIN, "state": music}},
        receipts={},
        listing=list,
        lock=asyncio.Lock(),
        mpris=registry,
    )
    return registry


async def test_without_the_module_nothing_is_held(bridge):
    b, _ = bridge
    assert b.speaker_hold is None
    assert await b.check_speaker_hold() is False
    assert "speaker_hold" not in b.snapshot()


async def test_music_is_paused_when_the_hold_is_first_placed_only(bridge, tmp_path, caplog):
    b, _ = bridge
    registry = wire(b, tmp_path)
    assert await b.check_speaker_hold() is False  # the home screen: nothing to do
    assert b.snapshot()["speaker_hold"] == {"held": False, "reason": None}
    b.wm.windows = [STREMIO]
    with caplog.at_level(logging.INFO, logger="bigscreen_bridge.server"):
        assert await b.check_speaker_hold() is True
    assert registry.paused == [SENDSPIN["id"]]
    assert "Paused Sendspin because stremio came to the front" in caplog.messages
    assert b.snapshot()["speaker_hold"] == {"held": True, "reason": "stremio"}
    assert b.snapshot()["active_app"] == "stremio"
    assert await b.check_speaker_hold() is False  # still held: music resumed by hand stays
    assert registry.paused == [SENDSPIN["id"]]
    b.wm.windows = []
    assert await b.check_speaker_hold() is True  # released, and nothing is resumed
    assert registry.paused == [SENDSPIN["id"]]
    assert b.snapshot()["speaker_hold"] == {"held": False, "reason": None}
    b.wm.windows = [STREMIO]
    assert await b.check_speaker_hold() is True
    assert registry.paused == [SENDSPIN["id"]] * 2  # a new placement


@pytest.mark.parametrize("music", ["paused", "idle"])
async def test_music_that_is_not_playing_is_left_alone(bridge, tmp_path, music):
    b, _ = bridge
    registry = wire(b, tmp_path, music=music)
    b.wm.windows = [STREMIO]
    assert await b.check_speaker_hold() is True
    assert registry.paused == []
    assert b.snapshot()["speaker_hold"]["held"] is True


async def test_without_sendspin_s_player_the_hold_is_still_placed(bridge, tmp_path):
    b, _ = bridge
    registry = wire(b, tmp_path)
    b.sessions.players = {}
    b.wm.windows = [STREMIO]
    assert await b.check_speaker_hold() is True
    assert registry.paused == []
    assert b.speaker_hold.held


@pytest.mark.parametrize(
    ("error", "code"),
    [(BridgeError("unsupported", "no pause"), "unsupported"), (RuntimeError(), "RuntimeError")],
)
async def test_a_failed_pause_does_not_block_the_hold(bridge, tmp_path, caplog, error, code):
    b, _ = bridge
    registry = wire(b, tmp_path, error=error)
    b.wm.windows = [STREMIO]
    with caplog.at_level(logging.WARNING, logger="bigscreen_bridge.server"):
        assert await b.check_speaker_hold() is True
    assert registry.paused == [SENDSPIN["id"]]
    assert caplog.messages == [f"Could not pause the music for stremio: {code}"]
    assert content(tmp_path / "app")["reason"] == "stremio"


def test_the_file_is_private_even_with_a_loose_umask(hold):
    old = os.umask(0)
    try:
        hold.update("stremio")
    finally:
        os.umask(old)
    assert stat.S_IMODE(hold_file(hold.directory.parents[2]).stat().st_mode) == 0o600
