import asyncio

import aiohttp
import pytest
from bigscreen_bridge.adapters import APPS, BridgeError


async def result(ws):
    while True:
        data = await ws.receive_json()
        if data["type"] == "result":
            return data


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": "Bearer " + "a" * 48, "Origin": "http://untrusted"},
    ],
)
async def test_auth_and_browser_origins(bridge, headers):
    _, http = bridge
    with pytest.raises(aiohttp.WSServerHandshakeError) as exc:
        await http.ws_connect("/ws", headers=headers)
    assert exc.value.status == 401


async def test_health_is_sanitized(bridge):
    _, http = bridge
    response = await http.get("/health")
    assert await response.json() == {"ok": True, "protocol": 1}


async def test_invalid_json_id_and_unsupported_content(bridge):
    b, http = bridge
    async with http.ws_connect("/ws", headers={"Authorization": "Bearer " + "a" * 48}) as ws:
        initial = await ws.receive_json()
        assert initial["active_app"] is None
        for payload in ["{", "[]", '{"command":"focus"}', '{"id":4,"command":"focus"}']:
            await ws.send_str(payload)
            assert (await result(ws))["error"]["code"] == "invalid_request"
        await ws.send_json(
            {"id": "unsupported", "command": "focus", "app": "flimmer", "content": {"channel": "123"}}
        )
        assert (await result(ws))["error"]["code"] == "unsupported"
        assert not b.wm.focused


async def test_existing_window_focus_idempotency_and_identity(bridge):
    b, http = bridge
    b.wm.windows = [{"id": "existing", "desktop": "io.github.shreyasajj.StremioTV.desktop"}]
    async with http.ws_connect("/ws", headers={"Authorization": "Bearer " + "a" * 48}) as ws:
        await ws.receive_json()
        payload = {"id": "same", "command": "focus", "app": "stremio"}
        await ws.send_json(payload)
        ack = await result(ws)
        assert ack["ok"] and ack["id"] == "same"
        await ws.send_json(payload)
        assert await result(ws) == ack
        assert b.wm.focused == ["existing"]
        assert b.snapshot()["active_app"] == "stremio"
        await ws.send_json({**payload, "app": "flimmer"})
        assert (await result(ws))["error"]["code"] == "invalid_request"
        assert b.wm.focused == ["existing"]


async def test_no_playback_capabilities_and_browse(bridge):
    b, _ = bridge
    assert all(a["capabilities"] == ["focus"] for a in b.snapshot()["apps"])
    assert len((await b.execute({"command": "browse"}))["items"]) == 4
    assert not APPS[1].matches({"class": "com.stremio.Stremio"})
    with pytest.raises(BridgeError) as exc:
        await b.execute({"command": "play", "app": "stremio"})
    assert exc.value.code == "unsupported"


async def test_no_launch_without_window_manager(bridge):
    b, _ = bridge
    b.wm.ready.clear()
    with pytest.raises(BridgeError) as exc:
        await b.focus("couchside")
    assert exc.value.code == "window_manager_unavailable"


async def test_no_duplicate_when_process_has_no_window(bridge, monkeypatch):
    b, _ = bridge

    async def running(*argv):
        return APPS[0].flatpak

    monkeypatch.setattr("bigscreen_bridge.server.process", running)
    with pytest.raises(BridgeError, match="no duplicate"):
        await b.focus("couchside")
    assert not b.launch_tasks


async def test_concurrent_launch_waits_for_readiness_once(bridge, monkeypatch):
    b, _ = bridge
    launches = []

    async def processes(*argv):
        return ""

    async def launch(*argv):
        launches.append(argv)
        await asyncio.sleep(0.01)
        b.wm.windows = [{"id": "new", "desktop": APPS[2].flatpak}]

    monkeypatch.setattr("bigscreen_bridge.server.process", processes)
    b.launcher = launch
    await asyncio.gather(b.focus("flimmer"), b.focus("flimmer"))
    assert launches == [("flatpak", "run", APPS[2].flatpak)]
    assert b.wm.focused == ["new", "new"]
