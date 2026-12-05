"""Apps installed (or removed) while the bridge runs."""

import pytest
from bigscreen_bridge import server
from bigscreen_bridge.adapters import APPS, BridgeError

FLIMMER = next(a for a in APPS if a.id == "flimmer")


def flatpak(monkeypatch, installed, running=()):
    """`flatpak list` answers `installed`, `flatpak ps` answers `running`; records each call."""
    calls = []

    async def process(*argv):
        calls.append(argv[:2])
        if argv[:2] == ("flatpak", "list"):
            if isinstance(installed, Exception):
                raise installed
            return "\n".join(installed)
        return "\n".join(running)

    monkeypatch.setattr(server, "process", process)
    return calls


def reported(bridge, app_id):
    return next(a for a in bridge.snapshot()["apps"] if a["id"] == app_id)["installed"]


async def test_a_refresh_picks_up_an_app_installed_after_start(bridge, monkeypatch):
    b, _ = bridge
    b.installed = set()
    flatpak(monkeypatch, [FLIMMER.flatpak])
    await b.refresh_installed()
    assert reported(b, "flimmer") and not reported(b, "stremio")


async def test_a_refresh_drops_an_uninstalled_app(bridge, monkeypatch):
    b, _ = bridge
    flatpak(monkeypatch, [FLIMMER.flatpak])
    await b.refresh_installed()
    assert not reported(b, "couchside")


@pytest.mark.parametrize(
    "failure", [OSError("no flatpak"), TimeoutError(), BridgeError("launch_failed", "x")]
)
async def test_a_failed_refresh_keeps_what_the_bridge_knew(bridge, monkeypatch, failure):
    b, _ = bridge
    before = set(b.installed)
    flatpak(monkeypatch, failure)
    await b.refresh_installed()
    assert b.installed == before


async def test_focusing_an_app_installed_after_start_launches_it(bridge, monkeypatch):
    b, _ = bridge
    b.installed = set()
    flatpak(monkeypatch, [FLIMMER.flatpak])
    launches = []

    async def launch(*argv):
        launches.append(argv)
        b.wm.windows = [{"id": "new", "desktop": FLIMMER.flatpak}]

    b.launcher = launch
    await b.focus("flimmer")
    assert launches == [("flatpak", "run", FLIMMER.flatpak)]
    assert b.wm.focused == ["new"]


async def test_focusing_an_app_that_is_still_not_installed_is_refused(bridge, monkeypatch):
    b, _ = bridge
    b.installed = set()
    calls = flatpak(monkeypatch, [])
    with pytest.raises(BridgeError) as refused:
        await b.focus("flimmer")
    assert refused.value.code == "not_installed"
    assert calls == [("flatpak", "list")]  # looked once more before refusing
