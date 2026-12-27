import asyncio
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.local import CONTROL_COMMANDS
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


# --- the results of a search --------------------------------------------------------------

AUTH = {"Authorization": "Bearer " + "a" * 48}
RESULTS = [
    {"video_id": VIDEO, "title": "Second thoughts", "channel": "A Channel"},
    {"video_id": "-_abcdefghi", "title": "", "channel": "Ünïcode ✓"},
    {"video_id": "zzzzzzzzzzz", "title": "\U0001f431" + "t" * 199, "channel": "c" * 200},
]
SEARCH = {"id": "s1", "command": "search_results", "app": "vacuumtube"}


class Peer:
    """VacuumTube behind its real socket, with a search on screen; keeps the requests it gets."""

    def __init__(self):
        self.capabilities, self.requests = ["pause", "search_results"], []
        self.reply = {"query": "cats", "results": RESULTS}
        self.error = None

    async def serve(self, reader, writer):
        request = json.loads(await reader.readline())
        self.requests.append(request)
        response = {"id": request["id"], "ok": True, "result": self.reply}
        if request["command"] == "get_state":
            response["result"] = {
                "protocol": 1,
                "ready": True,
                "content_types": ["video", "search"],
                "capabilities": self.capabilities,
                "media": {"state": "idle"},
            }
        elif self.error:
            response = {"id": request["id"], "ok": False, "error": self.error}
        writer.write(json.dumps(response).encode() + b"\n")
        await writer.drain()
        writer.close()


@pytest.fixture
async def searched(bridge):
    b, http = bridge
    peer = Peer()
    with tempfile.TemporaryDirectory(prefix="vt-", dir="/tmp") as directory:
        path = Path(directory) / "vacuumtube.sock"
        server = await asyncio.start_unix_server(peer.serve, path=path)
        path.chmod(0o600)
        b.vacuumtube = VacuumTubeHook(socket_path=path)
        await b.vacuumtube.refresh()
        peer.requests.clear()
        yield b, http, peer
        server.close()
        await server.wait_closed()
    assert b.wm.focused == [] and b.launch_tasks == {}  # read-only, whatever the answer was


def listed(b, app="vacuumtube"):
    return next(entry for entry in b.snapshot()["apps"] if entry["id"] == app)["capabilities"]


async def test_the_search_results_come_back_in_order(searched):
    b, http, peer = searched
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        await ws.send_json(SEARCH)
        reply = await asyncio.wait_for(ws.receive_json(), 5)
    assert reply == {
        "type": "result",
        "id": "s1",
        "ok": True,
        "result": {"app": "vacuumtube", "query": "cats", "results": RESULTS},
    }
    assert [request["command"] for request in peer.requests] == ["get_state", "list_results"]
    assert set(peer.requests[1]) == {"id", "command"}
    assert "search_results" in listed(b)
    assert "search_results" not in CONTROL_COMMANDS


async def test_only_youtube_lists_the_ability(bridge):
    b, _ = bridge
    b.vacuumtube, b.stremio = hook(), hook()
    for app in (b.vacuumtube, b.stremio):
        app.state["capabilities"].append("search_results")
    assert "search_results" in listed(b) and "search_results" not in listed(b, "stremio")


async def test_without_a_search_on_screen_there_is_nothing_to_select(searched):
    _, http, peer = searched
    peer.capabilities = ["pause"]
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        await ws.send_json(SEARCH)
        # The read found that the search has gone, which other clients must hear too.
        state, reply = [await asyncio.wait_for(ws.receive_json(), 5) for _ in range(2)]
    assert "search_results" not in next(a for a in state["apps"] if a["id"] == "vacuumtube")["capabilities"]
    assert reply["error"] == {"code": "unsupported", "message": "No selectable results are on screen"}
    assert [request["command"] for request in peer.requests] == ["get_state"]


async def test_a_vacuumtube_that_has_closed_has_no_results(searched):
    b, _, peer = searched
    b.vacuumtube.socket_path = b.vacuumtube.socket_path.with_name("gone.sock")
    with pytest.raises(BridgeError, match="No selectable results") as refused:
        await b.execute(SEARCH)
    assert refused.value.code == "unsupported" and peer.requests == []


def row(**changes):
    return {"query": "cats", "results": [RESULTS[0], {**RESULTS[0], **changes}]}


