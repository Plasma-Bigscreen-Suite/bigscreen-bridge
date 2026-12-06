"""Updating by hand: `update_check` and `update_install` against a GitHub-shaped release server on
loopback and a stand-in for systemd, the updater's request and record files, and the bridge's
WebSocket, session-bus and MQTT paths."""

import asyncio
import json
import os
import stat
from collections import OrderedDict
from types import SimpleNamespace

import pytest
from bigscreen_bridge import update, update_control
from bigscreen_bridge.adapters import APPS, BridgeError
from bigscreen_bridge.update_control import Updates
from update_fakes import Server, Systemd

AUTH = {"Authorization": "Bearer " + "a" * 48}


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def github(monkeypatch):
    server = Server(monkeypatch, "0.4.1", "0.5.0", "0.5.1rc1")
    yield server
    server.close()


@pytest.fixture
def updates(tmp_path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"update": {"channel": "stable", "auto": True}}))
    systemd, clock = Systemd(), Clock()
    made = Updates(config, root=tmp_path / "share", installed="0.4.1", run=systemd, clock=clock)
    return SimpleNamespace(updates=made, systemd=systemd, clock=clock, root=tmp_path / "share", config=config)


def status(root):
    return json.loads((root / update.STATUS_FILE).read_text())


async def test_a_check_caches_the_newest_release_and_is_rate_limited(updates, github):
    u = updates.updates
    state = await u.check()
    assert state["latest"] == "0.5.0" and state["available"] is True and github.asked == 1
    assert state["release_url"].endswith("/releases/tag/v0.5.0")
    assert state["checked_at"] == "2027-01-15T08:00:00.000Z" and state["check_error"] is None
    recorded = status(updates.root)
    assert recorded["latest"] == "0.5.0" and recorded["checked_at"] == updates.clock.now
    assert stat.S_IMODE(os.stat(updates.root / update.STATUS_FILE).st_mode) == 0o600
    # Reading the state never asks GitHub, and a check within a minute answers from the cache.
    for _ in range(3):
        u.state()
    updates.clock.now += 59
    await u.check()
    assert github.asked == 1
    updates.clock.now += 1
    await u.check()
    assert github.asked == 2
    assert not u.due()
    updates.clock.now += update_control.CHECK_EVERY
    assert u.due()


async def test_the_prerelease_channel_sees_release_candidates(updates, github):
    updates.config.write_text(json.dumps({"update": {"channel": "prerelease"}}))
    state = await updates.updates.check()
    assert state["latest"] == "0.5.1rc1" and state["channel"] == "prerelease"


async def test_a_failed_check_is_reported_and_recorded(updates, caplog):
    u = updates.updates
    with pytest.raises(BridgeError, match=r"Could not check for updates: GitHub unreachable") as caught:
        await u.check()
    assert caught.value.code == "unavailable"
    assert u.state()["check_error"].startswith("GitHub unreachable")
    assert "Update check failed: GitHub unreachable" in caplog.text
    # Within the cooldown the same failure is given again without asking.
    with pytest.raises(BridgeError, match="GitHub unreachable"):
        await u.check()
    # The bridge's own check only records it.
    updates.clock.now += update_control.CHECK_EVERY
    assert u.due()
    await u.background_check()
    assert u.state()["check_error"].startswith("GitHub unreachable")


async def test_update_now_starts_the_updater_through_systemd(updates, github):
    u, systemd = updates.updates, updates.systemd
    result = await u.install(playing=False)
    assert result == {"started": True, "installed": "0.4.1", "version": "0.5.0", "interrupts_playback": False}
    assert systemd.calls[-1] == ("start", "--no-block", "bigscreen-bridge-update.service")
    request = updates.root / update.REQUEST_FILE
    assert json.loads(request.read_text()) == {"at": updates.clock.now}
    assert stat.S_IMODE(request.stat().st_mode) == 0o600
    assert u.state()["running"] is True and u.state()["phase"] == "starting"
    # systemd starts the unit; the updater says what it does.
    systemd.active = True
    update.record(updates.root, phase="installing", target="0.5.0")
    await u.refresh()
    assert (u.state()["phase"], u.state()["target"]) == ("installing", "0.5.0")
    with pytest.raises(BridgeError, match="already running") as caught:
        await u.install(playing=False)
    assert caught.value.code == "busy"
    # Done: the unit stops and its record says how it went.
    systemd.active = False
    last = {"outcome": "updated", "version": "0.5.0", "from": "0.4.1", "message": "Updated", "at": 1.0}
    update.record(updates.root, phase="idle", last=last)
    await u.refresh()
    state = u.state()
    assert state["running"] is False and state["last_result"]["outcome"] == "updated"
    calls = len(systemd.calls)
    await u.refresh()
    assert len(systemd.calls) == calls, "systemd is asked only while an update may be running"


