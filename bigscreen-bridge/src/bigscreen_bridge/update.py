"""`bigscreen-bridge-update`: install a newer GitHub release, never during playback.

Run daily by `bigscreen-bridge-update.timer`. Stable releases only, unless
`config.json` has `"update": {"channel": "prerelease"}`; `"auto": false` only
reports. Before installing it reads the bridge's `Status()` on the session bus and
waits while anything is playing (every 10 minutes, for up to 4 hours). After the
install restarts the bridge it waits for `/health`; if that never comes it points
`venv` back at the previous version and restarts again. Stdlib only, apart from
dbus-next, which the bridge already depends on. The token is never read or logged.

Manual updates use this same updater. `update-request.json` in the install root, written
by the bridge's `update_install` command or by `bigscreen-bridge update` just before they
start `bigscreen-bridge-update.service`, makes the next run (or a run waiting for playback)
install at once, even with `"auto": false` and even a release that failed before. Every
run records what it found and did in `update-status.json`, which the bridge reports.
"""

import argparse
import asyncio
import contextlib
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = "Plasma-Bigscreen-Suite/bigscreen-bridge"
RELEASES = f"https://api.github.com/repos/{REPO}/releases?per_page=30"
WAIT_SECONDS = 600
MAX_WAITS = 24  # 24 x 10 minutes = 4 hours
HEALTH_SECONDS = 60
ROOT = Path.home() / ".local/share/bigscreen-bridge"
UNIT = "bigscreen-bridge-update.service"
STATUS_FILE = "update-status.json"  # what the last check and the last update found
REQUEST_FILE = "update-request.json"  # a manual "update now", consumed by the next run
REQUEST_FRESH = 600  # seconds a manual request stays valid
REQUEST_POLL = 5  # seconds between looks for a manual request while waiting for playback
VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)(?:rc(\d+))?")


class UpdateError(Exception):
    pass


def parse_version(text):
    """`0.3.1` -> (0, 3, 1, 1, 0); `0.3.1rc2` -> (0, 3, 1, 0, 2): a pre-release sorts before its final."""
    match = VERSION.fullmatch(text or "")
    if not match:
        return None
    major, minor, patch, rc = match.groups()
    return int(major), int(minor), int(patch), 0 if rc else 1, int(rc or 0)


def pick_release(releases, channel, installed):
    """The newest published release on the channel that is newer than `installed`."""
    current = parse_version(installed) or (-1,)
    best = None
    for release in releases:
        version = parse_version(release.get("tag_name"))
        if (
            version is None
            or release.get("draft")
            or (release.get("prerelease") and channel != "prerelease")
            or version <= current
        ):
            continue
        if best is None or version > best[0]:
            best = (version, release)
    return best and best[1]


def verify_and_extract(archive, sums, name, dest):
    """Check `archive` against its `SHA256SUMS` line, then unpack it (without its top directory) to `dest`."""
    wanted = next(
        (
            line.split()[0]
            for line in sums.splitlines()
            if len(line.split()) == 2 and line.split()[1].lstrip("*") == name
        ),
        None,
    )
    actual = hashlib.sha256(Path(archive).read_bytes()).hexdigest()
    if wanted is None or wanted.lower() != actual:
        raise UpdateError(f"Checksum mismatch for {name}")
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(dir=dest.parent, prefix=".unpack-"))
    try:
        with tarfile.open(archive) as tar:
            for member in tar.getmembers():
                parts = Path(member.name).parts
                if (
                    member.name.startswith("/")
                    or ".." in parts
                    or not (member.isfile() or member.isdir())
                    or len(parts) < 1
                ):
                    raise UpdateError(f"Refusing unsafe archive member in {name}")
                member.name = str(Path(*parts[1:])) if len(parts) > 1 else "."
            tar.extractall(staging, filter="data")
        if dest.exists():
            shutil.rmtree(dest)
        staging.rename(dest)
    except (tarfile.TarError, OSError) as exc:
        raise UpdateError(f"Could not unpack {name}: {type(exc).__name__}") from exc
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        if dest.parent.exists() and not any(dest.parent.iterdir()):
            dest.parent.rmdir()
    return dest


def is_playing(status):
    snapshot = status.get("snapshot") or {}
    return any(
        entry.get("state") == "playing"
        for entry in (snapshot.get("apps") or []) + (snapshot.get("sessions") or [])
    )


def _settings(config_path):
    try:
        update = json.loads(Path(config_path).read_text()).get("update") or {}
    except (OSError, ValueError):
        update = {}
    return {
        "channel": "prerelease" if update.get("channel") == "prerelease" else "stable",
        "auto": update.get("auto", True) is not False,
    }


