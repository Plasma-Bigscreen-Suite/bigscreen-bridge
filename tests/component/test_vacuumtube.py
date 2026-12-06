import asyncio
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.vacuumtube import VacuumTubeHook

VIDEO = "M7lc1UVf-VE"


def hook():
    return SimpleNamespace(
        enabled=True,
        content_types=["video"],
        refresh=AsyncMock(),
        state={
            "ready": True,
            "capabilities": ["pause", "seek"],
            "media": {
                "state": "playing",
                "type": "video",
                "title": "YouTube test",
                "content_id": VIDEO,
                "video_id": VIDEO,
                "duration": 100,
                "position": 5,
                "poster": f"https://i.ytimg.com/vi/{VIDEO}/hqdefault.jpg",
                "updated_at": "2026-11-16T18:00:00Z",
            },
        },
        open=AsyncMock(return_value={"delivery": "video_selected"}),
        control=AsyncMock(return_value={"delivery": "player_called"}),
    )


async def test_the_navigation_view_is_in_the_snapshot(bridge):
    b, _ = bridge
    b.vacuumtube = hook()
    b.vacuumtube.state["view"] = {"type": "search", "id": "cats"}
    app = next(a for a in b.snapshot()["apps"] if a["id"] == "vacuumtube")
    assert app["view"] == {"type": "search", "id": "cats"}
    assert app["state"] == "playing"
    b.vacuumtube.state.pop("view")
    assert "view" not in next(a for a in b.snapshot()["apps"] if a["id"] == "vacuumtube")


async def test_unadvertised_youtube_content_does_not_focus(bridge):
    b, _ = bridge
    b.vacuumtube = hook()
    for extra in (
        {"content_id": "https://example.org"},
        {"content_type": "search", "content_id": "cats"},
        {"resume": False},
    ):
        request = dict(id="bad", command="open", app="vacuumtube", content_type="video", content_id=VIDEO)
        request.update(extra)
        with pytest.raises(BridgeError):
            await b.execute(request)
    b.vacuumtube.open.assert_not_awaited()
    assert not b.wm.focused


async def test_private_socket_round_trip_and_metadata():
    # macOS pytest paths exceed AF_UNIX's address limit.
    directory = tempfile.TemporaryDirectory(prefix="vt-", dir="/tmp")
    tmp_path = Path(directory.name)  # already 0700: TemporaryDirectory makes it private
    socket_path = tmp_path / "vacuumtube.sock"

    async def serve(reader, writer):
        request = json.loads(await reader.readline())
        response = {
            "id": request["id"],
            "ok": True,
            "result": {
                "protocol": 1,
                "ready": True,
                "content_types": ["video"],
                "capabilities": ["pause"],
                "media": {
                    "state": "playing",
                    "video_id": VIDEO,
                    "title": "Actual player",
                    "thumbnail": "file:///private",
                },
            },
        }
        writer.write(json.dumps(response).encode() + b"\n")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_unix_server(serve, path=socket_path)
    socket_path.chmod(0o600)
    try:
        native = VacuumTubeHook(socket_path=socket_path)
        await native.refresh()
        assert native.enabled and native.state["ready"]
        assert native.state["media"]["content_id"] == VIDEO
        assert native.state["media"]["poster"] == f"https://i.ytimg.com/vi/{VIDEO}/hqdefault.jpg"
        socket_path.chmod(0o666)
        with pytest.raises(BridgeError, match="not private"):
            await native.request("get_state")
    finally:
        server.close()
        await server.wait_closed()
        directory.cleanup()


async def test_a_socket_that_never_answers_is_not_ready():
    directory = tempfile.TemporaryDirectory(prefix="vt-", dir="/tmp")
    socket_path = Path(directory.name) / "vacuumtube.sock"
    hung = asyncio.Event()

    async def serve(reader, writer):
        await reader.readline()
        await hung.wait()  # takes the request, never replies
        writer.close()  # Python 3.12's wait_closed() waits for every connection

    server = await asyncio.start_unix_server(serve, path=socket_path)
    socket_path.chmod(0o600)
    try:
        native = VacuumTubeHook(socket_path=socket_path)
        native.timeout = 0.1
        with pytest.raises(BridgeError) as refused:
            await native.request("get_state")
        assert refused.value.code == "not_ready"
    finally:
        hung.set()
        server.close()
        await server.wait_closed()
        directory.cleanup()


async def test_missing_and_symlink_socket_are_unavailable(tmp_path):
    tmp_path.chmod(0o700)
    native = VacuumTubeHook(socket_path=tmp_path / "missing.sock")
    await native.refresh()
    assert native.state is None
    target = tmp_path / "regular"
    target.write_text("never treat files as a control endpoint")
    os.symlink(target, tmp_path / "link.sock")
    native.socket_path = tmp_path / "link.sock"
    with pytest.raises(BridgeError):
        await native.request("get_state")
