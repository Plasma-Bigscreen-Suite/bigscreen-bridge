"""The bridge's TLS listener and the certificate clients pin: real handshakes against serve()."""

import asyncio
import hashlib
import json
import logging
import os
import signal
import socket
import ssl
import stat

import aiohttp
import pytest
from bigscreen_bridge import discovery, pairing, server, tls
from bigscreen_bridge.config import load_config
from test_deep_links import private_config
from test_service_edges import lifecycle, until_healthy  # noqa: F401  (the fixture)

AUTH = {"Authorization": "Bearer " + "a" * 48}
CODE = "2222-2222"  # every character of every code is "2" in these tests


def der_fingerprint(folder):
    pem = (folder / tls.CERTIFICATE).read_text()
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()


async def probe(port):
    """The pairing-time probe of the spec: the certificate offered, nothing sent."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    _, writer = await asyncio.open_connection("127.0.0.1", port, ssl=context)
    try:
        return hashlib.sha256(writer.get_extra_info("ssl_object").getpeercert(binary_form=True)).hexdigest()
    finally:
        writer.close()
        await writer.wait_closed()


def pinned(fingerprint):
    return aiohttp.Fingerprint(bytes.fromhex(fingerprint))


# -- the certificate on disk -----------------------------------------------------


async def test_a_certificate_is_made_once_with_a_private_key_and_kept(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="bigscreen_bridge")
    made = await tls.identity(tmp_path)
    assert made is not None and len(made.fingerprint) == 64 and made.fingerprint == der_fingerprint(tmp_path)
    assert int(made.fingerprint, 16) >= 0 and made.fingerprint == made.fingerprint.lower()
    assert stat.S_IMODE(os.stat(tmp_path / tls.KEY).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(tmp_path / tls.CERTIFICATE).st_mode) == 0o644
    assert "Making the bridge's TLS certificate" in caplog.text
    assert sorted(p.name for p in tmp_path.iterdir()) == [tls.CERTIFICATE, tls.KEY]  # no work folder left
    before = (tmp_path / tls.KEY).stat().st_mtime_ns, (tmp_path / tls.CERTIFICATE).read_bytes()
    caplog.clear()
    again = await tls.identity(tmp_path)  # the next start
    assert again.fingerprint == made.fingerprint
    assert ((tmp_path / tls.KEY).stat().st_mtime_ns, (tmp_path / tls.CERTIFICATE).read_bytes()) == before
    assert "Making" not in caplog.text


@pytest.mark.parametrize("damage", ["certificate", "key", "other key", "link", "missing key"])
async def test_an_unusable_certificate_is_replaced(tmp_path, caplog, damage):
    first = await tls.identity(tmp_path)
    if damage == "certificate":
        (tmp_path / tls.CERTIFICATE).write_text("-----BEGIN CERTIFICATE-----\nnot base64\n")
    elif damage == "key":
        (tmp_path / tls.KEY).write_text("garbage")
    elif damage == "other key":
        other = tmp_path / "other"
        other.mkdir()
        await tls.identity(other)
        (tmp_path / tls.KEY).write_bytes((other / tls.KEY).read_bytes())
        (tmp_path / tls.KEY).chmod(0o600)
    elif damage == "link":
        (tmp_path / "elsewhere.crt").write_text((tmp_path / tls.CERTIFICATE).read_text())
        (tmp_path / tls.CERTIFICATE).unlink()
        (tmp_path / tls.CERTIFICATE).symlink_to(tmp_path / "elsewhere.crt")
    else:
        (tmp_path / tls.KEY).unlink()
    caplog.set_level(logging.WARNING, logger="bigscreen_bridge")
    replaced = await tls.identity(tmp_path)
    assert replaced is not None and replaced.fingerprint != first.fingerprint
    assert replaced.fingerprint == der_fingerprint(tmp_path)
    assert not (tmp_path / tls.CERTIFICATE).is_symlink()
    assert stat.S_IMODE(os.stat(tmp_path / tls.KEY).st_mode) == 0o600
    assert "certificate is unusable" in caplog.text and "must pair again" in caplog.text


async def test_a_key_readable_by_others_is_restricted_not_replaced(tmp_path, caplog):
    first = await tls.identity(tmp_path)
    (tmp_path / tls.KEY).chmod(0o644)
    caplog.set_level(logging.WARNING, logger="bigscreen_bridge")
    again = await tls.identity(tmp_path)
    assert again.fingerprint == first.fingerprint
    assert stat.S_IMODE(os.stat(tmp_path / tls.KEY).st_mode) == 0o600
    assert "restricting it to this user" in caplog.text


async def test_without_openssl_there_is_no_tls(tmp_path, monkeypatch, caplog):
    (tmp_path / "bin").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    caplog.set_level(logging.WARNING, logger="bigscreen_bridge")
    assert await tls.identity(tmp_path / "bin") is None
    assert "TLS is unavailable, serving plaintext only: FileNotFoundError" in caplog.text
    failing = tmp_path / "bin" / "openssl"
    failing.write_text("#!/bin/sh\nexit 1\n")
    failing.chmod(0o755)
    assert await tls.identity(tmp_path / "bin") is None
    assert "serving plaintext only: BridgeError" in caplog.text
    assert sorted(p.name for p in (tmp_path / "bin").iterdir()) == ["openssl"]  # nothing half-made


def test_the_tls_port_follows_the_configuration():
    assert tls.tls_port({}) == 8766
    assert tls.tls_port({"port": 9000}) == 9001
    assert tls.tls_port({"port": 65535}) == 65534
    assert tls.tls_port({"port": 9000, "tls_port": 443}) == 443
    assert tls.tls_port({"tls": False, "tls_port": 443}) is None


@pytest.mark.parametrize(
    "fields", [{"tls": "no"}, {"tls_port": 0}, {"tls_port": "8766"}, {"tls_port": True}, {"tls_port": 8765}]
)
def test_a_bad_tls_setting_is_refused(tmp_path, fields):
    with pytest.raises(ValueError, match="tls"):
        load_config(private_config(tmp_path, port=8765, **fields))


def test_good_tls_settings_load(tmp_path):
    assert load_config(private_config(tmp_path, tls=False))["tls"] is False
    assert load_config(private_config(tmp_path, tls_port=8443))["tls_port"] == 8443


def test_the_announcement_carries_the_tls_port_only_when_given():
    config = {"device_id": "0123456789abcdef", "name": "TV", "host": "0.0.0.0", "port": 8765}
    assert b"tls_port=8766" in discovery.service_record(config, "tv", 8766)["txt"]
    assert not any(entry.startswith(b"tls_port") for entry in discovery.service_record(config, "tv")["txt"])


# -- the running bridge ------------------------------------------------------------


@pytest.fixture
def fixed_codes(monkeypatch):
    monkeypatch.setattr(pairing.secrets, "choice", lambda alphabet: "2")


async def started(lifecycle):  # noqa: F811
    task = asyncio.create_task(server.serve(lifecycle.config))
    await until_healthy(lifecycle.port)
    return task


async def stopped(task):
    os.kill(os.getpid(), signal.SIGTERM)
    await asyncio.wait_for(task, 5)


async def test_a_pinned_client_pairs_and_connects_and_an_old_client_still_works(lifecycle, fixed_codes):  # noqa: F811
    task = await started(lifecycle)
    try:
        fingerprint = der_fingerprint(lifecycle.config.parent)
        assert lifecycle.advertised == {"tls_port": lifecycle.tls_port}
        secure = f"https://127.0.0.1:{lifecycle.tls_port}"
        async with aiohttp.ClientSession() as session:
            async with session.get(f"http://127.0.0.1:{lifecycle.port}/health") as reply:
                assert await reply.json() == {"ok": True, "protocol": 1, "tls_port": lifecycle.tls_port}
            async with session.get(secure + "/health", ssl=pinned(fingerprint)) as reply:
                assert reply.status == 200 and (await reply.json())["tls_port"] == lifecycle.tls_port
            assert await probe(lifecycle.tls_port) == fingerprint  # what a client pins at pairing
            async with session.post(
                secure + "/pair", json={"code": CODE, "name": "Home Assistant"}, ssl=pinned(fingerprint)
            ) as reply:
                body = await reply.json()
            assert reply.status == 200 and body["device_id"] == "test-device"
            assert body["tls"] == {"port": lifecycle.tls_port, "fingerprint": fingerprint}
            headers = {"Authorization": "Bearer " + body["token"]}
            async with session.ws_connect(secure + "/ws", headers=headers, ssl=pinned(fingerprint)) as ws:
                state = await ws.receive_json()
                assert state["device_id"] == "test-device"
                assert state["tls"] == {"port": lifecycle.tls_port, "fingerprint": fingerprint}
            # An integration from before this change: plaintext, no pin, unknown keys ignored.
            async with session.ws_connect(f"http://127.0.0.1:{lifecycle.port}/ws", headers=AUTH) as ws:
                assert (await ws.receive_json())["type"] == "state"
    finally:
        await stopped(task)


async def test_a_client_pinned_to_another_certificate_sends_nothing(lifecycle, caplog):  # noqa: F811
    caplog.set_level(logging.INFO, logger="aiohttp.access")
    task = await started(lifecycle)
    try:
        secure = f"https://127.0.0.1:{lifecycle.tls_port}"
        right = der_fingerprint(lifecycle.config.parent)
        wrong = hashlib.sha256(b"another television").hexdigest()
        async with aiohttp.ClientSession() as session:
            await (await session.get(secure + "/health", ssl=pinned(right))).release()
            await asyncio.sleep(0.1)
            served = [r.getMessage() for r in caplog.records if r.name == "aiohttp.access"]
            assert "GET /health" in served[-1]  # access lines are written, so their absence counts
            with pytest.raises(aiohttp.ServerFingerprintMismatch):
                await session.ws_connect(secure + "/ws", headers=AUTH, ssl=pinned(wrong))
            with pytest.raises(aiohttp.ServerFingerprintMismatch):
                await session.post(secure + "/pair", json={"code": CODE, "name": "x"}, ssl=pinned(wrong))
            await asyncio.sleep(0.2)
        # The server answered no request after the handshake: the token and code never left.
        assert [r.getMessage() for r in caplog.records if r.name == "aiohttp.access"] == served
    finally:
        await stopped(task)


async def test_the_certificate_survives_a_restart_and_a_new_one_is_refused_by_the_pin(lifecycle):  # noqa: F811
    task = await started(lifecycle)
    first = der_fingerprint(lifecycle.config.parent)
    await stopped(task)
    task = await started(lifecycle)
    try:
        assert der_fingerprint(lifecycle.config.parent) == first
        async with (
            aiohttp.ClientSession() as session,
            session.ws_connect(
                f"https://127.0.0.1:{lifecycle.tls_port}/ws", headers=AUTH, ssl=pinned(first)
            ) as ws,
        ):
            assert (await ws.receive_json())["tls"]["fingerprint"] == first
    finally:
        await stopped(task)
    (lifecycle.config.parent / tls.CERTIFICATE).write_text("corrupt")
    task = await started(lifecycle)
    try:
        replaced = der_fingerprint(lifecycle.config.parent)
        assert replaced != first
        async with aiohttp.ClientSession() as session:
            with pytest.raises(aiohttp.ServerFingerprintMismatch):
                await session.ws_connect(
                    f"https://127.0.0.1:{lifecycle.tls_port}/ws", headers=AUTH, ssl=pinned(first)
                )
    finally:
        await stopped(task)


async def test_a_taken_tls_port_leaves_plaintext_serving(lifecycle, caplog):  # noqa: F811
    caplog.set_level(logging.WARNING, logger="bigscreen_bridge")
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", lifecycle.tls_port))
        taken.listen()
        task = await started(lifecycle)
        try:
            assert await until_healthy(lifecycle.port) == {"ok": True, "protocol": 1}
            assert lifecycle.advertised == {"tls_port": None}
            assert f"TLS port {lifecycle.tls_port} is unavailable, serving plaintext only" in caplog.text
            async with (
                aiohttp.ClientSession() as session,
                session.ws_connect(f"http://127.0.0.1:{lifecycle.port}/ws", headers=AUTH) as ws,
            ):
                assert "tls" not in await ws.receive_json()
        finally:
            await stopped(task)


async def test_tls_can_be_turned_off(lifecycle):  # noqa: F811
    config = json.loads(lifecycle.config.read_text())
    lifecycle.config.write_text(json.dumps({**config, "tls": False}))
    task = await started(lifecycle)
    try:
        assert await until_healthy(lifecycle.port) == {"ok": True, "protocol": 1}
        assert lifecycle.advertised == {"tls_port": None}
        assert not (lifecycle.config.parent / tls.CERTIFICATE).exists()
    finally:
        await stopped(task)
