"""Stand-in for the bridge's session-bus status service, for the Bridge Status key tests.

Owns org.bigscreen.Bridge and serves a fixture through Status(), announces StatusChanged
every 300 ms, and logs each Status and StartPairing call to --calls, one per line.
With --no-status it owns the name but exports only Pairing, like a bridge from before
the Status interface.

For the Update card it adds the snapshot's `update` key (one of update_states.json, which the
real bridge's code produced) and answers `update_check` and `update_install` on
org.bigscreen.Bridge.Control as the bridge does: `update_install` while something plays without
`even_if_playing` is refused with `busy`. Each Execute is logged as "Execute <command>" plus
" even_if_playing" when that flag is true. Tests choose the state through org.bigscreen.Test:
SetUpdate(s name), SetPlaying(b).
"""
import argparse
import asyncio
import copy
import json
from pathlib import Path

from dbus_next.aio import MessageBus
from dbus_next.service import ServiceInterface, method, signal

PATH = "/org/bigscreen/Bridge"
STATES = json.loads((Path(__file__).parent / "update_states.json").read_text())


class World:
    def __init__(self, fixture):
        self.fixture = fixture
        self.update = copy.deepcopy(STATES["up_to_date"])
        self.playing = False

    def payload(self):
        snapshot = {k: v for k, v in self.fixture.items() if k not in ("diagnostics", "pairing")}
        snapshot["update"] = self.update
        apps = copy.deepcopy(snapshot.get("apps") or [])
        for app in apps:
            if app.get("id") == "stremio":
                app["state"] = "playing" if self.playing else "paused"
        snapshot["apps"] = apps
        snapshot["sessions"] = [s for s in snapshot.get("sessions") or [] if s.get("state") != "playing"]
        return json.dumps({"snapshot": snapshot, "diagnostics": self.fixture.get("diagnostics"),
                           "pairing": self.fixture.get("pairing")})

    def execute(self, request):
        command, request_id = request.get("command"), request.get("id", "")
        if command == "update_check":
            if self.update["latest"] is None:
                self.update = copy.deepcopy(STATES["available"])
            return {"id": request_id, "ok": True, "result": self.update}
        if command == "update_install":
            if self.playing and request.get("even_if_playing") is not True:
                return {"id": request_id, "ok": False, "error": {
                    "code": "busy",
                    "message": "Something is playing; the update would stop it. Send even_if_playing to go ahead"}}
            self.update = copy.deepcopy(STATES["starting"])
            return {"id": request_id, "ok": True, "result": {
                "started": True, "installed": "0.5.0", "version": "0.5.1", "interrupts_playback": self.playing}}
        return {"id": request_id, "ok": False, "error": {"code": "unsupported", "message": "Not in the stand-in"}}


class Status(ServiceInterface):
    def __init__(self, world, log):
        super().__init__("org.bigscreen.Bridge.Status")
        self.world, self.log = world, log

    @method()
    def Status(self) -> "s":  # noqa: F821
        self.log("Status")
        return self.world.payload()

    @signal()
    def StatusChanged(self):
        return None


class Pairing(ServiceInterface):
    def __init__(self, log):
        super().__init__("org.bigscreen.Bridge.Pairing")
        self.log = log

    @method()
    def StartPairing(self):
        self.log("StartPairing")


class Control(ServiceInterface):
    def __init__(self, world, log):
        super().__init__("org.bigscreen.Bridge.Control")
        self.world, self.log = world, log

    @method()
    def Execute(self, request: "s") -> "s":  # noqa: F821
        data = json.loads(request)
        self.log("Execute " + data.get("command", "") + (" even_if_playing" if data.get("even_if_playing") else ""))
        return json.dumps(self.world.execute(data))


class Test(ServiceInterface):
    """What the key tests change in the stand-in's state."""

    def __init__(self, world):
        super().__init__("org.bigscreen.Test")
        self.world = world

    @method()
    def SetUpdate(self, name: "s"):  # noqa: F821
        self.world.update = copy.deepcopy(STATES[name])

    @method()
    def SetPlaying(self, playing: "b"):  # noqa: F821
        self.world.playing = playing


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--calls", type=Path, required=True)
    parser.add_argument("--no-status", action="store_true")
    args = parser.parse_args()
    world = World(json.loads(args.fixture.read_text()))

    def log(line):
        with args.calls.open("a") as calls:
            calls.write(line + "\n")

    bus = await MessageBus().connect()
    status = Status(world, log)
    if not args.no_status:
        bus.export(PATH, status)
        bus.export(PATH, Control(world, log))
    bus.export(PATH, Pairing(log))
    bus.export("/org/bigscreen/Test", Test(world))
    await bus.request_name("org.bigscreen.Bridge")
    Path(str(args.calls) + ".ready").touch()
    while True:
        await asyncio.sleep(0.3)
        if not args.no_status:
            status.StatusChanged()


asyncio.run(main())
