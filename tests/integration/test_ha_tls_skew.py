"""Pairing with a bridge that offers pinned TLS, for both integrations the bridge meets in practice.

An integration from before pinned TLS ignores the `tls_port` TXT key, `/health`'s `tls_port`,
the snapshot's `tls` and the `/pair` reply's `tls`, and pairs in plaintext. One with TLS support
pairs over TLS, pinned to the certificate the bridge offers, and never falls back to plaintext
when the advertised TLS port does not answer (contracts.md section 12). The TLS listener is real,
on an ephemeral port, with a certificate made by the bridge's own code.
"""

import aiohttp
import pytest
from aiohttp import web
from bigscreen_bridge import pairing, tls
from bigscreen_bridge.pairing import Pairing
from bigscreen_bridge.server import application
from custom_components.bigscreen_bridge import client as integration_client
from test_ha_config_flow import announcement, flow

# The integration under test pins certificates (ha-bigscreen-bridge with pinned TLS) or not (older).
PINS = hasattr(integration_client, "probe")
CODE = "2222-2222"  # every character of every code is "2" in these tests


@pytest.fixture
async def offering_tls(bridge, tmp_path, monkeypatch, unused_tcp_port_factory):
    """The `bridge` fixture, also served over TLS on its own ephemeral port, as serve() does."""
    monkeypatch.setattr(pairing.secrets, "choice", lambda alphabet: "2")
    b, http = bridge
    b.pairing = Pairing(tmp_path / "clients.json")
    identity = await tls.identity(tmp_path)
    port = unused_tcp_port_factory()
    runner = web.AppRunner(application(b))
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port, ssl_context=identity.context).start()
    b.tls = {"port": port, "fingerprint": identity.fingerprint}
    yield b, http
    await runner.cleanup()


def check_entry(created, b, http):
    """The entry an integration made: pinned over TLS when it can, plaintext as before when not."""
    assert created["type"] == "create_entry" and b.pairing.accepts(created["data"]["token"])
    if PINS:
        assert created["data"]["url"] == f"https://127.0.0.1:{b.tls['port']}"
        assert created["data"]["tls_fingerprint"] == b.tls["fingerprint"]
    else:
        assert created["data"]["url"] == str(http.make_url("")).rstrip("/")
        assert "tls_fingerprint" not in created["data"]


async def test_pairing_by_address_with_a_tls_bridge(coordinator, offering_tls):
    b, http = offering_tls
    assert (await (await http.get("/health")).json())["tls_port"] == b.tls["port"]
    f = flow(coordinator.hass)
    created = await f.async_step_user({"url": str(http.make_url("")).rstrip("/"), "code": CODE})
    check_entry(created, b, http)


async def test_pairing_from_an_announcement_with_a_tls_port(coordinator, offering_tls):
    b, http = offering_tls
    f = flow(coordinator.hass)
    form = await f.async_step_zeroconf(announcement(http, tls_port=str(b.tls["port"])))
    assert form["step_id"] == "pair"
    f.context["unique_id"] = "test-device"
    created = await f.async_step_pair({"code": CODE})
    check_entry(created, b, http)


async def test_an_older_client_pairs_in_plaintext_with_a_tls_bridge(offering_tls):
    """The protocol as integrations before pinned TLS speak it, whichever integration is checked out."""
    b, http = offering_tls
    reply = await http.post("/pair", json={"code": CODE, "name": "Home Assistant"})
    body = await reply.json()
    assert reply.status == 200 and body["tls"] == b.tls  # an extra key older clients ignore
    async with http.ws_connect("/ws", headers={"Authorization": "Bearer " + body["token"]}) as ws:
        state = await ws.receive_json()
    assert state["type"] == "state" and state["protocol"] == 1 and state["tls"] == b.tls


async def test_an_advertised_tls_port_that_does_not_answer(
    coordinator, bridge, tmp_path, monkeypatch, unused_tcp_port
):
    """Nothing listens on the advertised port: a pinning integration refuses rather than pairing in
    plaintext (and the code stays unused); an older one never looks at the port and pairs."""
    monkeypatch.setattr(pairing.secrets, "choice", lambda alphabet: "2")
    b, http = bridge
    b.pairing = Pairing(tmp_path / "clients.json")
    b.tls = {"port": unused_tcp_port, "fingerprint": "ab" * 32}
    f = flow(coordinator.hass)
    result = await f.async_step_user({"url": str(http.make_url("")).rstrip("/"), "code": CODE})
    if PINS:
        assert result["type"] == "form" and result["errors"]["base"] == "cannot_connect"
        assert b.pairing.clients == [] and b.pairing.public()["code"] == CODE
    else:
        assert result["type"] == "create_entry" and b.pairing.accepts(result["data"]["token"])


async def test_the_tls_listener_refuses_a_client_pinned_elsewhere(offering_tls):
    b, _ = offering_tls
    async with aiohttp.ClientSession() as session:
        with pytest.raises(aiohttp.ServerFingerprintMismatch):
            await session.get(
                f"https://127.0.0.1:{b.tls['port']}/health", ssl=aiohttp.Fingerprint(bytes.fromhex("cd" * 32))
            )
