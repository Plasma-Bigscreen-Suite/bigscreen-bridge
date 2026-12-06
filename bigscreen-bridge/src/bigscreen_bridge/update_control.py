"""Updating the bridge by hand: the `update` state, `update_check`, `update_install`, and
`bigscreen-bridge update [--check]`.

There is one mechanism, the nightly updater (`update.py`). Nothing here downloads or installs
anything: "update now" writes `update-request.json` and starts `bigscreen-bridge-update.service`
through systemd, because the update restarts the bridge. The request makes the updater install
at once instead of waiting for playback to stop; a run that is already waiting picks it up within
seconds. The updater records what it found and did in `update-status.json`, which this module
reads for the snapshot, so the outcome is there again once the restarted bridge is back.

A check asks GitHub's release list, the updater's own source, with the updater's own code; the
result is cached in the same file, so reading the state never calls GitHub. A check within a
minute of the last one answers from the cache; the bridge checks by itself every six hours.
"""

import argparse
import asyncio
import contextlib
import importlib.metadata
import logging
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from . import update
from .adapters import BridgeError

LOG = logging.getLogger(__name__)
COMMANDS = ("update_check", "update_install")
CHECK_COOLDOWN = 60  # seconds: a check sooner than this after the last answers from the cache
CHECK_EVERY = 6 * 3600  # seconds between the bridge's own checks
INSTALL_FRESH = 600  # seconds: an older cache is checked again before an install starts
STARTING = 30  # seconds the bridge reports "starting" while systemd has not yet started the unit
RUNNING_PHASES = ("starting", "checking", "waiting", "installing")
OUTCOMES = ("updated", "rolled_back", "failed", "postponed", "skipped")


def installed_version():
    try:
        return importlib.metadata.version("bigscreen-bridge")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def iso(seconds):
    """UTC seconds as the bridge's other timestamps are written, or None."""
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
        return None
    return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _text(value, limit=300):
    return value[:limit] if isinstance(value, str) and value else None


def _version(value):
    return value if isinstance(value, str) and update.parse_version(value) else None


def describe(status, installed, settings, active, started_at=None, now=None):
    """The snapshot's `update` object from the updater's record and the unit's state.

    `active`: systemd says the update unit is running. `started_at`: when this bridge asked
    systemd to start it, so the state says "starting" until systemd has done so.
    """
    now = time.time() if now is None else now
    latest = _version(status.get("latest"))
    newest, current = update.parse_version(latest), update.parse_version(installed)
    available = None if newest is None else bool(current is None or newest > current)
    phase = status.get("phase") if status.get("phase") in RUNNING_PHASES else "idle"
    starting = started_at is not None and 0 <= now - started_at < STARTING
    running = bool(active or starting)
    if not running:
        phase = "idle"  # a record left by an updater that was stopped half way
    elif not active or phase == "idle":
        phase = "starting"
    last = status.get("last") if isinstance(status.get("last"), dict) else None
    if last is not None:
        last = {
            "outcome": last.get("outcome") if last.get("outcome") in OUTCOMES else "failed",
            "version": _version(last.get("version")),
            "from": _version(last.get("from")),
            "message": _text(last.get("message")),
            "at": iso(last.get("at")),
        }
    url = status.get("release_url")
    return {
        "installed": installed,
        "latest": latest,
        "available": available,
        "release_url": url
        if latest and isinstance(url, str) and url.startswith("https://github.com/")
        else None,
        "channel": settings["channel"],
        "auto": settings["auto"],
        "checked_at": iso(status.get("checked_at")),
        "check_error": _text(status.get("check_error")),
        "running": running,
        "phase": phase,
        "target": _version(status.get("target")) if running else None,
        "last_result": last,
    }