async def test_systemd_that_never_starts_the_unit_stops_counting_as_running(updates, github):
    u = updates.updates
    await u.install(playing=False)
    updates.clock.now += update_control.STARTING
    await u.refresh()
    assert u.state()["running"] is False and u.started_at is None


async def test_playback_needs_the_explicit_flag(updates, github):
    u = updates.updates
    with pytest.raises(BridgeError, match="Something is playing") as caught:
        await u.install(playing=True)
    assert caught.value.code == "playing"
    assert not (updates.root / update.REQUEST_FILE).exists() and updates.systemd.calls == []
    result = await u.install(playing=True, even_if_playing=True)
    assert result["started"] is True and result["interrupts_playback"] is True


async def test_nothing_newer_means_nothing_is_started(updates, monkeypatch):
    server = Server(monkeypatch, "0.4.0", "0.4.1")
    try:
        with pytest.raises(BridgeError, match=r"0\.4\.1 is up to date") as caught:
            await updates.updates.install(playing=False)
    finally:
        server.close()
    assert caught.value.code == "up_to_date" and updates.systemd.calls == []


async def test_a_recent_check_is_trusted_and_an_old_one_is_repeated(updates, github):
    u = updates.updates
    await u.check()
    updates.clock.now += update_control.INSTALL_FRESH - 1
    await u.install(playing=False)
    assert github.asked == 1
    updates.systemd.active = False
    u.started_at = None
    updates.clock.now += update_control.INSTALL_FRESH
    await u.install(playing=False)
    assert github.asked == 2


async def test_a_run_waiting_for_playback_is_told_to_go_ahead(updates, github):
    """The nightly run that waits for playback to stop takes the request within seconds."""
    u, systemd = updates.updates, updates.systemd
    systemd.active = True
    update.record(updates.root, phase="waiting", target="0.5.0")
    result = await u.install(playing=True, even_if_playing=True)
    assert result["version"] == "0.5.0" and github.asked == 0
    assert (updates.root / update.REQUEST_FILE).exists() and u.started_at is None
    assert update.take_request(updates.root, updates.clock) is True


async def test_systemd_refusing_leaves_no_request_behind(updates, github):
    updates.systemd.start_code = 5
    with pytest.raises(BridgeError, match="systemd could not start") as caught:
        await updates.updates.install(playing=False)
    assert caught.value.code == "unavailable"
    assert not (updates.root / update.REQUEST_FILE).exists()


async def test_an_unwritable_install_root_is_reported(updates, github):
    await updates.updates.check()
    (updates.root / update.REQUEST_FILE).mkdir()  # cannot be replaced by a file
    with pytest.raises(BridgeError, match="Could not ask the updater") as caught:
        await updates.updates.install(playing=False)
    assert caught.value.code == "unavailable" and updates.systemd.calls == []


# --- through the bridge -----------------------------------------------------------------------


def playing_stremio(b):
    b.stremio = SimpleNamespace(
        enabled=True,
        content_types=["movie"],
        state={"ready": True, "capabilities": [], "media": {"state": "playing"}},
    )
    b.wm.windows = [{"id": "s", "desktop": APPS[1].flatpak, "active": True}]


async def test_the_websocket_commands(bridge, updates, github):
    b, client = bridge
    b.updates = updates.updates
    ws = await client.ws_connect("/ws", headers=AUTH)
    first = await ws.receive_json()
    assert first["update"]["installed"] == "0.4.1" and first["update"]["available"] is None

    async def ask(request):
        await ws.send_json(request)
        while True:
            message = await ws.receive_json()
            if message.get("type") == "result":
                return message

    reply = await ask({"id": "c", "command": "update_check"})
    assert reply["ok"] and reply["result"]["latest"] == "0.5.0"
    playing_stremio(b)
    reply = await ask({"id": "i1", "command": "update_install"})
    assert reply["error"]["code"] == "playing"
    reply = await ask({"id": "i2", "command": "update_install", "even_if_playing": "yes"})
    assert reply["error"] == {"code": "invalid_request", "message": "even_if_playing must be boolean"}
    reply = await ask({"id": "i3", "command": "update_install", "version": "9.9.9"})
    assert reply["error"]["code"] == "invalid_request"
    reply = await ask({"id": "c2", "command": "update_check", "even_if_playing": True})
    assert reply["error"]["code"] == "invalid_request"
    assert updates.systemd.calls == []
    reply = await ask({"id": "i4", "command": "update_install", "even_if_playing": True})
    assert reply["ok"] and reply["result"]["interrupts_playback"] is True
    state = await ask({"id": "s", "command": "get_state"})
    assert state["result"]["update"]["running"] is True
    commands = [entry["command"] for entry in b.diagnostics.commands]
    assert "update_check" in commands and "update_install" in commands
    await ws.close()


