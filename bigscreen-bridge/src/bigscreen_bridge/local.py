"""Interfaces for programs on the television, on the bridge's session-bus object.

All three sit at `/org/bigscreen/Bridge` beside the KWin receiver and the Status interface:

  org.bigscreen.Bridge.Interruptions
    Begin(s owner, s reason) -> s id   pause what plays; `owner` is glance, ambient, assist or cast
    Guard(s owner, s reason) -> s id   pause nothing; resume what then paused itself
    End(s id)                          resume what this interruption paused, if still untouched
    List() -> s                        JSON [{"id", "owner", "reason", "players"}]
    Begin(s owner, s reason, s options) -> s   options: JSON {"release_audio": bool, "resume": bool,
                                                              "display": "keep"}
    End(s id, s options)                       options: JSON {"resume": bool}
  org.bigscreen.Bridge.Control
    Execute(s request) -> s            a small allow-list of the WebSocket commands (and updates)
  org.bigscreen.Bridge.Requests
    Glance(s request) -> s             a camera request or a card selection for Home Assistant

Trust model: the session bus belongs to the logged-in user, who can already read the bridge's
configuration and token, exactly as for the Status interface. `Control` can still do less than
a paired client: only the commands in `CONTROL_COMMANDS`, with the same validation. Replies of
`Control` and `Requests` use the components' envelope (contracts section 1).
"""

import asyncio
import json
import logging

from dbus_fast import DBusError, Message, MessageType
from dbus_fast.constants import ErrorType, MessageFlag
from dbus_fast.service import ServiceInterface, method

from .adapters import BridgeError

LOG = logging.getLogger(__name__)
INTERRUPTIONS = "org.bigscreen.Bridge.Interruptions"
CONTROL = "org.bigscreen.Bridge.Control"
REQUESTS = "org.bigscreen.Bridge.Requests"
UNKNOWN_OWNER = "org.bigscreen.Bridge.Error.UnknownOwner"
INVALID_OWNER = "org.bigscreen.Bridge.Error.InvalidOwner"
BUSY = "org.bigscreen.Bridge.Error.Busy"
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


def check_option(name, value):
    """What is wrong with the value of an interruption's option, or None."""
    if name == "display":
        return None if value == "keep" else 'display must be "keep"'
    return None if isinstance(value, bool) else f"{name} must be boolean"


def parse_options(text, *names):
    """The options of a JSON object that may have those of `names`."""
    try:
        options = json.loads(text) if len(text.encode()) <= REQUEST_LIMIT else None
    except (ValueError, RecursionError):  # also a number of thousands of digits, and deep nesting
        options = None
    if not isinstance(options, dict) or options.keys() - set(names):
        known = " and ".join(names)
        raise DBusError(ErrorType.INVALID_ARGS, f"The options must be a JSON object with only {known}")
    for name, value in options.items():
        if problem := check_option(name, value):
            raise DBusError(ErrorType.INVALID_ARGS, problem)
    return options


class InterruptionsInterface(ServiceInterface):
    def __init__(self, begin, end, listing, owned):
        super().__init__(INTERRUPTIONS)
        self.begin, self.end, self.listing, self.owned = begin, end, listing, owned
        self.answers = set()  # calls with options being answered

    # D-Bus has no optional arguments, so `Begin` and `End` exist twice and the signature of the call
    # chooses. dbus-fast finds a method by its name alone and then compares the signature, so of two
    # with one name it answers only the last it lists, the plain form; `export` answers the forms with
    # options before it looks.
    def export(self, bus, path):
        """Export on `bus` at `path`, with both forms of `Begin` and `End`."""
        forms = {
            ("Begin", "sss"): ("s", self._begin_with_options),
            ("End", "ss"): ("", self._end_with_options),
        }

        async def answer(message, signature, form):
            try:
                result = await form(*message.body)
                reply = Message.new_method_return(message, signature, [result] if signature else [])
            except DBusError as exc:
                reply = Message.new_error(message, exc.type, exc.text)
            except Exception as exc:  # the caller must not wait for an answer that never comes
                LOG.exception("%s with options failed", message.member)
                reply = Message.new_error(message, ErrorType.SERVICE_ERROR, type(exc).__name__)
            if not message.flags & MessageFlag.NO_REPLY_EXPECTED:
                bus.send(reply)

        def with_options(message):
            if (
                message.message_type != MessageType.METHOD_CALL
                or message.path != path
                or message.interface not in (INTERRUPTIONS, None)
                or (message.member, message.signature) not in forms
            ):
                return None
            task = asyncio.create_task(answer(message, *forms[message.member, message.signature]))
            self.answers.add(task)
            task.add_done_callback(self.answers.discard)
            return True

        bus.export(path, self)
        bus.add_message_handler(with_options)

    async def _start(self, owner, reason, pause, **options):
        if owner not in COMPONENTS:
            raise DBusError(INVALID_OWNER, "The owner must be glance, ambient, assist or cast")
        if not self.owned(owner):
            # Nobody could be seen to abandon this interruption, so it is refused.
            raise DBusError(UNKNOWN_OWNER, "The owner is not on the session bus")
        try:
            return await self.begin(owner, reason, pause, **options)
        except BridgeError as exc:
            # Not InvalidArgs: a caller would take that for an option this bridge does not know.
            raise DBusError(BUSY if exc.code == "busy" else ErrorType.INVALID_ARGS, str(exc)) from exc

    async def _begin_with_options(self, owner, reason, options):
        options = parse_options(options, "release_audio", "resume", "display")
        return json.dumps(await self._start(owner, reason, True, **options))

    async def _end_with_options(self, interruption_id, options):
        await self.end(interruption_id, **parse_options(options, "resume"))

    # Introspection lists members by their Python names: the plain forms sort last, which is what a
    # client that binds by name alone keeps, and the form dbus-fast itself answers.
    @method(name="Begin")
    async def BeginOptions(self, owner: "s", reason: "s", options: "s") -> "s":
        """For introspection; `export` answers it."""

    @method(name="Begin")
    async def Begin_(self, owner: "s", reason: "s") -> "s":
        return (await self._start(owner, reason, True))["interruption_id"]

    @method()
    async def Guard(self, owner: "s", reason: "s") -> "s":
        return (await self._start(owner, reason, False))["interruption_id"]

    @method(name="End")
    async def EndOptions(self, interruption_id: "s", options: "s"):
        """For introspection; `export` answers it."""

    @method(name="End")
    async def End_(self, interruption_id: "s"):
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