@pytest.mark.parametrize(
    "reply",
    [
        ["cats"],
        {"results": RESULTS},
        {"query": 7, "results": RESULTS},
        {"query": "q" * 201, "results": RESULTS},
        {"query": "two\nlines", "results": RESULTS},
        {"query": "half \ud83d", "results": RESULTS},
        {"query": "cats"},
        {"query": "cats", "results": {"0": RESULTS[0]}},
        {"query": "cats", "results": [RESULTS[0]] * 13},
        {"query": "cats", "results": ["M7lc1UVf-VE"]},
        {"query": "cats", "results": [{"video_id": VIDEO, "title": "No channel"}]},
        row(video_id=7),
        row(video_id=VIDEO + "x"),
        row(video_id=VIDEO + "\n"),
        row(video_id="../../../etc"),
        row(title=None),
        row(title="t" * 201),
        row(title="two\nlines"),
        row(channel=["A"]),
        row(channel="c" * 201),
        row(channel="bell\x07"),
        row(channel="c1\x85"),
        row(title="half \ud800"),
        row(channel="\udfff half"),
        row(title="x" * 70000),  # longer than the bridge reads
    ],
)
async def test_a_malformed_answer_is_refused(searched, reply):
    b, _, peer = searched
    peer.reply = reply
    with pytest.raises(BridgeError) as refused:
        await b.execute(SEARCH)
    assert refused.value.code == "invalid_response"


async def test_twelve_results_are_the_most_and_unknown_keys_stay_out(searched):
    b, _, peer = searched
    peer.reply = {"query": "q" * 200, "results": [{**RESULTS[0], "url": "https://x"}] * 12, "more": True}
    result = await b.execute(SEARCH)
    assert result == {"app": "vacuumtube", "query": "q" * 200, "results": [RESULTS[0]] * 12}


@pytest.mark.parametrize(
    "code,expected,message",
    [
        ("unsupported", "unsupported", "No selectable results are on screen"),
        ("not_ready", "not_ready", "VacuumTube is not ready"),
        ("busy", "invalid_response", "Invalid VacuumTube search results"),
        ("internal", "invalid_response", "Invalid VacuumTube search results"),
        ("made\nup", "invalid_response", "Invalid VacuumTube search results"),
        (7, "invalid_response", "Invalid VacuumTube search results"),
        (["unsupported"], "invalid_response", "Invalid VacuumTube search results"),
    ],
)
async def test_a_refusal_of_the_app_reaches_the_client_in_the_bridges_words(
    searched, code, expected, message
):
    _, http, peer = searched
    peer.error = {"code": code, "message": "text of the app", "origin": "https://example.org"}
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        await ws.send_json(SEARCH)
        reply = await asyncio.wait_for(ws.receive_json(), 5)
    assert reply["error"] == {"code": expected, "message": message}


async def test_a_bridge_side_failure_keeps_its_own_error(searched):
    b, _, _ = searched
    real = b.vacuumtube.transport

    async def transport(payload):
        if json.loads(payload)["command"] == "list_results":
            raise BridgeError("not_ready", "VacuumTube control endpoint is unavailable")
        return await real(payload)

    b.vacuumtube.transport = transport
    with pytest.raises(BridgeError, match="endpoint is unavailable") as refused:
        await b.execute(SEARCH)
    assert refused.value.code == "not_ready"


@pytest.mark.parametrize("app", ["stremio", "flimmer", "couchside", "nope", None, ["vacuumtube"]])
async def test_another_app_has_no_search_results(searched, app):
    b, _, peer = searched
    b.stremio = hook()
    b.stremio.state["capabilities"].append("search_results")
    with pytest.raises(BridgeError) as refused:
        await b.execute({**SEARCH, "app": app})
    assert refused.value.code == "unsupported" and peer.requests == []
    b.stremio.control.assert_not_awaited()


async def test_search_results_without_the_hook_or_with_arguments(bridge):
    b, _ = bridge
    with pytest.raises(BridgeError) as refused:
        await b.execute(SEARCH)
    assert refused.value.code == "unsupported"
    with pytest.raises(BridgeError) as refused:
        await b.execute({**SEARCH, "query": "dogs"})
    assert refused.value.code == "invalid_request"
