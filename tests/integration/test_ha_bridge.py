import asyncio
import importlib.util
import os
from pathlib import Path

import aiohttp
import pytest
from bigscreen_bridge.adapters import APPS

# Load the transport client without importing Home Assistant's integration package.
spec = importlib.util.spec_from_file_location(
    "bridge_client",
    Path(os.environ.get("BIGSCREEN_INTEGRATION", Path(__file__).resolve().parents[3] / "ha-bigscreen-bridge"))
    / "custom_components/bigscreen_bridge/client.py",
)
client_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client_module)


async def test_client_commands_push_disconnect_and_reconnect(bridge):
    b, http = bridge
    states = []
    pushed = asyncio.Event()
    disconnected = asyncio.Event()

    def on_state(state):
        states.append(state)
        pushed.set()

    async with aiohttp.ClientSession() as session:
        client = client_module.BridgeClient(
            session, str(http.make_url("")), "a" * 48, on_state, disconnected.set
        )
        initial = await client.connect()
        assert initial["device_id"] == "test-device"
        assert len((await client.command("browse"))["items"]) == 4
        b.wm.windows = [{"id": "new", "desktop": APPS[3].flatpak, "active": True}]
        await b.notify()
        await asyncio.wait_for(pushed.wait(), 1)
        assert states[-1]["active_app"] == "vacuumtube"
        await next(iter(b.clients)).close()
        await asyncio.wait_for(disconnected.wait(), 1)
        await client.close()
        client.on_disconnect = disconnected.set
        assert (await client.connect())["active_app"] == "vacuumtube"
        await client.close()


@pytest.mark.parametrize(
    "url",
    ["file:///etc/passwd", "http://user:pass@tv", "http://tv/ws", "http://tv?token=x", "http://tv:99999"],
)
def test_reject_unsafe_bridge_addresses(url):
    with pytest.raises(ValueError):
        client_module.validate_url(url)
