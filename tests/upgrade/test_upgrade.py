"""An installed bridge updates itself: real releases, virtual environments, pip and session bus.

The bridge is installed with install.sh into a throwaway home and updated by its own updater, from
releases served on loopback; pip fetches what the lock names from PyPI. Stand-ins only for systemd (a
systemctl that restarts the bridge), KWin (kwin_stand_in.py) and the programs of a desktop.

v0.15.3 is the last release with dbus-next, which Python 3.15 cannot import: up to Python 3.14 it runs
and updates itself; on 3.15 its installer stops half way, and this one has to work over what it left.
"""

import contextlib
import functools
import hashlib
import http.server
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
from pathlib import Path

import pytest
from bigscreen_bridge import update
from sandbox import REAL_PROGRAMS

ROOT = Path(__file__).resolve().parents[2]
OLD = "0.15.3"
OLD_SHA256 = "6fb7139ca5349ed47ede7196312c0a4336463ba7162935904e46aa198726bc9a"
OLD_URL = (
    "https://github.com/Plasma-Bigscreen-Suite/bigscreen-bridge/releases/download/"
    f"v{OLD}/bigscreen-bridge-{OLD}.tar.gz"
)
OLD_RUNS = sys.version_info < (3, 15)
# The installed updater, told where the releases are and not to wait a minute for a broken bridge.
UPDATER = """
import sys
from bigscreen_bridge import update
update.RELEASES, update.HEALTH_SECONDS = sys.argv[1], 20
raise SystemExit(update.main(["--now"]))
"""
SYSTEMCTL = """#!/bin/sh
[ "$*" = "--user restart bigscreen-bridge.service" ] || exit 0
if [ -f "$HOME/bridge.pid" ]; then
    pid=$(cat "$HOME/bridge.pid")
    kill "$pid" 2>/dev/null
    for _ in $(seq 100); do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
fi
"$HOME/.local/share/bigscreen-bridge/venv/bin/bigscreen-bridge" \\
    --config "$HOME/.config/bigscreen-bridge/config.json" < /dev/null >> "$HOME/bridge.log" 2>&1 &
echo $! > "$HOME/bridge.pid"
"""


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Television:
    def __init__(self, folder, address):
        self.home, self.served, stubs = folder / "home", folder / "served", folder / "stubs"
        for made in (self.home, self.served / "tags", stubs):
            made.mkdir(parents=True)
        for name in REAL_PROGRAMS:
            (stubs / name).write_text(SYSTEMCTL if name == "systemctl" else "#!/bin/sh\nexit 0\n")
            (stubs / name).chmod(0o755)
        self.env = {
            "HOME": str(self.home),
            "PATH": os.pathsep.join([str(stubs), str(Path(sys.executable).parent), os.environ["PATH"]]),
            "XDG_RUNTIME_DIR": str(folder),
            "DBUS_SESSION_BUS_ADDRESS": address,
            "DBUS_SYSTEM_BUS_ADDRESS": address,
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_CACHE_DIR": str(folder.parent / "pip"),
        }
        self.port = free_port()
        config = self.home / ".config/bigscreen-bridge/config.json"
        config.parent.mkdir(parents=True, mode=0o700)
        nothing = "http://127.0.0.1:9"  # the discard port: never this machine's own LedFx or HyperHDR
        config.write_text(
            json.dumps(
                {
                    "token": "t" * 48, "device_id": "television", "host": "127.0.0.1", "port": self.port,
                    "tls": False, "ledfx_url": nothing, "hyperhdr_url": nothing,
                    "hyperhdr_socket": "127.0.0.1:9",
                    "monitor_path": str(self.home / ".local/share/bigscreen-bridge/monitor.js"),
                }
            )
        )  # fmt: skip
        config.chmod(0o600)
        self.root = self.home / ".local/share/bigscreen-bridge"
        handler = functools.partial(QuietHandler, directory=self.served)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def publish(self, version, archive):
        """Serve `archive` as the only release."""
        name = f"bigscreen-bridge-{version}.tar.gz"
        (self.served / name).write_bytes(archive)
        digest = hashlib.sha256(archive).hexdigest()
        (self.served / f"SHA256SUMS-{version}").write_text(f"{digest}  {name}\n")
        assets = {name: name, "SHA256SUMS": f"SHA256SUMS-{version}"}
        release = {
            "tag_name": f"v{version}", "draft": False, "prerelease": False,
            "assets": [{"name": n, "browser_download_url": f"{self.url}/{f}"} for n, f in assets.items()],
        }  # fmt: skip
        (self.served / "tags" / f"v{version}").write_text(json.dumps(release))
        (self.served / "releases.json").write_text(json.dumps([release]))

    def run(self, *argv):
        done = subprocess.run(
            argv, env=self.env, cwd=self.home, capture_output=True, text=True, timeout=600, check=False
        )
        return done.returncode, done.stdout + done.stderr

    def install(self, version, installer):
        """As a person does it: install.sh, here of the release itself."""
        self.env["BIGSCREEN_RELEASES_API"] = self.url
        return self.run("sh", str(installer), "--version", version)

    def update(self):
        """What the nightly timer runs; its exit code and the outcome it records."""
        python = str(self.root / "venv/bin/python")
        code, output = self.run(python, "-c", UPDATER, f"{self.url}/releases.json")
        last = json.loads((self.root / update.STATUS_FILE).read_text())["last"]
        return code, last["outcome"], output

    def linked(self):
        return os.readlink(self.root / "venv")

    def libraries(self):
        names = "dbus_next", "dbus_fast"
        code = f"import importlib.util as u; print(*(n for n in {names} if u.find_spec(n)))"
        return self.run(str(self.root / "venv/bin/python"), "-c", code)[1].split()

    def pid(self):
        return int((self.home / "bridge.pid").read_text())

    def log(self):
        return (self.home / "bridge.log").read_text()

    def healthy(self, seconds=30):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health", timeout=3) as reply:
                    return json.loads(reply.read())["ok"]
            except OSError:
                time.sleep(0.2)
        return False

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        if (self.home / "bridge.pid").exists():
            with contextlib.suppress(ProcessLookupError):
                os.kill(self.pid(), signal.SIGKILL)


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture
def television(tmp_path, private_bus, monkeypatch):
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", private_bus)  # for update.read_status()
    kwin = subprocess.Popen(
        [sys.executable, str(Path(__file__).with_name("kwin_stand_in.py"))], stdout=subprocess.PIPE, text=True
    )
    assert kwin.stdout.readline() == "ready\n"
    made = Television(tmp_path / "television", private_bus)
    yield made
    made.close()
    kwin.terminate()
    kwin.wait(10)
    kwin.stdout.close()


