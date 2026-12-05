import json

import pytest
from bigscreen_bridge.adapters import APPS, BridgeError
from bigscreen_bridge.config import load_config
from bigscreen_bridge.open_link import open_uri


async def test_dispatch_and_app_scope_before_focus(bridge):
    b, _ = bridge
    b.wm.windows = [{"id": "music", "desktop": APPS[0].flatpak, "active": True}]
    assert await b.execute(dict(id="focus", command="open_uri", uri="bigscreen://couchside")) == {
        "app": "couchside"
    }
    b.wm.focused.clear()
    with pytest.raises(BridgeError):
        await b.execute(
            dict(id="wrong-app", command="open_uri", uri="bigscreen://couchside", app="vacuumtube")
        )
    with pytest.raises(BridgeError):
        await b.execute(dict(id="unsafe", command="open_uri", uri="http://example.org"))
    assert not b.wm.focused


def private_config(tmp_path, **extra):
    tmp_path.chmod(0o700)
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"token": "a" * 48, "device_id": "test-device", **extra}))
    path.chmod(0o600)
    return path


def test_private_configuration_rejects_readable_files_and_symlinks(tmp_path):
    path = private_config(tmp_path)
    assert load_config(path)["device_id"] == "test-device"
    path.chmod(0o644)
    with pytest.raises(ValueError, match="private"):
        load_config(path)
    path.chmod(0o600)
    link = tmp_path / "linked.json"
    link.symlink_to(path)
    with pytest.raises(ValueError):
        load_config(link)
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError):
        load_config(path)


@pytest.mark.parametrize(
    "fields",
    [{"token": "short"}, {"token": 48}, {"device_id": ""}, {"device_id": "x" * 129}, {"device_id": None}],
)
def test_private_configuration_needs_a_bounded_token_and_device_id(tmp_path, fields):
    with pytest.raises(ValueError, match="device ID"):
        load_config(private_config(tmp_path, **fields))


def test_private_configuration_must_be_an_object(tmp_path):
    path = private_config(tmp_path)
    path.write_text("[]")
    with pytest.raises(ValueError, match="device ID"):
        load_config(path)


@pytest.mark.parametrize("port", [0, 65536, True, "8765"])
def test_private_configuration_port_validation(tmp_path, port):
    with pytest.raises(ValueError, match="port"):
        load_config(private_config(tmp_path, port=port))


async def test_uri_client_uses_real_authenticated_websocket(bridge, tmp_path):
    b, client = bridge
    b.wm.windows = [{"id": "music", "desktop": APPS[0].flatpak, "active": True}]
    path = private_config(tmp_path, host="127.0.0.1", port=client.server.port)
    assert await open_uri("bigscreen://couchside", path) == {"app": "couchside"}
    assert b.wm.focused == ["music"]
