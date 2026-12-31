"""Glance, Ambient, Assist and Couchloom Cast: components that speak the adapter contract on the
session bus.

Each one owns `org.bigscreen.<Name>` for as long as its service runs and answers `get_state`
with `protocol`, `component`, `state`, `ready` and `capabilities`. The bridge reports a
component only while its name has an owner and its last `get_state` was valid; anything else
(an owned name that has not answered yet, a malformed or oversized state) counts as absent.
"""

import copy
import json

from dbus_fast import Message, MessageType

from .adapters import BridgeError
from .hooks import DBusHook

NAMES = ("glance", "ambient", "assist", "cast")
STATES = {
    "glance": ("idle", "passive", "interactive", "fullscreen"),
    "ambient": ("idle", "active"),
    "assist": ("idle", "wake", "listening", "processing", "responding", "executing", "error"),
    # Couchloom Cast (org.bigscreen.Cast): its receiver, and what it has opened in an application.
    "cast": ("idle", "starting", "degraded", "opening", "ready", "playing", "paused"),
}
STATE_LIMIT = 16384  # bytes of JSON
FEATURES = [
    "cards",
    "cast",
    "components",
    "events",
    "interruption_list",
    "interruptions",
    "overlay_lifecycle",
]


class ComponentHook(DBusHook):
    timeout = 2

    def __init__(self, bus, name):
        super().__init__(bus, enabled=True)
        self.app = name
        self.label = name.capitalize()
        self.bus_name = f"org.bigscreen.{self.label}"
        self.object_path = f"/org/bigscreen/{self.label}"
        self.owner = None  # the unique name that owns `bus_name`, or None
        self.on_owner_lost = lambda: None

    def encode(self, request):
        """Text as itself: escaped, a card in another script would exceed the 16 KiB Glance reads."""
        payload = json.dumps(request, ensure_ascii=False)
        try:
            payload.encode()
        except UnicodeEncodeError:  # half a surrogate pair can only be sent as an escape
            return super().encode(request)
        return payload

    async def subscribe(self):
        await super().subscribe()
        reply = await self.bus.call(
            Message(
                destination="org.freedesktop.DBus",
                path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus",
                member="GetNameOwner",
                signature="s",
                body=[self.bus_name],
            )
        )
        # An error reply (NameHasNoOwner) means the component is not running.
        self.owner = reply.body[0] if reply.message_type == MessageType.METHOD_RETURN else None

    def _signal(self, message):
        super()._signal(message)
        if (
            message.message_type == MessageType.SIGNAL
            and message.sender == "org.freedesktop.DBus"
            and message.member == "NameOwnerChanged"
            and message.body
            and message.body[0] == self.bus_name
        ):
            _, old, new = message.body
            self.owner = new or None
            if old and old != new:
                self.state = None
                self.on_owner_lost()

    def accept(self, state):
        # `state` was parsed from JSON, so it can always be encoded again.
        if (
            not isinstance(state, dict)
            or state.get("protocol") != 1
            or state.get("component") != self.app
            or state.get("state") not in STATES[self.app]
            or type(state.get("ready")) is not bool
            or not isinstance(state.get("capabilities"), list)
            or not all(isinstance(c, str) for c in state["capabilities"])
            or len(json.dumps(state).encode()) > STATE_LIMIT
        ):
            raise BridgeError("invalid_response", f"Unsupported {self.label} state")
        return state

    async def refresh(self):
        self.dirty = False
        if self.owner is None:
            self.state = None
            return
        try:
            self.state = self.accept(await self.request("get_state"))
            self.recorder.hook_read(self)
        except BridgeError as exc:
            self.state = None
            self.recorder.hook_read(self, exc)


class Components:
    def __init__(self, bus):
        self.hooks = {name: ComponentHook(bus, name) for name in NAMES}
        self.seen = {}  # the component states events were last derived from

    def snapshot(self):
        """Name -> `get_state` result, for components that are on the bus and valid."""
        return {
            name: copy.deepcopy(hook.state)
            for name, hook in self.hooks.items()
            if hook.owner is not None and hook.state is not None
        }

    def state(self, name):
        """The component's `state` string, or None when it is absent."""
        return (self.snapshot().get(name) or {}).get("state")

    def take_changes(self):
        """(states seen last time, states now); the current ones are remembered."""
        previous, self.seen = self.seen, self.snapshot()
        return previous, copy.deepcopy(self.seen)
