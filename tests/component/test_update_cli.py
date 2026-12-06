"""`bigscreen-bridge update [--check]`: the short command for a person at a shell on the TV.

systemd is a stand-in that plays the updater's unit: it starts, writes the updater's record as
the real updater would, and stops."""

import io
import json
import subprocess

import pytest
from bigscreen_bridge import server, update, update_control
from bigscreen_bridge.update_control import cli
from update_fakes import Server


class Unit:
    """`systemctl --user` for bigscreen-bridge-update.service, stepping through `script`.

    `script` is a list of (active, record) steps the unit goes through after `start`, one per
    second of following.
    """

    def __init__(self, root, script=(), start_code=0, active=False):
        self.root, self.script, self.start_code, self.active = root, list(script), start_code, active
        self.calls, self.now = [], 1000.0

    def clock(self):
        return self.now

    def run(self, *args):
        self.calls.append(args)
        if args[0] == "start":
            return self.start_code, ""
        return (0, "activating") if self.active else (3, "inactive")

    def sleep(self, seconds):
        self.now += seconds
        if self.script:
            self.active, fields = self.script.pop(0)
            if fields:
                update.record(self.root, **fields)


def follow(unit, *argv):
    out = io.StringIO()
    code = cli(list(argv), root=unit.root, run=unit.run, sleep=unit.sleep, clock=unit.clock, out=out)
    return code, out.getvalue()


def done(outcome, message, at=1001.0):
    return {"phase": "idle", "last": {"outcome": outcome, "version": "0.5.0", "message": message, "at": at}}


def test_update_starts_the_unit_and_follows_it_to_the_end(tmp_path):
    unit = Unit(
        tmp_path,
        [
            (True, {"phase": "checking"}),
            (True, {"phase": "checking"}),
            (True, {"phase": "installing", "target": "0.5.0"}),
            (False, done("updated", "Updated 0.4.1 -> 0.5.0")),
        ],
    )
    code, out = follow(unit)
    assert code == 0
    assert out.splitlines() == [
        "Started bigscreen-bridge-update.service; following it (Ctrl+C stops following, not the update).",
        "Checking for a newer release…",
        "Installing 0.5.0; the bridge restarts…",
        "Updated 0.4.1 -> 0.5.0",
    ]
    assert ("start", "--no-block", "bigscreen-bridge-update.service") in unit.calls
    assert json.loads((tmp_path / update.REQUEST_FILE).read_text()) == {"at": 1000.0}


def test_a_failed_update_exits_non_zero_with_its_message(tmp_path):
    message = "Update to 0.5.0 failed (install-tv.sh exited with 1); rolled back to 0.4.1"
    unit = Unit(tmp_path, [(True, {"phase": "waiting"}), (False, done("rolled_back", message))])
    code, out = follow(unit)
    assert code == 1 and out.splitlines()[-2:] == ["Waiting for playback to stop…", message]


def test_up_to_date_and_a_failed_check(tmp_path):
    unit = Unit(tmp_path / "a", [(True, None), (False, {"phase": "idle", "checked_at": 1001.0})])
    assert follow(unit) == (0, follow_lines("Up to date"))
    failed = {"phase": "idle", "checked_at": 1001.0, "check_error": "GitHub unreachable (URLError)"}
    unit = Unit(tmp_path / "b", [(True, None), (False, failed)])
    assert follow(unit) == (1, follow_lines("Update check failed: GitHub unreachable (URLError)"))


def follow_lines(*lines):
    started = (
        "Started bigscreen-bridge-update.service; following it (Ctrl+C stops following, not the update)."
    )
    return "\n".join((started, *lines)) + "\n"


def test_an_old_record_is_not_taken_for_this_run(tmp_path):
    update.record(tmp_path, **done("updated", "Updated long ago", at=10.0), checked_at=10.0)
    unit = Unit(tmp_path)  # systemd never runs the unit
    code, out = follow(unit)
    assert code == 1
    assert out.endswith(
        "The updater did not report back; see: journalctl --user -u bigscreen-bridge-update.service\n"
    )
    assert unit.now >= 1010  # it waited ten seconds for the unit to start


def test_an_update_already_running_is_followed(tmp_path):
    unit = Unit(tmp_path, [(False, done("updated", "Updated 0.4.1 -> 0.5.0"))], active=True)
    code, out = follow(unit)
    assert code == 0 and out.startswith("An update is already running; following it.\n")


def test_systemd_refusing(tmp_path):
    unit = Unit(tmp_path, start_code=5)
    code, out = follow(unit)
    assert code == 1 and "systemd could not start bigscreen-bridge-update.service" in out
    assert not (tmp_path / update.REQUEST_FILE).exists()


def test_ctrl_c_stops_following_only(tmp_path):
    unit = Unit(tmp_path, [(True, {"phase": "checking"})])

    def interrupted(seconds):
        Unit.sleep(unit, seconds)
        raise KeyboardInterrupt

    unit.sleep = interrupted
    code, out = follow(unit)
    assert code == 130 and "The update goes on" in out


def test_check_asks_github_and_changes_nothing(tmp_path, monkeypatch, capsys):
    config = tmp_path / "config.json"
    config.write_text("{}")
    server_ = Server(monkeypatch, "0.4.1", "99.0.0")
    try:
        unit = Unit(tmp_path)
        assert follow(unit, "--check", "--config", str(config))[0] == 0
    finally:
        server_.close()
    assert unit.calls == [] and not (tmp_path / update.REQUEST_FILE).exists()
    assert "-> 99.0.0 (check only)" in capsys.readouterr().out


def test_the_bridge_command_hands_update_to_the_cli(monkeypatch):
    seen = []
    monkeypatch.setattr(server, "update_cli", lambda argv: seen.append(argv) or 3)
    with pytest.raises(SystemExit) as exited:
        server.main(["update", "--check"])
    assert exited.value.code == 3 and seen == [["--check"]]


def test_help_names_both(capsys):
    with pytest.raises(SystemExit):
        server.main(["--help"])
    assert "bigscreen-bridge update [--check]" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli(["--help"])
    out = capsys.readouterr().out
    assert out.startswith("usage: bigscreen-bridge update") and "--check" in out


def test_the_real_systemctl_call(tmp_path, monkeypatch):
    log = tmp_path / "argv"
    script = tmp_path / "systemctl"
    script.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {log}\necho inactive\nexit 3\n')
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert update_control._systemctl_sync("is-active", "x") == (3, "inactive")
    assert log.read_text().splitlines() == ["--user", "is-active", "x"]
    monkeypatch.setenv("PATH", str(tmp_path / "none"))
    assert update_control._systemctl_sync("is-active", "x") == (127, "")

    def hang(*args, **kwargs):
        raise subprocess.TimeoutExpired("systemctl", 15)

    monkeypatch.setattr(subprocess, "run", hang)
    assert update_control._systemctl_sync("start", "x") == (127, "")
