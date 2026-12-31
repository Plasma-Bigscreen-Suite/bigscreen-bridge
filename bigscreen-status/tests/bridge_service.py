"""The real bridge's session-bus interfaces, for the status screen's integration test.

Runs the bridge's own `Bridge`, `Pairing`, `Updates`, `StatusInterface`, `PairingInterface`,
`ControlInterface` and `StatusSignal` on the session bus under org.bigscreen.Bridge, as
`server.serve()` wires them, and the bridge's HTTP application (`/pair`) on loopback. Stand-ins
only where the television would be needed: no KWin (one Stremio window), no MPRIS (a test
interface says whether something plays), GitHub's release list on loopback, a systemctl that
records instead of starting the updater, and Couchside's supervisor, which here only records that
it keeps Sendspin off for the bridge's speaker hold (Stremio is in front). Everything it writes is
under --state, but the log.

    bridge_service.py --state DIR --calls FILE

FILE gets one line per systemctl call ("systemctl start --no-block ..."); when ready, FILE.ready
holds the HTTP port. org.bigscreen.Test: SetPlaying(b).
"""

import argparse
import asyncio
import http.server
import json
import threading
from pathlib import Path

from aiohttp import web
from bigscreen_bridge import update
from bigscreen_bridge.adapters import APPS
from bigscreen_bridge.local import ControlInterface
from bigscreen_bridge.pairing import Pairing
from bigscreen_bridge.sendspin import SendspinMonitor
from bigscreen_bridge.server import Bridge, application
from bigscreen_bridge.speaker_hold import SpeakerHold
from bigscreen_bridge.status import PATH, PairingInterface, StatusInterface, StatusSignal
from bigscreen_bridge.update_control import Updates
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, method


class WindowManager:
    """KWin's part: one Stremio window, in front."""

    def __init__(self):
        self.ready = asyncio.Event()
        self.ready.set()
        self.windows = [{"id": "w1", "desktop": "io.github.shreyasajj.StremioTV", "active": True}]


class Sessions:
    """The MPRIS layer's part of the snapshot: one player, playing or paused."""

    def __init__(self):
        self.players = {}
        self.receipts = {}

    def listing(self):
        """No interruptions: nothing here takes the sound."""
        return []

    def play(self, playing):
        self.players = (
            {"sendspin": {"id": "sendspin", "app": "couchside", "name": "Sendspin", "state": "playing"}}
            if playing
            else {}
        )


class Test(ServiceInterface):
    def __init__(self, bridge):
        super().__init__("org.bigscreen.Test")
        self.bridge = bridge

    @method()
    async def SetPlaying(self, playing: "b"):  # noqa: F821
        self.bridge.sessions.play(playing)
        await self.bridge.notify()


def releases(state):
    """GitHub's release list on loopback: one newer release than the installed one."""
    body = json.dumps(
        [{"tag_name": "v99.0.0", "draft": False, "prerelease": False, "assets": [],
          "html_url": "https://github.com/Plasma-Bigscreen-Suite/bigscreen-bridge/releases/tag/v99.0.0"}]
    ).encode()  # fmt: skip

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    update.RELEASES = f"http://127.0.0.1:{server.server_address[1]}/releases"
    update.ROOT = state / "install-root"
    update.ROOT.mkdir(parents=True, exist_ok=True)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--calls", type=Path, required=True)
    args = parser.parse_args()
    state = args.state
    state.mkdir(parents=True, exist_ok=True)
    releases(state)
    config = state / "config.json"
    config.write_text(json.dumps({"update": {"channel": "stable", "auto": True}}))

    async def systemctl(*words):
        with args.calls.open("a") as log:
            log.write("systemctl " + " ".join(words) + "\n")
        return 0, ""

    identity = {"token": "a" * 48, "device_id": "integration", "name": "Living Room TV"}
    bridge = Bridge(identity, WindowManager())
    bridge.installed = {a.flatpak for a in APPS}
    bridge.pairing = Pairing(state / "clients.json", changed=bridge.diagnostics.changed)
    bridge.sessions = Sessions()
    bridge.updates = Updates(config, installed="0.5.0", run=systemctl)
    # The bridge holds the speaker off for Stremio; the supervisor answers as Couchside's does.
    couchside = state / "couchside"
    (couchside / ".local/state/couchside").mkdir(parents=True, exist_ok=True)
    (state / "proc/net").mkdir(parents=True, exist_ok=True)
    bridge.speaker_hold = SpeakerHold(root=couchside)
    bridge.speaker_hold.update(bridge.active_app())
    supervisor = {"state": "held", "reason": bridge.speaker_hold.state()["reason"]}
    (couchside / ".local/state/couchside/sendspin.status").write_text(json.dumps(supervisor))
    bridge.sendspin = SendspinMonitor(root=couchside, proc=state / "proc")
    await bridge.sendspin.refresh()
    bus = await MessageBus().connect()
    status = StatusInterface(lambda: json.dumps(bridge.status()))
    bus.export(PATH, status)
    bus.export(PATH, PairingInterface(bridge.pairing.start))
    bus.export(PATH, ControlInterface(bridge.local))
    bus.export("/org/bigscreen/Test", Test(bridge))
    bridge.diagnostics.listeners.append(StatusSignal(status.StatusChanged))
    bridge.pairing.refresh()  # a code on screen while nothing has paired
    await bus.request_name("org.bigscreen.Bridge")
    runner = web.AppRunner(application(bridge))
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    ready = Path(str(args.calls) + ".ready")
    await asyncio.to_thread(ready.write_text, str(port))
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
