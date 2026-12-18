"""The bridge service's less travelled paths: its polling loop, shutdown with clients still
connected, the MQTT link, request bookkeeping, and the WebSocket's non-text messages."""

import asyncio
import json
import logging
import os
import signal
from collections import OrderedDict

import aiohttp
import pytest
from bigscreen_bridge import server
from bigscreen_bridge.adapters import APPS, BridgeError
from bigscreen_bridge.sendspin import SendspinMonitor
from test_diagnostics import AUTH, wire
from test_flimmer import hook as flimmer_hook
from test_service_edges import lifecycle, until_healthy  # noqa: F401  (the fixture)

COUCHSIDE = next(app.flatpak for app in APPS if app.id == "couchside")


async def test_a_command_that_outlives_its_deadline_is_killed(monkeypatch):
    real_wait_for = asyncio.wait_for
    monkeypatch.setattr(server.asyncio, "wait_for", lambda aw, timeout: real_wait_for(aw, min(timeout, 0.2)))
    started = asyncio.get_running_loop().time()
    with pytest.raises(TimeoutError):
        await server.process("/bin/sh", "-c", "exec sleep 30")
    assert asyncio.get_running_loop().time() - started < 5  # killed, not waited for


async def test_auto_pause_needs_its_module(bridge):
    b, _ = bridge
    assert b.auto_pause is None
    assert await b.check_auto_pause() is False


async def test_light_commands_refuse_unexpected_arguments(bridge):
    b, _ = bridge
    with pytest.raises(BridgeError, match="Unexpected command arguments") as caught:
        await b.execute(dict(id="l", command="ledfx_pause", paused=True, volume=1))
    assert caught.value.code == "invalid_request"


async def test_the_channel_catalogue_has_no_sections(bridge):
    b, _ = bridge
    b.flimmer = flimmer_hook()
    with pytest.raises(BridgeError, match="no sections") as caught:
        await b.execute(dict(id="b", command="browse", app="flimmer", path="news"))
    assert caught.value.code == "invalid_request"
    b.flimmer.browse.assert_not_awaited()


async def test_the_retry_cache_keeps_the_last_128_requests(bridge):
    b, _ = bridge
    cache = OrderedDict()
    for n in range(130):
        response = await b.handle(json.dumps({"id": f"r{n}", "command": "focus", "app": "nope"}), cache)
        assert response["ok"] is False
    assert len(cache) == 128 and next(iter(cache)) == "r2" and "r129" in cache


async def test_a_binary_message_closes_the_websocket_as_unexpected(bridge, recorder):
    b, client = bridge
    wire(b, recorder)
    ws = await client.ws_connect("/ws", headers=AUTH)
    await ws.receive_json()
    await ws.send_bytes(b"\x00\x01")
    message = await ws.receive()
    assert message.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
    await ws.close()
    for _ in range(50):
        if recorder.websocket["last_disconnect_reason"]:
            break
        await asyncio.sleep(0.01)
    assert recorder.websocket["last_disconnect_reason"] == "unexpected_message"
    assert not b.clients


def test_main_stops_quietly_on_ctrl_c(monkeypatch, tmp_path):
    seen = {}

    async def interrupted(config, diagnostics):
        seen.update(config=config, diagnostics=diagnostics)
        raise KeyboardInterrupt

    monkeypatch.setattr("sys.argv", ["bigscreen-bridge", "--config", str(tmp_path / "config.json")])
    monkeypatch.setattr(server, "serve", interrupted)
    assert server.main() is None
    logger = logging.getLogger("bigscreen_bridge")
    assert seen["config"] == tmp_path / "config.json"
    assert seen["diagnostics"].handler not in logger.handlers  # uninstalled again


