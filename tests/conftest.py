import sandbox  # first: it keeps the tests off this machine (see sandbox.py)

# isort: split

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from bigscreen_bridge.adapters import APPS
from bigscreen_bridge.diagnostics import Recorder
from bigscreen_bridge.server import Bridge, application
from component_peers import bus, peers, private_bus  # noqa: F401  (fixtures)


@pytest.fixture(autouse=True)
def nothing_real_is_started():
    sandbox.STARTED.clear()
    yield
    assert not sandbox.STARTED, f"The test tried to run real programs: {sandbox.STARTED}"


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item, nextitem):
    """After every fixture has been torn down (monkeypatch included): nothing left out of the sandbox."""
    result = yield
    moved = sandbox.moved()
    sandbox.restore()  # so only the test that did it fails
    assert not moved, f"{item.nodeid} left these pointing out of the sandbox: {moved}"
    return result


class WindowManager:
    def __init__(self):
        self.ready = asyncio.Event()
        self.ready.set()
        self.windows = []
        self.focused = []

    async def refresh(self):
        pass

    async def focus(self, window_id):
        self.focused.append(window_id)
        for window in self.windows:
            window["active"] = window["id"] == window_id


@pytest.fixture(autouse=True)
def no_real_updates(monkeypatch, tmp_path_factory):
    """Never the machine's own install root, GitHub or systemd: these tests also run on a TV."""
    from bigscreen_bridge import update, update_control

    monkeypatch.setattr(update, "ROOT", tmp_path_factory.mktemp("update-root"))
    # Nothing listens on the discard port; a test that wants releases serves its own.
    monkeypatch.setattr(update, "RELEASES", "http://127.0.0.1:9/releases")

    async def no_systemd(*args):
        return 1, ""

    monkeypatch.setattr(update_control, "systemctl", no_systemd)


@pytest.fixture
async def bridge(aiohttp_client):
    bridge = Bridge({"token": "a" * 48, "device_id": "test-device", "name": "TV"}, WindowManager())
    bridge.installed = {a.flatpak for a in APPS}
    client = await aiohttp_client(application(bridge))
    return bridge, client


class Clock:
    """Wall clock and monotonic clock that only move when told to."""

    def __init__(self):
        self.wall = datetime(2026, 11, 17, 16, 42, 0, 123456, tzinfo=UTC)
        self.mono = 1000.0

    def __call__(self):
        return self.wall

    def monotonic(self):
        return self.mono

    def tick(self, seconds):
        self.wall += timedelta(seconds=seconds)
        self.mono += seconds


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def recorder(clock):
    recorder = Recorder(clock=clock, monotonic=clock.monotonic)
    recorder.install()
    yield recorder
    recorder.uninstall()
