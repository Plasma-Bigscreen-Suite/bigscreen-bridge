"""The shared hook contract against stand-in applications: replies that break the
protocol, players that are not ready, a stale control socket, and Flimmer's catalogue."""

import json
import os
import socket
import tempfile
from pathlib import Path

import pytest
from bigscreen_bridge import flimmer as flimmer_module
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.flimmer import FlimmerHook
from bigscreen_bridge.hooks import Hook, SocketHook

CHANNEL = "channel-" + "b" * 64


class App(Hook):
    """A stand-in application answering each command from `replies` (result objects or callables)."""

    app = "test"
    label = "Test app"
    kinds = ("video",)

    def __init__(self, replies, enabled=True):
        super().__init__(enabled)
        self.replies, self.sent = replies, []

    async def transport(self, payload):
        request = json.loads(payload)
        self.sent.append(request)
        reply = self.replies[request["command"]]
        reply = reply(request) if callable(reply) else reply
        if isinstance(reply, BridgeError):
            return json.dumps(
                {"id": request["id"], "ok": False, "error": {"code": reply.code, "message": str(reply)}}
            )
        return json.dumps({"id": request["id"], "ok": True, "result": reply})


READY = {"protocol": 1, "ready": True, "content_types": ["video"], "browse": True, "capabilities": ["pause"]}


async def test_the_base_hook_has_no_transport():
    with pytest.raises(NotImplementedError):
        await Hook().request("get_state")


async def test_a_result_that_is_not_an_object_is_an_invalid_response():
    app = App({"get_state": ["not", "an", "object"]})
    with pytest.raises(BridgeError, match="Invalid Test app control response") as caught:
        await app.request("get_state")
    assert caught.value.code == "invalid_response"


@pytest.mark.parametrize("state", [{"protocol": 2, "content_types": []}, {"protocol": 1}, "ready"])
async def test_an_unknown_protocol_disables_nothing_but_drops_the_state(state):
    app = App({"get_state": state})
    app.require_result_object = False  # let the string through to accept()
    with pytest.raises(BridgeError, match="Unsupported Test app control protocol"):
        app.accept(state)
    await app.refresh()
    assert app.state is None and app.enabled


async def test_a_library_page_that_is_not_a_list_or_too_long_is_refused():
    for items in ("items", [{"id": str(n), "name": "x", "content_type": "video"} for n in range(51)]):
        app = App({"get_state": READY, "browse": {"items": items, "next_offset": None}})
        with pytest.raises(BridgeError, match="Invalid Test app library page"):
            await app.browse()


async def test_player_commands_need_a_ready_player():
    app = App({"get_state": {**READY, "ready": False}})
    with pytest.raises(BridgeError, match="player is unavailable") as caught:
        await app.control("r", "pause")
    assert caught.value.code == "not_ready"
    assert [r["command"] for r in app.sent] == ["get_state"]  # the pause was never sent


class Stale(SocketHook):
    app = "stale"
    label = "Stale app"


@pytest.fixture
def stale_socket():
    """A private socket file nobody listens on, as an app leaves it behind after a crash."""
    directory = Path(tempfile.mkdtemp())  # short: Unix socket paths are limited to ~100 bytes
    directory.chmod(0o700)
    path = directory / "control.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.close()
    path.chmod(0o600)
    yield path
    path.unlink()
    os.rmdir(directory)


async def test_a_private_socket_nobody_listens_on_is_unavailable(stale_socket):
    with pytest.raises(BridgeError, match="control endpoint is unavailable") as caught:
        await Stale(True, stale_socket).request("get_state")
    assert caught.value.code == "not_ready"


# --- Flimmer's channel catalogue -----------------------------------------------------------


class Flimmer(FlimmerHook):
    def __init__(self, replies):
        super().__init__(None, True)
        self.replies, self.sent = replies, []

    transport = App.transport


FLIMMER_READY = {"protocol": 1, "ready": True, "content_types": ["channel"], "media": {}, "capabilities": []}


async def test_opening_a_channel_passes_on_errors_other_than_not_ready():
    flimmer = Flimmer(
        {"get_state": FLIMMER_READY, "select_channel": BridgeError("unknown_channel", "No such channel")}
    )
    with pytest.raises(BridgeError, match="No such channel") as caught:
        await flimmer.open("r", CHANNEL)
    assert caught.value.code == "unknown_channel"
    assert [r["command"] for r in flimmer.sent].count("select_channel") == 1


async def test_a_catalogue_that_never_loads_times_out(monkeypatch):
    real_timeout = flimmer_module.asyncio.timeout
    monkeypatch.setattr(flimmer_module.asyncio, "timeout", lambda delay: real_timeout(min(delay, 0.5)))
    flimmer = Flimmer({"get_state": FLIMMER_READY, "select_channel": BridgeError("not_ready", "Loading")})
    with pytest.raises(BridgeError, match="did not become ready") as caught:
        await flimmer.open("r", CHANNEL)
    assert caught.value.code == "readiness_timeout"
    assert [r["command"] for r in flimmer.sent].count("select_channel") > 1  # it kept asking


async def test_browsing_needs_a_ready_flimmer():
    flimmer = Flimmer({"get_state": {**FLIMMER_READY, "ready": False}})
    with pytest.raises(BridgeError, match="Open Flimmer") as caught:
        await flimmer.browse()
    assert caught.value.code == "not_ready"


@pytest.mark.parametrize(
    "items",
    [
        "channels",
        [{"id": CHANNEL, "name": "News"}] * 3,  # more than the limit of 2
        [{"id": CHANNEL, "name": 42}],
    ],
)
async def test_a_malformed_catalogue_page_is_refused(items):
    flimmer = Flimmer({"get_state": FLIMMER_READY, "list_channels": {"items": items, "next_offset": None}})
    with pytest.raises(BridgeError, match="Invalid Flimmer channel catalogue"):
        await flimmer.browse(0, 2)
