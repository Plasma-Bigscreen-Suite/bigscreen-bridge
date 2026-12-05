"""LedFx and HyperHDR when they misbehave: services that stop answering, a JSON server
that hangs up, refuses or talks nonsense, and requests the bridge refuses itself."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from aiohttp import web
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.lights import Lights, systemd_state
from dbus_next import MessageType, Variant
from test_lights import answer, lights  # noqa: F401  (the fixture)


class Systemd:
    """A bus with systemd's manager on it: LoadUnit, then the unit's properties."""

    def __init__(self, units):
        self.units, self.calls = units, []

    async def call(self, message):
        self.calls.append((message.member, message.body))
        if message.member == "LoadUnit":
            path = "/org/freedesktop/systemd1/unit/" + message.body[0].replace(".", "_2e")
            return SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[path], error_name=None)
        unit = message.path.rsplit("/", 1)[1].replace("_2e", ".")
        props = {"ActiveState": Variant("s", self.units[unit])} if self.units[unit] else {}
        return SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[props], error_name=None)


async def test_systemd_state_reads_the_unit_active_state():
    bus = Systemd({"ledfx.service": "active", "hyperhdr.service": ""})
    assert await systemd_state(bus, "ledfx.service") == "active"
    assert await systemd_state(bus, "hyperhdr.service") == "unknown"  # no ActiveState property
    assert bus.calls[0] == ("LoadUnit", ["ledfx.service"])
    assert await systemd_state(None, "ledfx.service") == "unknown"  # no bus at all


async def test_unknown_command_is_unsupported(lights):  # noqa: F811
    module, ledfx, *_ = lights
    with pytest.raises(BridgeError, match="Unknown lights command") as caught:
        await module.execute("ledfx_reboot", {})
    assert caught.value.code == "unsupported" and ledfx.puts == []


@pytest.mark.parametrize(
    ("command", "request_", "message"),
    [
        ("ledfx_light", {"virtual": "tv-backlight", "on": "yes"}, "on must be true or false"),
        ("hyperhdr_light", {"instance": 0}, "Nothing to change"),
        ("hyperhdr_light", {"instance": 0, "on": 1}, "on must be true or false"),
        ("hyperhdr_light", {"instance": 0, "brightness": 2}, "brightness must be between 0 and 1"),
        ("hyperhdr_light", {"instance": 0, "brightness": True}, "brightness must be between 0 and 1"),
    ],
)
async def test_more_bad_requests_send_nothing(lights, command, request_, message):  # noqa: F811
    module, ledfx, socket, *_ = lights
    await module.refresh()
    with pytest.raises(BridgeError, match=message) as caught:
        await module.execute(command, request_)
    assert caught.value.code == "invalid_request"
    assert ledfx.puts == [] and socket.received == []


async def test_colour_on_an_effect_that_takes_a_colour_updates_it_in_place(lights):  # noqa: F811
    module, ledfx, *_ = lights
    ledfx.virtuals["strip"] = {
        "config": {"name": "Strip"},
        "active": True,
        "effect": {"type": "singleColor", "name": "Single Color", "config": {"color": "#ffffff"}},
    }
    await module.refresh()
    assert await module.execute("ledfx_light", {"virtual": "strip", "color": "#00ff00"}) == {
        "virtual": "strip"
    }
    assert ledfx.puts == [
        ("PUT", "/api/virtuals/strip/effects", {"type": "singleColor", "config": {"color": "#00ff00"}})
    ]


async def test_ledfx_that_stops_answering(lights):  # noqa: F811
    module, ledfx, _, _, ledfx_server = lights
    await module.refresh()
    assert module.state["ledfx"]["available"]
    await ledfx_server.close()
    with pytest.raises(BridgeError, match="LedFx did not answer") as caught:
        await module.execute("ledfx_pause", {"paused": True})
    assert caught.value.code == "service_unavailable"
    with pytest.raises(BridgeError, match="LedFx did not accept the change") as caught:
        await module.execute("ledfx_scene", {"scene": "blade-scene", "active": True})
    assert caught.value.code == "service_unavailable" and ledfx.puts == []


async def test_hyperhdr_json_rpc_down_marks_only_hyperhdr_unavailable(aiohttp_server):
    broken = web.Application()
    broken.router.add_post("/json-rpc", answer(lambda: {"success": False}))  # no "info"
    server = await aiohttp_server(broken)
    units = {"hyperhdr.service": "failed"}

    async def unit_state(_bus, unit):
        return units.get(unit, "active")

    module = Lights(
        {"hyperhdr_url": str(server.make_url("")), "ledfx_url": "http://127.0.0.1:9"}, unit_state=unit_state
    )
    try:
        await module.refresh()
        assert module.state["hyperhdr"] == {
            "available": False,
            "service": "failed",
            "reason": "service_inactive",
        }
        units["hyperhdr.service"] = "active"
        await module.refresh()
        assert module.state["hyperhdr"]["reason"] == "not_reachable"
    finally:
        await module.close()


class JsonServer:
    """HyperHDR's JSON socket, answering each line according to `mode`."""

    def __init__(self, mode):
        self.mode, self.received = mode, []

    async def handle(self, reader, writer):
        while line := await reader.readline():
            request = json.loads(line)
            self.received.append(request)
            if self.mode == "hang_up":
                break
            if self.mode == "garbage":
                writer.write(b"not json\n")
            else:
                # An unrelated broadcast first, which the bridge must skip by its tan.
                writer.write(json.dumps({"command": "info-update", "tan": -1}).encode() + b"\n")
                reply = {"command": request["command"], "tan": request["tan"], "success": self.mode == "ok"}
                writer.write(json.dumps(reply).encode() + b"\n")
            await writer.drain()
        writer.close()