async def systemctl(*args):
    """`systemctl --user <args>`, as an argument list (never a shell): (exit code, output)."""
    try:
        process = await asyncio.create_subprocess_exec(
            "systemctl",
            "--user",
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return 127, ""
    try:
        out, _ = await asyncio.wait_for(process.communicate(), 15)
    except TimeoutError:
        process.kill()
        await process.wait()
        return 124, ""
    return process.returncode, out.decode(errors="replace").strip()


class Updates:
    """The bridge's side of manual updates. `refresh()` runs with the slow state poll."""

    def __init__(
        self,
        config_path,
        root=None,
        installed=None,
        fetch=None,
        run=None,
        clock=time.time,
    ):
        self.config_path = config_path
        self.root = Path(root) if root is not None else update.ROOT
        self.installed = installed or installed_version()
        self.fetch = fetch or update.fetch_releases
        self.run = run or systemctl
        self.clock = clock
        self.status = {}
        self.active = False
        self.started_at = None
        self.checking = asyncio.Lock()

    @property
    def settings(self):
        return update._settings(self.config_path)

    def state(self):
        return describe(
            self.status, self.installed, self.settings, self.active, self.started_at, self.clock()
        )

    def _read(self):
        self.status = update.read_json(self.root / update.STATUS_FILE)

    async def refresh(self):
        """Re-read the updater's record; ask systemd only while an update may be running."""
        self._read()
        if self.active or self.started_at is not None or self.status.get("phase") in RUNNING_PHASES:
            _, out = await self.run("is-active", update.UNIT)
            self.active = out in ("active", "activating", "reloading")
            if self.active or (self.started_at is not None and self.clock() - self.started_at >= STARTING):
                self.started_at = None

    def due(self):
        """Whether the bridge should check by itself: never checked, or not for six hours."""
        checked = self.status.get("checked_at")
        return not self.checking.locked() and (
            not isinstance(checked, (int, float)) or self.clock() - checked >= CHECK_EVERY
        )

    async def check(self):
        """Ask GitHub for the newest release on the channel, at most once a minute.

        Returns the state; a failed check raises `unavailable` and is recorded as `check_error`.
        """
        async with self.checking:
            self._read()
            checked = self.status.get("checked_at")
            if not isinstance(checked, (int, float)) or self.clock() - checked >= CHECK_COOLDOWN:
                settings = self.settings
                try:
                    releases = await asyncio.to_thread(self.fetch)
                except update.UpdateError as exc:
                    update.record(self.root, checked_at=self.clock(), check_error=str(exc))
                    self._read()
                    LOG.warning("Update check failed: %s", exc)
                    raise BridgeError("unavailable", f"Could not check for updates: {exc}") from exc
                newest = update.pick_release(releases, settings["channel"], None)
                update.record(
                    self.root,
                    checked_at=self.clock(),
                    check_error=None,
                    channel=settings["channel"],
                    latest=newest["tag_name"].lstrip("v") if newest else None,
                    release_url=update.release_url(newest) if newest else None,
                )
                self._read()
            elif self.status.get("check_error"):
                raise BridgeError("unavailable", f"Could not check for updates: {self.status['check_error']}")
        return self.state()

    async def background_check(self):
        """The bridge's own six-hourly check; a failure is only recorded."""
        with contextlib.suppress(BridgeError):
            await self.check()

    async def install(self, playing, even_if_playing=False):
        """Start the updater now. `playing`: something plays and would be interrupted."""
        await self.refresh()
        state = self.state()
        waiting = state["phase"] == "waiting"
        if state["running"] and not waiting:
            raise BridgeError("busy", "An update is already running")
        if waiting:
            target = state["target"]
        else:
            checked = self.status.get("checked_at")
            if not isinstance(checked, (int, float)) or self.clock() - checked >= INSTALL_FRESH:
                state = await self.check()
            if not state["available"]:
                raise BridgeError("up_to_date", f"Bigscreen Bridge {self.installed} is up to date")
            target = state["latest"]
        if playing and not even_if_playing:
            raise BridgeError(
                "playing", "Something is playing; the update would stop it. Send even_if_playing to go ahead"
            )
        try:
            update.write_request(self.root, self.clock)
        except OSError as exc:
            raise BridgeError("unavailable", "Could not ask the updater to install now") from exc
        code, _ = await self.run("start", "--no-block", update.UNIT)
        if code:
            with contextlib.suppress(OSError):
                (self.root / update.REQUEST_FILE).unlink()
            raise BridgeError("unavailable", f"systemd could not start {update.UNIT}")
        if not waiting:
            self.started_at = self.clock()
        LOG.info("Update to %s requested%s", target, " during playback" if playing else "")
        return {
            "started": True,
            "installed": self.installed,
            "version": target,
            "interrupts_playback": playing,
        }


# -- `bigscreen-bridge update [--check]` ---------------------------------------------------------

PHASE_LINES = {
    "checking": "Checking for a newer release…",
    "waiting": "Waiting for playback to stop…",
    "installing": "Installing {target}; the bridge restarts…",
}


def follow(root, run, sleep, clock, out, since):
    """Print the updater's progress until its unit stops; the exit code is its outcome."""
    shown, seen_active, deadline = None, False, clock() + 10
    while True:
        status = update.read_json(Path(root) / update.STATUS_FILE)
        _, state = run("is-active", update.UNIT)
        active = state in ("active", "activating", "reloading")
        seen_active = seen_active or active
        phase = status.get("phase")
        if active and phase in PHASE_LINES and (phase, status.get("target")) != shown:
            shown = (phase, status.get("target"))
            print(PHASE_LINES[phase].format(target=status.get("target")), file=out, flush=True)
        if not active and (seen_active or clock() >= deadline):
            break
        sleep(1)
    last = status.get("last") if isinstance(status.get("last"), dict) else {}
    if isinstance(last.get("at"), (int, float)) and last["at"] >= since:
        print(last.get("message") or last.get("outcome"), file=out)
        return 0 if last.get("outcome") == "updated" else 1
    checked = status.get("checked_at")
    if status.get("check_error") and isinstance(checked, (int, float)) and checked >= since:
        print(f"Update check failed: {status['check_error']}", file=out)
        return 1
    if isinstance(checked, (int, float)) and checked >= since:
        print("Up to date", file=out)
        return 0
    print(f"The updater did not report back; see: journalctl --user -u {update.UNIT}", file=out)
    return 1


def _systemctl_sync(*args):
    import subprocess

    try:
        result = subprocess.run(
            ["systemctl", "--user", *args], capture_output=True, text=True, timeout=15, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""
    return result.returncode, result.stdout.strip()


def cli(argv, root=None, run=_systemctl_sync, sleep=time.sleep, clock=time.time, out=None):
    """`bigscreen-bridge update`: install the newest release now, through the nightly updater."""
    out = out or sys.stdout
    parser = argparse.ArgumentParser(
        prog="bigscreen-bridge update",
        description="Update Bigscreen Bridge now with its own updater (bigscreen-bridge-update.service). "
        "It does not wait for playback to stop.",
    )
    parser.add_argument("--check", action="store_true", help="say what an update would do; change nothing")
    parser.add_argument("--config", type=Path, default=Path.home() / ".config/bigscreen-bridge/config.json")
    args = parser.parse_args(argv)
    root = Path(root) if root is not None else update.ROOT
    if args.check:
        return update.main(["--config", str(args.config), "--check"])
    since = clock()
    _, state = run("is-active", update.UNIT)
    if state in ("active", "activating", "reloading"):
        print("An update is already running; following it.", file=out)
    update.write_request(root, clock)
    code, _ = run("start", "--no-block", update.UNIT)
    if code:
        with contextlib.suppress(OSError):
            (root / update.REQUEST_FILE).unlink()
        print(f"systemd could not start {update.UNIT}; is the bridge installed?", file=out)
        return 1
    print(f"Started {update.UNIT}; following it (Ctrl+C stops following, not the update).", file=out)
    try:
        return follow(root, run, sleep, clock, out, since)
    except KeyboardInterrupt:
        print(f"The update goes on; see: journalctl --user -u {update.UNIT}", file=out)
        return 130
