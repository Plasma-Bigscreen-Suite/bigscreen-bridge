"""KWin's scripting interface on the bus of $DBUS_SESSION_BUS_ADDRESS, for a bridge without a desktop.

Starting the scripts reports an empty list of windows to the bridge, as its monitor script would.
Prints `ready` when the name is taken; runs until it is stopped.
"""

import asyncio

from dbus_fast import Message
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, method


class Scripting(ServiceInterface):
    def __init__(self, bus):
        super().__init__("org.kde.kwin.Scripting")
        self.bus = bus

    @method()
    def loadScript(self, path: "s", name: "s") -> "i":  # noqa: F821
        return 0

    @method()
    def unloadScript(self, name: "s") -> "b":  # noqa: F821
        return True

    @method()
    def start(self):
        self.bus.send(
            Message(
                destination="org.bigscreen.Bridge",
                path="/org/bigscreen/Bridge",
                interface="org.bigscreen.Bridge",
                member="ReportWindows",
                signature="s",
                body=["[]"],
            )
        )


async def main():
    bus = await MessageBus().connect()
    bus.export("/Scripting", Scripting(bus))
    await bus.request_name("org.kde.KWin")
    print("ready", flush=True)
    await bus.wait_for_disconnect()


asyncio.run(main())
