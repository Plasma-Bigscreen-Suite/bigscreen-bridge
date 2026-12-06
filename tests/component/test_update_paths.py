"""The self-updater end to end against stand-ins: a GitHub-shaped release API on loopback,
the bridge's Status() on a private session bus, and the module's command line."""

import asyncio
import hashlib
import http.server
import importlib.metadata
import io
import json
import os
import runpy
import shutil
import subprocess
import sys
import tarfile
import threading

import pytest
from bigscreen_bridge import update
from bigscreen_bridge.status import PATH, StatusInterface

STATUS = {"snapshot": {"apps": [{"id": "stremio", "state": "playing"}], "sessions": []}}


def test_releases_come_from_the_suite_organisation():
    # The repository moved; the old owner only redirects. TVs on an older release still follow
    # that redirect, newer ones ask the new address directly.
    # As the module defines them; tests/conftest.py points RELEASES at nothing for every test.
    fresh = runpy.run_path(update.__file__)
    assert fresh["REPO"] == "Plasma-Bigscreen-Suite/bigscreen-bridge"
    assert fresh["RELEASES"] == (
        "https://api.github.com/repos/Plasma-Bigscreen-Suite/bigscreen-bridge/releases?per_page=30"
    )


# --- a release served like GitHub serves it ----------------------------------------------


class GitHub(http.server.ThreadingHTTPServer):
    """`/releases` and the assets of one release; `/health` for the restarted bridge."""

    def __init__(self, files):
        files_ = files

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = files_.get(self.path)
                self.send_response(200 if body is not None else 404)
                self.end_headers()
                self.wfile.write(body or b"")

            def log_message(self, *args):
                pass

        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, daemon=True).start()


def release(version, script):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        body = script.encode()
        info = tarfile.TarInfo(f"bigscreen-bridge-{version}/scripts/install-tv.sh")
        info.size = len(body)
        tar.addfile(info, io.BytesIO(body))
    name = f"bigscreen-bridge-{version}.tar.gz"
    return name, data.getvalue()


def test_a_tv_updates_from_a_github_style_release(tmp_path, monkeypatch):
    marker = tmp_path / "installed"
    name, archive = release("9.9.9", f"echo ran > {marker}\n")
    files = {
        "/" + name: archive,
        "/SHA256SUMS": f"{hashlib.sha256(archive).hexdigest()}  {name}\n".encode(),
        "/health": b'{"ok": true}',
    }
    github = GitHub(files)
    try:
        files["/releases"] = json.dumps(
            [
                {"tag_name": "v9.9.10rc1", "draft": False, "prerelease": True, "assets": []},
                {
                    "tag_name": "v9.9.9",
                    "draft": False,
                    "prerelease": False,
                    "assets": [
                        {"name": name, "browser_download_url": f"{github.url}/{name}"},
                        {"name": "SHA256SUMS", "browser_download_url": f"{github.url}/SHA256SUMS"},
                    ],
                },
            ]
        ).encode()
        monkeypatch.setattr(update, "RELEASES", github.url + "/releases")
        config = tmp_path / "config.json"
        config.write_text(json.dumps({"host": "127.0.0.1", "port": github.server_address[1]}))
        root, lines = tmp_path / "share", []
        assert (
            update.run(
                config,
                installed="0.3.3",
                root=root,
                fetch=update.fetch_releases,
                read_status=lambda: {"snapshot": {}},
                install=update.make_install(root),
                health=update.make_health(config),
                restart=lambda: pytest.fail("a healthy update needs no second restart"),
                sleep=lambda _: pytest.fail("nothing was playing"),
                log=lines.append,
            )
            == 0
        )
    finally:
        github.shutdown()
        github.server_close()
    assert marker.read_text() == "ran\n"
    assert (root / "releases/9.9.9/scripts/install-tv.sh").exists()
    assert lines == ["Updated 0.3.3 -> 9.9.9"]