def old_release():
    """The archive of v0.15.3 as published, checked against the digest above."""
    with urllib.request.urlopen(OLD_URL, timeout=60) as reply:
        archive = reply.read()
    assert hashlib.sha256(archive).hexdigest() == OLD_SHA256
    return archive


def this_release(folder, version, **changes):
    """An archive of the checkout as release `version`; `changes`: file -> function of its text."""
    top = folder / f"build-{version}" / f"bigscreen-bridge-{version}"
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    for name in filter(None, listed.decode().split("\0")):
        if "/screenshots/" not in name and (ROOT / name).is_file():
            (top / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, top / name)
    changes["pyproject.toml"] = lambda text: re.sub(r'(?m)^version = ".*"$', f'version = "{version}"', text)
    for name, change in changes.items():
        text = (top / name).read_text()
        assert change(text) != text, name
        (top / name).write_text(change(text))
    with tarfile.open(folder / f"{version}.tar.gz", "w:gz") as tar:
        tar.add(top, top.name)
    return (folder / f"{version}.tar.gz").read_bytes()


def install_first(tv, folder):
    """A bridge that runs on this Python: the last release with dbus-next where that still runs."""
    if OLD_RUNS:
        tv.publish(OLD, old_release())
        installer = folder / "install.sh"
        with tarfile.open(tv.served / f"bigscreen-bridge-{OLD}.tar.gz") as tar:
            installer.write_bytes(tar.extractfile(f"bigscreen-bridge-{OLD}/install.sh").read())
        code, output = tv.install(OLD, installer)
    else:
        tv.publish("98.0.0", this_release(folder, "98.0.0"))
        code, output = tv.install("98.0.0", ROOT / "install.sh")
    assert code == 0 and tv.healthy(), output