async def test_a_bridge_without_the_updater_refuses(bridge):
    b, _ = bridge
    assert "update" not in b.snapshot()
    with pytest.raises(BridgeError, match="Updates are unavailable") as caught:
        await b.execute({"id": "u", "command": "update_check"})
    assert caught.value.code == "unsupported"


async def test_mqtt_cannot_update(bridge, updates):
    b, _ = bridge
    b.updates = updates.updates
    for command in ("update_check", "update_install"):
        reply = await b.handle(json.dumps({"id": command, "command": command}), OrderedDict(), "mqtt")
        assert reply["error"] == {"code": "unsupported", "message": "Updates are not available over MQTT"}
    assert updates.systemd.calls == []


async def test_the_session_bus_gets_the_components_codes(bridge, updates, github):
    b, _ = bridge
    b.updates = updates.updates
    playing_stremio(b)
    reply = json.loads(await b.local(json.dumps({"id": "l1", "command": "update_install"})))
    assert reply["error"]["code"] == "busy" and "even_if_playing" in reply["error"]["message"]
    reply = json.loads(await b.local(json.dumps({"id": "l2", "command": "update_check"})))
    assert reply["ok"] and reply["result"]["available"] is True
    reply = json.loads(
        await b.local(json.dumps({"id": "l3", "command": "update_install", "even_if_playing": True}))
    )
    assert reply == {
        "id": "l3",
        "ok": True,
        "result": {"started": True, "installed": "0.4.1", "version": "0.5.0", "interrupts_playback": True},
    }


async def test_update_now_end_to_end_with_the_real_updater(bridge, updates, github, tmp_path):
    """The command, the request file, the updater run that systemd would start, and the
    outcome read back by the bridge (as the restarted bridge reads it)."""
    b, _ = bridge
    b.updates = updates.updates
    installed = []

    def updater():
        updates.systemd.active = True
        update.run(
            updates.config,
            installed="0.4.1",
            root=updates.root,
            fetch=update.fetch_releases,
            read_status=lambda: pytest.fail("a manual update does not wait for playback"),
            install=lambda release: installed.append(release["tag_name"]),
            health=lambda: True,
            restart=lambda: pytest.fail("healthy"),
            sleep=lambda _: pytest.fail("no waiting"),
            log=lambda line: None,
            manual=update.take_request(updates.root, updates.clock),
            clock=updates.clock,
        )
        updates.systemd.active = False

    # Automatic updates are off: a manual update still installs.
    updates.config.write_text(json.dumps({"update": {"auto": False}}))
    updates.systemd.on_start = updater
    playing_stremio(b)
    result = await b.execute({"id": "u", "command": "update_install", "even_if_playing": True})
    assert result["version"] == "0.5.0" and installed == ["v0.5.0"]
    updates.clock.now += update_control.STARTING
    await b.updates.refresh()
    state = b.snapshot()["update"]
    assert state["running"] is False and state["installed"] == "0.4.1"
    assert state["last_result"]["outcome"] == "updated" and state["last_result"]["version"] == "0.5.0"
    assert not (updates.root / update.REQUEST_FILE).exists()


# --- systemctl itself -------------------------------------------------------------------------

REAL_SYSTEMCTL = update_control.systemctl


async def test_systemctl_is_called_with_an_argument_list(tmp_path, monkeypatch):
    log = tmp_path / "argv"
    script = tmp_path / "systemctl"
    script.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {log}\necho activating\nexit 3\n')
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert await REAL_SYSTEMCTL("is-active", "a unit; rm -rf /") == (3, "activating")
    assert log.read_text().splitlines() == ["--user", "is-active", "a unit; rm -rf /"]


async def test_systemctl_missing_or_hanging(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    assert await REAL_SYSTEMCTL("is-active", "x") == (127, "")
    script = tmp_path / "systemctl"
    script.write_text("#!/bin/sh\nexec /bin/sleep 30\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    real_wait_for = asyncio.wait_for
    monkeypatch.setattr(
        update_control.asyncio, "wait_for", lambda aw, timeout: real_wait_for(aw, min(timeout, 0.2))
    )
    assert await REAL_SYSTEMCTL("start", "x") == (124, "")


def test_the_installed_version_comes_from_the_package(monkeypatch, tmp_path):
    import importlib.metadata

    assert update_control.installed_version() == importlib.metadata.version("bigscreen-bridge")

    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(update_control.importlib.metadata, "version", missing)
    assert update_control.installed_version() == "unknown"
    assert Updates(tmp_path / "config.json", root=tmp_path).state()["installed"] == "unknown"
