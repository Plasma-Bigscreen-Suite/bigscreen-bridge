"""A bridge that offers pinned TLS still pairs and serves an integration that knows nothing of it:
the extra `tls_port` TXT key, the `tls` snapshot key, and the `tls` key of the /pair reply are
ignored by clients from before that change."""

import pytest
from bigscreen_bridge import pairing
from bigscreen_bridge.pairing import Pairing
from test_ha_config_flow import announcement, flow

TLS = {"port": 8766, "fingerprint": "ab" * 32}


@pytest.fixture
def offering_tls(bridge, tmp_path, monkeypatch):
    monkeypatch.setattr(pairing.secrets, "choice", lambda alphabet: "2")  # the code is 2222-2222
    b, http = bridge
    b.tls = dict(TLS)
    b.pairing = Pairing(tmp_path / "clients.json")
    return b, http


async def test_pairing_by_address_with_a_tls_bridge(coordinator, offering_tls):
    b, http = offering_tls
    assert (await (await http.get("/health")).json())["tls_port"] == 8766
    f = flow(coordinator.hass)
    url = str(http.make_url("")).rstrip("/")
    created = await f.async_step_user({"url": url, "code": "2222-2222"})
    assert created["type"] == "create_entry" and b.pairing.accepts(created["data"]["token"])


async def test_pairing_from_an_announcement_with_a_tls_port(coordinator, offering_tls):
    b, http = offering_tls
    f = flow(coordinator.hass)
    form = await f.async_step_zeroconf(announcement(http, tls_port="8766"))
    assert form["step_id"] == "pair"
    f.context["unique_id"] = "test-device"
    created = await f.async_step_pair({"code": "2222-2222"})
    assert created["type"] == "create_entry" and b.pairing.accepts(created["data"]["token"])
