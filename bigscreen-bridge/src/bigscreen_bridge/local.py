"""Interfaces for programs on the television, on the bridge's session-bus object.

All three sit at `/org/bigscreen/Bridge` beside the KWin receiver and the Status interface:

  org.bigscreen.Bridge.Interruptions
    Begin(s owner, s reason) -> s id   pause what plays; `owner` is glance, ambient, assist or cast
    Guard(s owner, s reason) -> s id   pause nothing; resume what paused itself meanwhile
    End(s id)                          resume what this interruption paused, if still untouched
    List() -> s                        JSON [{"id", "owner", "reason", "players"}]
  org.bigscreen.Bridge.Control
    Execute(s request) -> s            a small allow-list of the WebSocket commands (and updates)
  org.bigscreen.Bridge.Requests
    Glance(s request) -> s             a camera request for Home Assistant to resolve

Trust model: the session bus belongs to the logged-in user, who can already read the bridge's
configuration and token, exactly as for the Status interface. `Control` can still do less than
a paired client: only the commands in `CONTROL_COMMANDS`, with the same validation. Replies of
`Control` and `Requests` use the components' envelope (contracts section 1).
"""

import json

from dbus_next import DBusError
from dbus_next.constants import ErrorType
from dbus_next.service import ServiceInterface, method

from .adapters import BridgeError

INTERRUPTIONS = "org.bigscreen.Bridge.Interruptions"
CONTROL = "org.bigscreen.Bridge.Control"
REQUESTS = "org.bigscreen.Bridge.Requests"
UNKNOWN_OWNER = "org.bigscreen.Bridge.Error.UnknownOwner"
INVALID_OWNER = "org.bigscreen.Bridge.Error.InvalidOwner"
COMPONENTS = ("glance", "ambient", "assist", "cast")
CONTROL_COMMANDS = frozenset(
    (
        "get_state",
        "focus",
        "play",
        "pause",
        "stop",
        "seek",
        "set_volume",
        "mute",
        "unmute",
        "update_check",
        "update_install",
    )
)
REQUEST_LIMIT = 16384  # bytes
# The components' closed list of error codes (contracts section 1).
CODES = frozenset(
    (
        "invalid_request",
        "unsupported",
        "not_ready",
        "not_found",
        "busy",
        "unavailable",
        "locked",
        "untrusted",
        "timeout",
        "internal",
    )
)
RENAMED = {
    "internal_error": "internal",
    "command_timeout": "timeout",
    "readiness_timeout": "timeout",
    "state_not_confirmed": "timeout",
    "unknown_app": "not_found",
    "not_installed": "not_found",
    "playing": "busy",  # update_install while something plays: ask, then send even_if_playing
    "up_to_date": "not_found",  # update_install with no newer release
}


def envelope(response):
    """A bridge reply as `{"id", "ok", "result"}` or `{"id", "ok", "error"}` with a closed code."""
    request_id = response.get("id") or ""
    if response.get("ok"):
        return {"id": request_id, "ok": True, "result": response["result"]}
    error = response["error"]
    code = error["code"] if error["code"] in CODES else RENAMED.get(error["code"], "unavailable")
    return {"id": request_id, "ok": False, "error": {"code": code, "message": error["message"]}}


def refusal(code, message, request_id=""):
    return envelope({"id": request_id, "ok": False, "error": {"code": code, "message": message}})


class InterruptionsInterface(ServiceInterface):
    def __init__(self, begin, end, listing, owned):
        super().__init__(INTERRUPTIONS)
        self.begin, self.end, self.listing, self.owned = begin, end, listing, owned

    async def _start(self, owner, reason, pause):
        if owner not in COMPONENTS:
            raise DBusError(INVALID_OWNER, "The owner must be glance, ambient, assist or cast")
        if not self.owned(owner):
            # Nobody could be seen to abandon this interruption, so it is refused.
            raise DBusError(UNKNOWN_OWNER, "The owner is not on the session bus")
        try:
            return await self.begin(owner, reason, pause)
        except BridgeError as exc:
            raise DBusError(ErrorType.INVALID_ARGS, str(exc)) from exc

    @method()
    async def Begin(self, owner: "s", reason: "s") -> "s":
        return await self._start(owner, reason, True)

    @method()
    async def Guard(self, owner: "s", reason: "s") -> "s":
        return await self._start(owner, reason, False)

    @method()
    async def End(self, interruption_id: "s"):
        await self.end(interruption_id)

    @method()
    def List(self) -> "s":
        return json.dumps(self.listing())


class ControlInterface(ServiceInterface):
    def __init__(self, execute):
        super().__init__(CONTROL)
        self.execute = execute

    @method()
    async def Execute(self, request: "s") -> "s":
        return await self.execute(request)


class RequestsInterface(ServiceInterface):
    def __init__(self, glance):
        super().__init__(REQUESTS)
        self.glance = glance

    @method()
    async def Glance(self, request: "s") -> "s":
        return await self.glance(request)