def test_a_failure_before_anything_changed_needs_no_rollback(tmp_path):
    restarts, lines = [], []
    config = tmp_path / "config.json"
    config.write_text("{}")

    def install(_release):
        raise update.UpdateError("Release 0.4.0 has no bigscreen-bridge-0.4.0.tar.gz or SHA256SUMS")

    result = update.run(
        config,
        installed="0.3.3",
        root=tmp_path,  # no venv link at all: an install from before releases
        fetch=lambda: [{"tag_name": "v0.4.0", "draft": False, "prerelease": False}],
        read_status=lambda: {},
        install=install,
        health=lambda: pytest.fail("never installed"),
        restart=lambda: restarts.append(1),
        sleep=lambda _: None,
        log=lines.append,
    )
    assert result == 1 and restarts == []
    assert lines == [
        "Update to 0.4.0 failed (Release 0.4.0 has no bigscreen-bridge-0.4.0.tar.gz or "
        "SHA256SUMS); nothing was changed"
    ]
    assert json.loads((tmp_path / "update-state.json").read_text()) == {"failed": "0.4.0"}


@pytest.mark.parametrize("content", [None, "{", "[]", '{"port": "eighty"}'])
def test_health_url_falls_back_to_the_default_port(tmp_path, content):
    config = tmp_path / "config.json"
    if content is not None:
        config.write_text(content)
    assert update.health_url(config) == "http://127.0.0.1:8765/health"


def test_health_keeps_waiting_through_odd_replies(tmp_path, monkeypatch):
    replies = iter([b"<html>starting</html>", b"[]", b'{"ok": true}'])
    github = GitHub({})

    class Odd(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(next(replies))

        def log_message(self, *args):
            pass

    github.RequestHandlerClass = Odd
    naps = []
    monkeypatch.setattr(update.time, "sleep", naps.append)
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"host": "127.0.0.1", "port": github.server_address[1]}))
    try:
        assert update.make_health(config)() is True
    finally:
        github.shutdown()
        github.server_close()
    assert naps == [2, 2]


def test_main_without_installed_metadata_reports_an_unknown_version(monkeypatch, tmp_path):
    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)

    seen = {}
    monkeypatch.setattr(update.importlib.metadata, "version", missing)
    monkeypatch.setattr(update, "run", lambda config, **kwargs: seen.update(kwargs) or 0)
    assert update.main(["--config", str(tmp_path / "c.json")]) == 0
    assert seen["installed"] == "unknown" and not seen["check"] and not seen["now"]


def test_running_the_module_shows_its_usage(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["bigscreen-bridge-update", "--help"])
    monkeypatch.delitem(sys.modules, "bigscreen_bridge.update")  # run it afresh as __main__
    with pytest.raises(SystemExit) as exited:
        runpy.run_module("bigscreen_bridge.update", run_name="__main__")
    assert exited.value.code == 0
    out = capsys.readouterr().out
    assert out.startswith("usage: bigscreen-bridge-update") and "--check" in out and "--now" in out


# --- Status() on a private session bus ------------------------------------------------------


@pytest.fixture
def private_session_bus(monkeypatch):
    """A dbus-daemon of our own, so nothing ever reaches the TV's real session bus."""
    daemon = shutil.which("dbus-daemon")
    assert daemon, "dbus-daemon is needed for the private session bus"
    process = subprocess.Popen(
        [daemon, "--session", "--nofork", "--print-address=1"], stdout=subprocess.PIPE, text=True
    )
    try:
        address = process.stdout.readline().strip()
        monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", address)
        yield address
    finally:
        process.terminate()
        process.wait(5)


def serve_status(address, read, ready, stop):
    """The bridge's real StatusInterface, exported on `address` from a thread of its own."""
    from dbus_next.aio import MessageBus

    async def main():
        bus = await MessageBus(bus_address=address).connect()
        bus.export(PATH, StatusInterface(read))
        await bus.request_name("org.bigscreen.Bridge")
        ready.set()
        await asyncio.to_thread(stop.wait)
        bus.disconnect()

    asyncio.run(main())


def test_read_status_asks_the_bridge_on_the_session_bus(private_session_bus):
    ready, stop = threading.Event(), threading.Event()
    thread = threading.Thread(
        target=serve_status, args=(private_session_bus, lambda: json.dumps(STATUS), ready, stop)
    )
    thread.start()
    try:
        assert ready.wait(5)
        status = update.read_status()
    finally:
        stop.set()
        thread.join(5)
    assert status == STATUS and update.is_playing(status)


def test_read_status_without_the_bridge_raises(private_session_bus):
    # run() treats any failure here as "nothing to interrupt".
    from dbus_next.errors import DBusError

    assert os.environ["DBUS_SESSION_BUS_ADDRESS"] == private_session_bus
    with pytest.raises(DBusError, match=r"org\.bigscreen\.Bridge"):
        update.read_status()
