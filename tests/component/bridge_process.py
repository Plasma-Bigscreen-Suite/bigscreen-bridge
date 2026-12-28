"""The session coordinator with its real hook and MPRIS registry, in a process that can be stopped.

Run with the address of a private bus. Takes `begin`, `guard`, `take` and `end` on stdin, a line each,
and answers each with a line.
"""

import asyncio
import functools
import json
import sys
from types import SimpleNamespace

from bigscreen_bridge.mpris import MprisRegistry
from bigscreen_bridge.sessions import SessionController
from bigscreen_bridge.stremio import StremioHook
from dbus_next.aio import MessageBus


async def main(address):
    bus = await MessageBus(bus_address=address).connect()
    registry = MprisRegistry(bus)
    bridge = SimpleNamespace(lock=asyncio.Lock(), stremio=StremioHook(bus, True))
    sessions = SessionController(bridge, registry)
    registry.changed = sessions.transition
    bridge.stremio.on_change = functools.partial(sessions.noticed, bridge.stremio)
    await bridge.stremio.subscribe()
    await registry.initialize()
    await sessions.observe()
    print(json.dumps([player["state"] for player in sessions.players.values()]), flush=True)
    lines = asyncio.StreamReader()
    await asyncio.get_running_loop().connect_read_pipe(lambda: asyncio.StreamReaderProtocol(lines), sys.stdin)
    interruption = None
    while line := (await lines.readline()).decode().strip():
        if line == "end":
            await sessions.end(interruption)
        elif line == "take":
            interruption = (await sessions.begin_release("glance", "why"))["interruption_id"]
        else:
            interruption = await sessions.begin("glance", "why", pause=line == "begin")
        print(json.dumps(sessions.listing()), flush=True)


asyncio.run(main(sys.argv[1]))
