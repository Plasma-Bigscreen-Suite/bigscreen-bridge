"""Who has the whole display (`org.bigscreen.ExclusiveDisplay`), and asking for the desktop back.

A player outside the desktop (Dolby Vision) can take the display for itself. The desktop session runs
on without outputs then: no window can be seen and the screen tools see no screen. A session service
says so and gives the display back to whoever asks with `Yield`, for as long as that is held.

Without the service, or while nobody has the display, nothing here does anything. The service is only
ever called by the name of its connection, so neither reading nor asking can start it.
"""

import asyncio
import contextlib
import json
import logging

from dbus_fast import MessageType

from .adapters import BridgeError
from .runtime_io import call, properties

LOG = logging.getLogger(__name__)
NAME = "org.bigscreen.ExclusiveDisplay"
PATH = "/org/bigscreen/ExclusiveDisplay"
DBUS = "org.freedesktop.DBus"
DBUS_PATH = "/org/freedesktop/DBus"
PROPERTIES = "org.freedesktop.DBus.Properties"
REQUESTER = "bridge"
REASON_LIMIT = 200  # characters the service takes
YIELD_TIMEOUT = 7  # seconds; the service answers within 5
END_TIMEOUT = 2
FREE_TIMEOUT = 5  # seconds the display may take to come back by itself


class ExclusiveDisplay:
    def __init__(self, bus=None):
        self.bus = bus
        self.owner = None  # the service's connection, or None
        self.state = "free"  # or starting, active, returning
        self.holder = None  # the application whose film it is, by its id here ("stremio")
        self.on_change = lambda: None
        self._free = asyncio.Event()
        self._free.set()
        self._heard = 0  # announcements, so that an answer older than one is not believed
        self._tasks = set()

    @property
    def in_use(self):
        """The desktop cannot be seen, or is about to go or to come back."""
        return self.state != "free"

    async def subscribe(self):
        self.bus.add_message_handler(self._signal)
        for rule in (
            f"type='signal',sender='{NAME}',path='{PATH}',interface='{PROPERTIES}',"
            f"member='PropertiesChanged',arg0='{NAME}'",
            f"type='signal',sender='{DBUS}',interface='{DBUS}',member='NameOwnerChanged',arg0='{NAME}'",
        ):
            await call(self.bus, DBUS, DBUS_PATH, DBUS, "AddMatch", "s", [rule])
        await self.refresh()

    async def refresh(self):
        """Read the service's state. No service, or none that answers: the display is free."""
        heard = None
        while heard != self._heard:
            heard = self._heard
            values, self.owner = {}, None
            with contextlib.suppress(BridgeError):
                self.owner = (await call(self.bus, DBUS, DBUS_PATH, DBUS, "GetNameOwner", "s", [NAME]))[0]
                values = await properties(self.bus, self.owner, PATH, NAME)
        self._take({"State": "free", "Owner": "", **values})

    def _take(self, values):
        before = self.state, self.holder
        self.state = values.get("State", self.state)
        self.holder = values.get("Owner", self.holder) or None
        if self.in_use:
            self._free.clear()
        else:
            self._free.set()
        if (self.state, self.holder) != before:
            LOG.info("The display is %s", f"{self.state} ({self.holder})" if self.in_use else "free")
            self.on_change()

    def _signal(self, message):
        if message.message_type != MessageType.SIGNAL:
            return
        if (
            message.sender == DBUS
            and message.member == "NameOwnerChanged"
            and message.body
            and message.body[0] == NAME
        ):
            self._heard += 1
            self.owner = message.body[2] or None
            if self.owner is None:
                self._take({"State": "free", "Owner": ""})
                return
            task = asyncio.create_task(self.refresh())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        elif (
            message.sender == self.owner
            and message.path == PATH
            and message.member == "PropertiesChanged"
            and message.body[0] == NAME
        ):
            self._heard += 1
            self._take({name: value.value for name, value in message.body[1].items()})

    async def ask(self, reason, resume=True):
        """Ask for the desktop: (the id for `end`, whether the display is back already).

        Only while the display is in use. `resume`: whether the film may go on if the bridge goes away.
        """
        text = "".join(c if c.isprintable() else " " for c in reason)[:REASON_LIMIT]
        arguments = [REQUESTER, text, json.dumps({"resume": resume})]
        reply = await call(self.bus, self.owner, PATH, NAME, "Yield", "sss", arguments, timeout=YIELD_TIMEOUT)
        try:
            result = json.loads(reply[0])
            answer = result["yield_id"], result["free"] is True
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            raise BridgeError("invalid_response", "Invalid answer of the display service") from exc
        await self.refresh()
        return answer

    async def end(self, yield_id, resume):
        """The desktop is not needed any more; `resume`: the film may go on by itself."""
        if self.owner is None:
            return  # it forgot the yield with its name
        options = json.dumps({"resume": resume})
        try:
            await call(
                self.bus, self.owner, PATH, NAME, "EndYield", "ss", [yield_id, options], timeout=END_TIMEOUT
            )
        except BridgeError as exc:
            LOG.warning("The display service did not take the end of a request: %s", exc.code)

    @contextlib.asynccontextmanager
    async def desktop(self, reason):
        """With the desktop in front; the film stays paused. Says whether one was interrupted.

        `busy` when the display does not come back.
        """
        if not self.in_use:
            yield False
            return
        try:
            yield_id, free = await self.ask(reason, resume=False)
        except BridgeError as exc:
            raise BridgeError("busy", "The film did not give the display back") from exc
        try:
            if not free:
                raise BridgeError("busy", "The film did not give the display back in time")
            yield True
        finally:
            await self.end(yield_id, False)

    async def back(self):
        """Wait for a display that is on its way back already; `busy` when it does not come."""
        try:
            async with asyncio.timeout(FREE_TIMEOUT):
                await self._free.wait()
        except TimeoutError as exc:
            raise BridgeError("busy", "The film did not give the display back in time") from exc