def release_url(release):
    """The release's page on GitHub, from the release list or built from its tag."""
    url = release.get("html_url")
    if isinstance(url, str) and url.startswith("https://github.com/"):
        return url
    return f"https://github.com/{REPO}/releases/tag/{release['tag_name']}"


def read_json(path):
    """A JSON object from `path`, or {} when it is missing, unreadable or not an object."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_private(path, data):
    """Replace `path` with `data` as JSON, readable by this user only."""
    path = Path(path)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(data, stream)
    os.replace(temporary, path)


def record(root, **fields):
    """Merge `fields` into `update-status.json`. Losing a record never stops an update."""
    path = Path(root) / STATUS_FILE
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_private(path, {**read_json(path), **fields})


def write_request(root, clock=time.time):
    """Ask the next updater run (or the one waiting for playback) to install at once."""
    Path(root).mkdir(parents=True, exist_ok=True)
    _write_private(Path(root) / REQUEST_FILE, {"at": clock()})


def take_request(root, clock=time.time):
    """Consume a manual request: True when one was there and is recent; a stale one is dropped."""
    path = Path(root) / REQUEST_FILE
    if not path.exists():
        return False
    at = read_json(path).get("at")
    with contextlib.suppress(OSError):
        path.unlink()
    return isinstance(at, (int, float)) and 0 <= clock() - at <= REQUEST_FRESH


def make_wait(root, clock=time.time, nap=time.sleep):
    """The wait between playback checks: `seconds`, or less when a manual request arrives (True)."""

    def wait(seconds):
        deadline = clock() + seconds
        while clock() < deadline:
            nap(min(REQUEST_POLL, max(0, deadline - clock())))
            if take_request(root, clock):
                return True
        return False

    return wait


def _relink(root, target):
    link = Path(root) / "venv"
    temporary = link.with_name(".venv-rollback")
    if temporary.is_symlink():
        temporary.unlink()
    temporary.symlink_to(target)
    os.replace(temporary, link)


def run(
    config_path,
    *,
    installed,
    root,
    fetch,
    read_status,
    install,
    health,
    restart,
    sleep,
    log,
    check=False,
    now=False,
    manual=False,
    clock=time.time,
):
    """One updater run. `manual`: asked for by a person, so install at once, even with automatic
    updates off and even a release that failed before. `sleep` may return True to say a manual
    request arrived while waiting for playback."""
    settings = _settings(config_path)

    def finish(outcome, version, message):
        log(message)
        last = {"outcome": outcome, "version": version, "from": installed, "message": message, "at": clock()}
        record(root, phase="idle", target=None, since=clock(), last=last)

    record(root, phase="checking", target=None, since=clock(), channel=settings["channel"])
    try:
        releases = fetch()
    except UpdateError as exc:
        log(f"Update check failed: {exc}")
        record(root, phase="idle", since=clock(), checked_at=clock(), check_error=str(exc))
        return 0
    newest = pick_release(releases, settings["channel"], None)
    record(
        root,
        checked_at=clock(),
        check_error=None,
        latest=newest["tag_name"].lstrip("v") if newest else None,
        release_url=release_url(newest) if newest else None,
    )
    release = pick_release(releases, settings["channel"], installed)
    if release is None:
        log(f"Up to date ({installed}, {settings['channel']} channel)")
        record(root, phase="idle", since=clock())
        return 0
    version = release["tag_name"].lstrip("v")
    state = Path(root) / "update-state.json"
    try:
        failed = json.loads(state.read_text()).get("failed")
    except (OSError, ValueError, AttributeError):
        failed = None
    if failed == version and not manual:
        finish("skipped", version, f"Skipping {version}: it failed before; waiting for a newer release")
        return 0
    if check or not (settings["auto"] or manual):
        reason = "check only" if check else "automatic updates are off"
        log(f"Update available: {installed} -> {version} ({reason})")
        record(root, phase="idle", since=clock())
        return 0
    if not (now or manual):
        for attempt in range(MAX_WAITS + 1):
            try:
                playing = is_playing(read_status())
            except Exception:  # no bridge on the bus: nothing to interrupt
                playing = False
            if not playing:
                break
            if attempt == MAX_WAITS:
                hours = MAX_WAITS * WAIT_SECONDS // 3600
                finish("postponed", version, f"Update {version} postponed: still playing after {hours} hours")
                return 0
            record(root, phase="waiting", target=version, since=clock())
            if sleep(WAIT_SECONDS):
                log(f"Update {version} asked for by hand; not waiting for playback to stop")
                break
    record(root, phase="installing", target=version, since=clock())
    link = Path(root) / "venv"
    previous = os.readlink(link) if link.is_symlink() else None
    try:
        install(release)
        if health():
            state.unlink(missing_ok=True)
            finish("updated", version, f"Updated {installed} -> {version}")
            return 0
        problem = "the bridge did not become healthy"
    except UpdateError as exc:
        problem = str(exc)
    except Exception as exc:  # anything else after the install has begun must still roll back
        problem = f"unexpected {type(exc).__name__}"
    with contextlib.suppress(OSError):
        state.write_text(json.dumps({"failed": version}))
    if previous and (not link.is_symlink() or os.readlink(link) != previous):
        _relink(root, previous)
        restart()
        finish("rolled_back", version, f"Update to {version} failed ({problem}); rolled back to {installed}")
    else:
        finish("failed", version, f"Update to {version} failed ({problem}); nothing was changed")
    return 1


# -- the real side effects ---------------------------------------------------------


def _get(url, accept="application/vnd.github+json"):
    request = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "bigscreen-bridge-update"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            raise UpdateError("GitHub rate limit reached; trying again next time") from exc
        raise UpdateError(f"GitHub answered HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpdateError(f"GitHub unreachable ({type(exc).__name__})") from exc


def fetch_releases():
    try:
        releases = json.loads(_get(RELEASES))
    except ValueError as exc:
        raise UpdateError("Unreadable release list") from exc
    return releases if isinstance(releases, list) else []


def read_status():
    from dbus_next import BusType
    from dbus_next.aio import MessageBus

    async def call():
        bus = await MessageBus(bus_type=BusType.SESSION).connect()
        try:
            node = await bus.introspect("org.bigscreen.Bridge", "/org/bigscreen/Bridge")
            proxy = bus.get_proxy_object("org.bigscreen.Bridge", "/org/bigscreen/Bridge", node)
            return json.loads(await proxy.get_interface("org.bigscreen.Bridge.Status").call_status())
        finally:
            bus.disconnect()

    return asyncio.run(asyncio.wait_for(call(), 10))


def make_install(root):
    def install(release):
        version = release["tag_name"].lstrip("v")
        assets = {a.get("name"): a.get("browser_download_url") for a in release.get("assets", [])}
        name = f"bigscreen-bridge-{version}.tar.gz"
        if name not in assets or "SHA256SUMS" not in assets:
            raise UpdateError(f"Release {version} has no {name} or SHA256SUMS")
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / name
            archive.write_bytes(_get(assets[name], "application/octet-stream"))
            sums = _get(assets["SHA256SUMS"], "application/octet-stream").decode()
            source = verify_and_extract(archive, sums, name, Path(root) / "releases" / version)
        result = subprocess.run(["sh", "scripts/install-tv.sh"], cwd=source, check=False)
        if result.returncode:
            raise UpdateError(f"install-tv.sh exited with {result.returncode}")

    return install


def health_url(config_path):
    """Where the bridge answers: its configured host, or loopback when it listens on every address."""
    try:
        config = json.loads(Path(config_path).read_text())
        host, port = config.get("host") or "0.0.0.0", int(config.get("port", 8765))
    except (OSError, ValueError, AttributeError):
        host, port = "0.0.0.0", 8765
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    return f"http://{f'[{host}]' if ':' in host else host}:{port}/health"


def make_health(config_path):
    def health():
        url = health_url(config_path)
        deadline = time.monotonic() + HEALTH_SECONDS
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(url, timeout=3) as response:
                    body = json.loads(response.read())
                    if isinstance(body, dict) and body.get("ok"):
                        return True
            except Exception:  # not up yet, or an odd reply: keep waiting until the deadline
                pass
            time.sleep(2)
        return False

    return health


def restart():
    subprocess.run(["systemctl", "--user", "restart", "bigscreen-bridge.service"], check=False)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="bigscreen-bridge-update", description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=Path.home() / ".config/bigscreen-bridge/config.json")
    parser.add_argument("--check", action="store_true", help="report what would happen; change nothing")
    parser.add_argument("--now", action="store_true", help="do not wait for playback to stop")
    args = parser.parse_args(argv)
    manual = not args.check and take_request(ROOT)
    try:
        installed = importlib.metadata.version("bigscreen-bridge")
    except importlib.metadata.PackageNotFoundError:
        installed = "unknown"
    return run(
        args.config,
        installed=installed,
        root=ROOT,
        fetch=fetch_releases,
        read_status=read_status,
        install=make_install(ROOT),
        health=make_health(args.config),
        restart=restart,
        sleep=make_wait(ROOT),
        log=lambda line: print(line, flush=True),
        check=args.check,
        now=args.now,
        manual=manual,
    )


if __name__ == "__main__":
    raise SystemExit(main())