async def test_the_polling_loop_survives_failures_and_shutdown_closes_clients(lifecycle, monkeypatch, caplog):  # noqa: F811
    caplog.set_level(logging.WARNING, logger="bigscreen_bridge")
    release, passes, mqtt = asyncio.Event(), [], []

    class Sendspin(SendspinMonitor):
        async def refresh(self):
            # The first full pass waits here until the test has changed the windows, then fails.
            passes.append(1)
            await release.wait()
            raise RuntimeError("sendspin log unreadable")

    attempts, holds, volumes = [], [], []

    async def check_app_volumes(self):
        volumes.append(1)
        raise RuntimeError("unexpected")

    async def check_speaker_hold(self):
        holds.append(1)
        if len(holds) == 1:
            return True  # it paused the music: read again at once
        raise RuntimeError("unexpected")

    async def check_auto_pause(self):
        attempts.append(1)
        if len(attempts) == 1:
            return True  # it paused something: read again at once
        raise RuntimeError("music assistant went away")

    class Link:
        def __init__(self, bridge, options):
            mqtt.append(options["host"])

        async def run(self):
            await asyncio.Event().wait()

    tmp = lifecycle.config.parent
    monkeypatch.setattr(server, "SendspinMonitor", lambda: Sendspin(root=tmp / "sendspin", proc=tmp / "proc"))
    monkeypatch.setattr(server.Bridge, "check_auto_pause", check_auto_pause)
    monkeypatch.setattr(server.Bridge, "check_speaker_hold", check_speaker_hold)
    monkeypatch.setattr(server.Bridge, "check_app_volumes", check_app_volumes)
    monkeypatch.setattr(server, "MqttLink", Link)
    config = json.loads(lifecycle.config.read_text())
    config["mqtt"] = {"host": "broker.invalid"}
    lifecycle.config.write_text(json.dumps(config))

    task = asyncio.create_task(server.serve(lifecycle.config))
    await until_healthy(lifecycle.port)
    async with aiohttp.ClientSession(headers=AUTH) as session:
        ws = await session.ws_connect(f"http://127.0.0.1:{lifecycle.port}/ws")
        first = await ws.receive_json()
        assert first["active_app"] is None
        lifecycle.kwin.windows = [{"id": "music", "desktop": COUCHSIDE, "active": True}]
        lifecycle.kwin.changed()  # what KWin's monitor does on a change
        release.set()
        for _ in range(300):
            if len(attempts) >= 2:
                break
            await asyncio.sleep(0.01)
        update = await asyncio.wait_for(ws.receive_json(), 5)
        assert update["active_app"] == "couchside"
        os.kill(os.getpid(), signal.SIGTERM)
        closing = await asyncio.wait_for(ws.receive(), 5)
        while closing.type == aiohttp.WSMsgType.TEXT:  # state updates still on their way
            closing = await asyncio.wait_for(ws.receive(), 5)
        assert closing.type == aiohttp.WSMsgType.CLOSE and closing.data == 1001
        await asyncio.wait_for(task, 5)
    assert mqtt == ["broker.invalid"] and len(attempts) >= 2
    warnings = [r.getMessage() for r in caplog.records]
    assert "State refresh failed: RuntimeError (unexpected)" in warnings
    assert "Music auto-pause failed: RuntimeError" in warnings
    assert "Speaker hold failed: RuntimeError" in warnings and len(holds) >= 2
    assert "Application volumes failed: RuntimeError" in warnings and len(volumes) >= 2
    assert lifecycle.kwin.closed and lifecycle.system.disconnected


async def test_music_auto_pause_refuses_unexpected_arguments(bridge):
    b, _ = bridge
    with pytest.raises(BridgeError, match="Unexpected command arguments") as caught:
        await b.execute(dict(id="m", command="set_music_auto_pause", enabled=True, app="couchside"))
    assert caught.value.code == "invalid_request"


async def test_the_service_holds_the_speaker_while_a_video_app_is_in_front(lifecycle):  # noqa: F811
    state = lifecycle.config.parent / "sendspin/.local/state/couchside"
    state.mkdir(parents=True)
    hold = state / "sendspin.hold"
    hold.write_text('{"until": 1, "reason": "stremio"}')  # left by a bridge that crashed

    async def until(condition):
        for _ in range(1000):
            if condition():
                return
            await asyncio.sleep(0.01)
        raise AssertionError("never happened")

    task = asyncio.create_task(server.serve(lifecycle.config))
    await until_healthy(lifecycle.port)
    await until(lambda: not hold.exists())  # nothing in front at start: the leftover goes
    async with aiohttp.ClientSession(headers=AUTH) as session:
        ws = await session.ws_connect(f"http://127.0.0.1:{lifecycle.port}/ws")
        assert (await ws.receive_json())["speaker_hold"] == {"held": False, "reason": None}
        lifecycle.kwin.windows = [{"id": "tv", "desktop": "rocks.shy.VacuumTube", "active": True}]
        lifecycle.kwin.changed()
        await until(hold.exists)
        assert json.loads(hold.read_text())["reason"] == "vacuumtube"
        update = await asyncio.wait_for(ws.receive_json(), 5)
        while update["speaker_hold"] != {"held": True, "reason": "vacuumtube"}:
            update = await asyncio.wait_for(ws.receive_json(), 5)
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(task, 5)
    assert not hold.exists()  # the speaker comes back with the bridge gone
