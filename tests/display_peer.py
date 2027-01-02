"""A stand-in for the session service `org.bigscreen.ExclusiveDisplay`, for a private bus.

It follows the service's contract as far as the bridge uses it: the states, one owner of the display,
yields that are held until they are ended, and who may resume the film.
"""

import asyncio
import json

from component_peers import close
from dbus_fast import DBusError
from dbus_fast.aio import MessageBus
from dbus_fast.constants import PropertyAccess
from dbus_fast.service import ServiceInterface, dbus_property, method

NAME = "org.bigscreen.ExclusiveDisplay"
PATH = "/org/bigscreen/ExclusiveDisplay"


class FakeDisplay(ServiceInterface):
    def __init__(self):
        super().__init__(NAME)
        self.state, self.owner, self.film = "free", "", None
        self.yields, self.count = {}, 0
        self.interrupted = self.spoiled = False
        self.delay = 0.05  # seconds until the display is back
        self.stuck = False  # it does not come back
        self.refuses = None  # the name of an error `Yield` answers with
        self.answer = None  # an answer of `Yield` in place of the real one
        self.calls = []
        self.connection = None
        self.returning = None

    @dbus_property(access=PropertyAccess.READ)
    def Protocol(self) -> "u":  # noqa: F821
        return 1

    @dbus_property(access=PropertyAccess.READ)
    def State(self) -> "s":  # noqa: F821
        return self.state

    @dbus_property(access=PropertyAccess.READ)
    def InUse(self) -> "b":  # noqa: F821
        return self.state != "free"

    @dbus_property(access=PropertyAccess.READ)
    def Owner(self) -> "s":  # noqa: F821
        return self.owner

    def become(self, state, owner):
        self.state, self.owner = state, owner
        self.emit_properties_changed({"State": state, "InUse": state != "free", "Owner": owner})

    def acquire(self, owner="stremio"):
        """A film takes the display; False while somebody holds a yield."""
        if self.yields:
            return False
        self.become("starting", owner)
        self.become("active", owner)
        return True

    async def give_back(self):
        self.become("returning", self.owner)
        if self.stuck:
            return
        await asyncio.sleep(self.delay)
        self.become("free", "")

    @method()
    async def Yield(self, requester: "s", reason: "s", options: "s") -> "s":  # noqa: F821
        resume = json.loads(options)["resume"]
        self.calls.append(("Yield", requester, reason, resume))
        if self.refuses:
            raise DBusError(f"{NAME}.Error.{self.refuses}", "no")
        if self.answer is not None:
            return self.answer
        self.count += 1
        yield_id = f"y{self.count}"
        self.yields[yield_id] = resume
        was_active = self.state != "free"
        if self.state in ("starting", "active"):
            self.interrupted = True
            if self.film:
                self.film.yielded()
            self.returning = asyncio.create_task(self.give_back())
        if was_active and not self.stuck:
            await self.returning
        return json.dumps({"yield_id": yield_id, "was_active": was_active, "free": self.state == "free"})

    @method()
    async def EndYield(self, yield_id: "s", options: "s"):  # noqa: F821
        resume = json.loads(options)["resume"]
        self.calls.append(("EndYield", yield_id, resume))
        if self.refuses:
            raise DBusError(f"{NAME}.Error.{self.refuses}", "no")
        if self.yields.pop(yield_id, None) is None:
            return
        self.spoiled |= not resume
        if not self.yields:
            again = self.interrupted and not self.spoiled
            self.interrupted = self.spoiled = False
            if again and self.film:
                await self.film.yield_ended()

    async def start(self, address):
        self.connection = await MessageBus(bus_address=address).connect()
        self.connection.export(PATH, self)
        await self.connection.request_name(NAME)
        return self

    async def stop(self):
        if self.connection:
            await close(self.connection)
            self.connection = None