async def hyperhdr_with(mode):
    """A Lights module whose HyperHDR state is available and whose JSON socket answers as `mode`."""
    server = JsonServer(mode)
    tcp = await asyncio.start_server(server.handle, "127.0.0.1", 0)
    module = Lights(
        {
            "hyperhdr_socket": f"127.0.0.1:{tcp.sockets[0].getsockname()[1]}",
            # Nothing listens on the discard port: never the TV's real services.
            "ledfx_url": "http://127.0.0.1:9",
            "hyperhdr_url": "http://127.0.0.1:9",
        }
    )
    module.state = {"hyperhdr": {"available": True, "instances": [{"id": 0}], "effects": []}}
    return module, server, tcp


@pytest.mark.parametrize(
    ("mode", "code", "message"),
    [
        ("hang_up", "service_unavailable", "HyperHDR closed the connection"),
        ("refuse", "system_error", "HyperHDR refused the change"),
        ("garbage", "service_unavailable", "HyperHDR did not answer"),
    ],
)
async def test_hyperhdr_json_server_failures(mode, code, message):
    module, server, tcp = await hyperhdr_with(mode)
    try:
        with pytest.raises(BridgeError, match=message) as caught:
            await module._hyperhdr_session([{"command": "instance", "subcommand": "startInstance"}])
        assert caught.value.code == code
        assert [r["command"] for r in server.received] == ["instance"]
    finally:
        await module.close()
        tcp.close()


async def test_hyperhdr_json_server_success_skips_other_tans():
    module, server, tcp = await hyperhdr_with("ok")
    try:
        await module._hyperhdr_session([{"command": "clear"}, {"command": "color"}])
        assert [r["command"] for r in server.received] == ["clear", "color"]
    finally:
        await module.close()
        tcp.close()


async def test_hyperhdr_json_server_not_listening():
    module, _, tcp = await hyperhdr_with("ok")
    tcp.close()
    await tcp.wait_closed()
    try:
        with pytest.raises(BridgeError, match="JSON server did not answer") as caught:
            await module.execute("hyperhdr_light", {"instance": 0, "on": True})
        assert caught.value.code == "service_unavailable"
    finally:
        await module.close()
