from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bigscreen_bridge.adapters import APPS, BridgeError


def hook():
    return SimpleNamespace(
        enabled=True,
        content_types=["movie", "series", "episode"],
        refresh=AsyncMock(),
        state={
            "ready": True,
            "capabilities": ["play", "pause", "stop", "seek"],
            "media": {
                "state": "playing",
                "title": "Episode",
                "type": "series",
                "episode": "S02E03 — Title",
                "position": 42,
                "duration": 120,
                "poster": "https://example.org/poster.jpg",
                "updated_at": "2026-11-16T12:00:00Z",
                "content_id": "tt123",
            },
        },
        open=AsyncMock(return_value={"delivery": "detail", "type": "movie", "id": "tt123"}),
        control=AsyncMock(return_value={"command": "pause"}),
    )


async def test_stremio_snapshot_and_controls(bridge):
    b, _ = bridge
    b.stremio = hook()
    b.wm.windows = [{"id": "stremio", "desktop": APPS[1].flatpak, "active": True}]
    state = b.snapshot()
    app = next(a for a in state["apps"] if a["id"] == "stremio")
    assert app["state"] == "playing" and app["media"]["title"] == "Episode"
    assert app["capabilities"] == ["focus", "play", "pause", "stop", "seek"]
    await b.execute({"id": "pause", "command": "pause", "app": "stremio"})
    b.stremio.control.assert_awaited_once_with("pause", "pause")
    result = await b.execute(
        {"id": "movie", "command": "open", "app": "stremio", "content_type": "movie", "content_id": "tt123"}
    )
    assert result["delivery"] == "detail"
    b.stremio.open.assert_awaited_once_with("movie", "movie", "tt123", False)
    b.stremio.state["media"] = {"state": "idle"}
    assert next(a for a in b.snapshot()["apps"] if a["id"] == "stremio")["capabilities"] == ["focus"]


async def test_stremio_bad_content_and_seek_never_touch_player(bridge):
    b, _ = bridge
    b.stremio = hook()
    for req in [
        dict(id="one", command="open", app="stremio", content_type="movie", content_id="https://evil"),
        dict(id="two", command="seek", app="stremio", position=-1),
    ]:
        with pytest.raises(BridgeError):
            await b.execute(req)
    b.stremio.control.assert_not_awaited()
    b.stremio.open.assert_not_awaited()
    assert not b.wm.focused