def test_this_release_replaces_the_last_one_with_dbus_next(television, tmp_path):
    tv = television
    tv.publish(OLD, old_release())
    code, output = tv.install(OLD, ROOT / "install.sh")
    before = tv.linked()
    assert tv.libraries() == ["dbus_next"]
    tv.publish("99.0.0", this_release(tmp_path, "99.0.0"))
    if OLD_RUNS:
        assert code == 0 and tv.healthy(), output
        code, outcome, output = tv.update()
        assert (code, outcome) == (0, "updated"), output + tv.log()
    else:
        assert code != 0 and "no_type_check_decorator" in output, output
        code, output = tv.install("99.0.0", ROOT / "install.sh")
        assert code == 0, output
    assert tv.linked() != before and Path(before).is_dir()  # kept, to go back to
    assert tv.libraries() == ["dbus_fast"]
    assert tv.healthy() and update.read_status()["snapshot"]["apps"], tv.log()


def test_a_failed_update_leaves_a_bridge_that_runs(television, tmp_path):
    tv = television
    install_first(tv, tmp_path)
    before, pid, libraries = tv.linked(), tv.pid(), tv.libraries()

    # A download that is not the one in the lock: nothing is replaced, the bridge is not even restarted.
    def other_hashes(lock):
        start = lock.index("dbus-fast==")
        end = lock.index("# via", start)
        hashes = re.sub(r"sha256:[0-9a-f]{64}", "sha256:" + "0" * 64, lock[start:end])
        return lock[:start] + hashes + lock[end:]

    tv.publish("99.0.0", this_release(tmp_path, "99.0.0", **{"requirements-tv.txt": other_hashes}))
    code, outcome, output = tv.update()
    assert (code, outcome) == (1, "failed"), output
    assert "DO NOT MATCH THE HASHES" in output
    assert (tv.linked(), tv.pid(), tv.libraries()) == (before, pid, libraries) and tv.healthy()

    # A bridge this Python cannot load, as with dbus-next on 3.15: the same.
    server = "bigscreen-bridge/src/bigscreen_bridge/server.py"
    unloadable = this_release(tmp_path, "99.0.1", **{server: lambda text: "import dbus_nothing\n" + text})
    tv.publish("99.0.1", unloadable)
    code, outcome, output = tv.update()
    assert (code, outcome) == (1, "failed") and "does not load on this Python" in output, output
    assert (tv.linked(), tv.pid(), tv.libraries()) == (before, pid, libraries) and tv.healthy()

    # A bridge that installs and does not start: the one before it comes back, with its own library.
    def stops(text):
        return text.replace("    config = load_config(config_path)\n", '    raise RuntimeError("drill")\n', 1)

    broken = this_release(tmp_path, "99.0.2", **{server: stops})
    tv.publish("99.0.2", broken)
    code, outcome, output = tv.update()
    assert (code, outcome) == (1, "rolled_back"), output
    assert "RuntimeError: drill" in tv.log()
    assert (tv.linked(), tv.libraries()) == (before, libraries) and tv.pid() != pid
    assert tv.healthy() and update.read_status()["snapshot"]["apps"], tv.log()

    # And the next release that works is taken.
    tv.publish("99.0.3", this_release(tmp_path, "99.0.3"))
    code, outcome, output = tv.update()
    assert (code, outcome) == (0, "updated"), output + tv.log()
    assert tv.libraries() == ["dbus_fast"] and tv.healthy()
