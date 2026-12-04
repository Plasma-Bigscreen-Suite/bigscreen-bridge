import logging
from types import SimpleNamespace

import pytest
from bigscreen_bridge.diagnostics import Recorder
from bigscreen_bridge.mpris import media_state
from bigscreen_bridge.now_playing import choose
from bigscreen_bridge.sendspin import SendspinMonitor, parse_log, parse_sockets, read_port
from bigscreen_bridge.server import significant

HEADER = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
LISTEN_V4 = "   0: 00000000:22E9 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000 0 1\n"
PEER_V4 = "   1: 0B02000A:22E9 140200C0:D3A4 01 00000000:00000000 00:00000000 00000000  1000 0 2\n"
OTHER_PORT = "   2: 0B02000A:1F90 140200C0:D3A5 01 00000000:00000000 00:00000000 00000000  1000 0 3\n"
CLOSING = "   3: 0B02000A:22E9 150200C0:D3A6 06 00000000:00000000 00:00000000 00000000  1000 0 4\n"
# ::ffff:192.0.2.21 connected to [::]:8937
LISTEN_V6 = (
    "   0: 00000000000000000000000000000000:22E9 00000000000000000000000000000000:0000 0A "
    "00000000:00000000 00:00000000 00000000  1000 0 5\n"
)
PEER_V6 = (
    "   1: 0000000000000000FFFF00000B02000A:22E9 0000000000000000FFFF0000150200C0:D3A7 01 "
    "00000000:00000000 00:00000000 00000000  1000 0 6\n"
)


def test_sendspin_media_keeps_music_metadata():
    props = {
        "Metadata": {
            "xesam:title": "Clair de Lune",
            "xesam:artist": ["Claude Debussy", "Ivan Moravec"],
            "xesam:album": "Suite bergamasque",
            "xesam:albumArtist": ["Claude Debussy"],
            "xesam:genre": ["Classical", "Piano"],
            "mpris:artUrl": "http://ma.local:8095/imageproxy?path=x",
        }
    }
    media = media_state(props, rich=True)
    assert media["artist"] == "Claude Debussy, Ivan Moravec"
    assert media["album"] == "Suite bergamasque"
    assert media["album_artist"] == "Claude Debussy"
    assert media["genre"] == "Classical, Piano"
    assert media["image_url"] == "http://ma.local:8095/imageproxy?path=x"
    props["Metadata"]["mpris:artUrl"] = "file:///home/tv/cover.jpg"
    assert "image_url" not in media_state(props, rich=True)


def test_other_players_stay_title_only():
    media = media_state(
        {"Metadata": {"xesam:title": "T", "xesam:artist": ["A"], "mpris:artUrl": "https://x"}}
    )
    assert set(media) == {"title", "content_id"}


def test_socket_table_finds_the_listener_and_music_assistant():
    assert parse_sockets(HEADER + LISTEN_V4 + PEER_V4 + OTHER_PORT + CLOSING, 8937) == (True, ["192.0.2.20"])
    assert parse_sockets(HEADER + LISTEN_V6 + PEER_V6, 8937) == (True, ["192.0.2.21"])
    assert parse_sockets(HEADER + OTHER_PORT, 8937) == (False, [])
    assert parse_sockets(HEADER + "garbage line\n   9: zz:zz yy:yy 01\n", 8937) == (False, [])


def test_log_pairing_state_since_the_last_start():
    text = "\n".join(
        [
            "Starting Sendspin daemon: tv",
            "Pairing required: enter pairing code 111-222 on the server.",
            "Starting Sendspin daemon: tv",
            "Pairing required: enter pairing code 333-444 on the server.",
        ]
    )
    log = parse_log(text)
    assert (log["pairing"], log["pairing_code"]) == ("required", "333-444")
    assert log["last_line"].endswith("on the server.")
    failed = parse_log(text + "\nPairing failed: rejected by server")
    assert (failed["pairing"], failed["pairing_code"], failed["pairing_error"]) == (
        "failed",
        None,
        "rejected by server",
    )
    assert parse_log(text + "\nStarting Sendspin daemon: tv")["pairing"] is None
    assert len(parse_log("\n".join(f"line {n}" for n in range(50)))["lines"]) == 20


def test_port_comes_from_couchside_settings_only_when_valid(tmp_path):
    path = tmp_path / "settings.json"
    assert read_port(path) == 8937
    for text, port in (('{"sendspin_port": 9000}', 9000), ('{"sendspin_port": "9000"}', 8937),
                       ('{"sendspin_port": 70000}', 8937), ("[]", 8937), ("{", 8937)):  # fmt: skip
        path.write_text(text)
        assert read_port(path) == port


def layout(tmp_path, tables=None, log=None, port=None):
    proc, root = tmp_path / "proc", tmp_path / "app"
    (proc / "net").mkdir(parents=True, exist_ok=True)
    for name, body in (tables or {}).items():
        (proc / "net" / name).write_text(HEADER + body)
    if log is not None:
        path = root / ".local/state/couchside/sendspin.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(log)
    if port is not None:
        path = root / "config/couchside/settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'{{"sendspin_port": {port}}}')
    return root, proc


@pytest.mark.asyncio
async def test_monitor_statuses(tmp_path):
    root, proc = layout(tmp_path)
    monitor = SendspinMonitor(root, proc)
    state = await monitor.refresh()
    assert (state["status"], state["available"]) == ("not_running", False)

    layout(tmp_path, {"tcp": LISTEN_V4})  # no tcp6 table, no log
    assert (await monitor.refresh())["status"] == "waiting_for_server"

    layout(tmp_path, {"tcp": LISTEN_V4 + PEER_V4}, log=b"Starting Sendspin daemon: tv\n\xff\xfe broken\n")
    state = await monitor.refresh()
    assert state["status"] == "connected"
    assert state["server_address"] == "192.0.2.20"
    assert state["last_log"].endswith("broken")

    code = b"Pairing required: enter pairing code 555-666 on the server.\n"
    layout(tmp_path, log=b"Starting Sendspin daemon: tv\n" + code)
    state = await monitor.refresh()
    assert (state["status"], state["pairing_code"]) == ("pairing_required", "555-666")

    layout(tmp_path, log=b"Pairing failed: timeout\n")
    assert (await monitor.refresh())["status"] == "pairing_failed"


@pytest.mark.asyncio
async def test_monitor_reads_the_configured_port(tmp_path):
    other = LISTEN_V4.replace(":22E9", ":2328")  # 9000
    root, proc = layout(tmp_path, {"tcp": other}, port=9000)
    state = await SendspinMonitor(root, proc).refresh()
    assert (state["port"], state["listening"]) == (9000, True)


@pytest.mark.asyncio
async def test_admitting_the_server_ends_pairing_and_names_it(tmp_path):
    # The lines as Sendspin 9 writes them on the TV.
    log = (
        b"INFO:sendspin.daemon.daemon:Starting Sendspin daemon: oGmWWLu-Ag1u\n"
        b"INFO:sendspin.daemon.daemon:Pairing required: enter pairing code 555-666 on the server.\n"
    )
    root, proc = layout(tmp_path, {"tcp": LISTEN_V4 + PEER_V4}, log=log)
    monitor = SendspinMonitor(root, proc)
    state = await monitor.refresh()
    assert (state["status"], state["pairing_code"], state["player_id"]) == (
        "pairing_required",
        "555-666",
        "oGmWWLu-Ag1u",
    )
    log += (
        b"INFO:sendspin.daemon.daemon:Server connected\n"
        b"INFO:sendspin.daemon.daemon:Admitted server 'Music Assistant (d5369777-music-assistant)' "
        b"(activities=[])\n"
    )
    layout(tmp_path, log=log)
    state = await monitor.refresh()
    assert (state["status"], state["pairing_code"]) == ("connected", None)
    assert state["server_name"] == "Music Assistant (d5369777-music-assistant)"


@pytest.mark.asyncio
async def test_the_supervisor_status_file_is_passed_on(tmp_path):
    root, proc = layout(tmp_path)
    status = root / ".local/state/couchside/sendspin.status"
    status.parent.mkdir(parents=True)
    status.write_text('{"state": "running", "exit_code": null, "build": "ed022c454f6f", "pid": 50}')
    state = await SendspinMonitor(root, proc).refresh()
    assert state["supervisor"] == {"state": "running", "exit_code": None}
    assert state["available"] is True
    status.write_text("[]")
    assert (await SendspinMonitor(root, proc).refresh())["supervisor"] is None


@pytest.mark.asyncio
async def test_monitor_logs_connection_changes(tmp_path, caplog):
    root, proc = layout(tmp_path, {"tcp": LISTEN_V4})
    monitor = SendspinMonitor(root, proc)
    with caplog.at_level(logging.INFO, logger="bigscreen_bridge.sendspin"):
        await monitor.refresh()
        layout(tmp_path, {"tcp": LISTEN_V4 + PEER_V4})
        await monitor.refresh()
        layout(tmp_path, {"tcp": ""})
        await monitor.refresh()
    assert caplog.messages == [
        "Music Assistant connected to Sendspin",
        "Sendspin stopped listening on port 8937",
        "Music Assistant disconnected from Sendspin",
    ]


def app(app_id, state=None, **media):
    entry = {"id": app_id}
    if state:
        entry["media"] = {"state": state, **media}
    return entry


SENDSPIN = {
    "id": "mpris::1.41",
    "app": "couchside",
    "state": "playing",
    "available": True,
    "role": "music_assistant",
    "media": {"title": "Clair de Lune", "artist": "Claude Debussy", "genre": "Classical", "position": 9.0},
}


def test_focused_playing_app_wins():
    snapshot = {
        "active_app": "stremio",
        "apps": [app("couchside"), app("stremio", "playing", title="Dune", poster="https://p")],
        "sessions": [SENDSPIN, {"id": "app:stremio", "app": "stremio", "state": "playing"}],
    }
    now = choose(snapshot)
    assert (now["app"], now["title"], now["image_url"], now["source"]) == (
        "stremio",
        "Dune",
        "https://p",
        "app",
    )


def test_music_wins_over_a_focused_idle_app():
    snapshot = {"active_app": "stremio", "apps": [app("stremio", "idle")], "sessions": [SENDSPIN]}
    now = choose(snapshot)
    assert (now["app"], now["artist"], now["genre"], now["source"]) == (
        "couchside",
        "Claude Debussy",
        "Classical",
        "mpris",
    )


def test_paused_counts_only_for_the_focused_app_and_flimmer_has_a_title():
    paused = {**SENDSPIN, "state": "paused"}
    assert choose({"active_app": "stremio", "apps": [], "sessions": [paused]}) is None
    assert choose({"active_app": "couchside", "apps": [], "sessions": [paused]})["state"] == "paused"
    channel = {"name": "News", "current": {"title": "Evening news"}}
    now = choose({"active_app": None, "apps": [app("flimmer", "buffering", channel=channel)]})
    assert (now["app"], now["title"]) == ("flimmer", "Evening news")
    assert choose({"active_app": None}) is None


def test_an_advancing_position_is_not_a_change():
    first = {"now_playing": {"state": "playing", "position": 1.0}, "sendspin": {"player": {"media": {}}}}
    later = {"now_playing": {"state": "playing", "position": 3.0}, "sendspin": {"player": {"media": {}}}}
    assert significant(first) == significant(later)


@pytest.mark.asyncio
async def test_bridge_snapshot_and_diagnostics_carry_sendspin(bridge, tmp_path):
    b, _ = bridge
    assert b.snapshot()["now_playing"] is None
    assert "sendspin" not in b.snapshot()
    root, proc = layout(
        tmp_path, {"tcp": LISTEN_V4 + PEER_V4}, log=b"Starting Sendspin daemon: secret-name\n"
    )
    b.sendspin = SendspinMonitor(root, proc)
    b.sessions = SimpleNamespace(players={SENDSPIN["id"]: SENDSPIN}, receipts={})
    b.audio = SimpleNamespace(state={"streams": [{"role": "sendspin", "stream_active": True}]})
    await b.sendspin.refresh()
    snapshot = b.snapshot()
    assert snapshot["sendspin"]["status"] == "connected"
    assert snapshot["sendspin"]["player"]["media"]["artist"] == "Claude Debussy"
    assert snapshot["sendspin"]["stream_active"] is True
    assert snapshot["now_playing"]["app"] == "couchside"
    recorder = Recorder()
    recorder.protect("secret-name")
    section = recorder._sendspin(b)
    assert section["log"] == ["Starting Sendspin daemon: ***"]
    assert section["last_log"] == "Starting Sendspin daemon: ***"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("title", "state", "capabilities"), [("Illusion", "paused", ["play", "stop"]), ("", "idle", [])]
)
async def test_sendspin_stopped_state(monkeypatch, title, state, capabilities):
    from bigscreen_bridge import mpris

    async def fake_call(bus, name, path, interface, member, *args):
        return [{"GetConnectionUnixProcessID": 7, "GetNameOwner": ":1.41"}[member]]

    async def fake_properties(bus, name, path, interface):
        if interface == mpris.ROOT:
            return {"Identity": "Sendspin"}
        return {
            "PlaybackStatus": "Stopped",
            "CanControl": True,
            "CanPlay": True,
            "CanPause": True,
            "Metadata": {"xesam:title": title} if title else {},
        }

    monkeypatch.setattr(mpris, "call", fake_call)
    monkeypatch.setattr(mpris, "properties", fake_properties)
    record = await mpris.MprisRegistry(bus=None)._read("org.mpris.MediaPlayer2.Sendspin.instance51")
    assert (record["state"], record["capabilities"]) == (state, capabilities)


AUTH = {"Authorization": "Bearer " + "a" * 48}


# -- pausing the music for video -------------------------------------------------

from bigscreen_bridge.adapters import BridgeError  # noqa: E402
from bigscreen_bridge.autopause import MusicAutoPause, players_playing  # noqa: E402


def scene(*playing, music="playing"):
    """A snapshot with Sendspin and the given players playing."""
    apps = [{"id": "stremio", "media": {"state": "playing" if "stremio" in playing else "idle"}}]
    sessions = [{**SENDSPIN, "state": music}]
    if "chromium" in playing:
        sessions.append({"id": "mpris::1.77", "app": "vacuumtube", "state": "playing", "available": True})
    if "app:stremio" in playing:
        sessions.append({"id": "app:stremio", "app": "stremio", "state": "playing"})
    return {"apps": apps, "sessions": sessions}


def test_players_playing_leaves_out_the_music():
    assert players_playing(scene()) == set()
    assert players_playing(scene("stremio", "chromium", "app:stremio")) == {"stremio", "vacuumtube"}
    unknown = {"sessions": [{"id": "mpris::9", "app": None, "state": "playing"}]}
    assert players_playing(unknown) == {"mpris::9"}
    unknown["sessions"][0]["name"] = "VLC media player"
    assert players_playing(unknown) == {"VLC media player"}


def test_buffering_is_not_playing_yet():
    pause = MusicAutoPause()
    stuck = {"apps": [{"id": "vacuumtube", "media": {"state": "buffering"}}], "sessions": [SENDSPIN]}
    assert pause.due(stuck, "playing") is None
    assert pause.due(stuck, "playing") is None
    stuck["apps"][0]["media"]["state"] = "playing"
    assert pause.due(stuck, "playing") == "vacuumtube"  # the video really started


def test_only_a_player_that_starts_pauses_the_music():
    pause = MusicAutoPause()
    assert pause.due(scene("stremio"), "playing") is None  # what was playing at start-up is left alone
    assert pause.due(scene(), "playing") is None
    assert pause.due(scene("stremio"), "playing") == "stremio"
    assert pause.due(scene("stremio"), "playing") is None  # still the same video: music resumed by hand stays
    assert pause.due(scene("stremio", "chromium"), "paused") is None  # music not playing
    assert pause.due(scene("stremio"), "playing") is None  # a player stopping is not a start
    pause.enabled = False
    assert pause.due(scene("stremio", "chromium"), "playing") is None


def test_the_setting_is_stored_privately(tmp_path):
    path = tmp_path / "sendspin.json"
    assert MusicAutoPause(path).enabled is True
    assert MusicAutoPause(path, default=False).enabled is False
    assert MusicAutoPause(path).set(False) == {"enabled": False, "changed": True}
    assert MusicAutoPause(path).enabled is False
    assert path.stat().st_mode & 0o077 == 0
    with pytest.raises(BridgeError):
        MusicAutoPause(path).set("no")
    path.write_text("{")
    assert MusicAutoPause(path).enabled is True


class Registry:
    def __init__(self, error=None):
        self.paused, self.error = [], error

    async def pause_music(self, key):
        if self.error:
            raise self.error
        self.paused.append(key)
        return {"changed": True}


async def music_and_video(bridge, registry, tmp_path):
    import asyncio

    b, _ = bridge
    b.wm.windows = [{"id": "live", "desktop": "io.github.shreyasajj.StremioTV", "active": True}]
    b.sessions = SimpleNamespace(
        players={SENDSPIN["id"]: dict(SENDSPIN)}, receipts={}, lock=asyncio.Lock(), mpris=registry
    )
    b.auto_pause = MusicAutoPause(tmp_path / "sendspin.json")
    assert await b.check_auto_pause() is False  # first look: nothing started
    b.stremio = SimpleNamespace(enabled=True, state={"ready": True, "media": {"state": "playing"}})
    return b


@pytest.mark.asyncio
async def test_the_bridge_pauses_sendspin_when_a_video_starts(bridge, tmp_path, caplog):
    registry = Registry()
    b = await music_and_video(bridge, registry, tmp_path)
    with caplog.at_level(logging.INFO, logger="bigscreen_bridge.autopause"):
        assert await b.check_auto_pause() is True
    assert registry.paused == [SENDSPIN["id"]]
    assert b.auto_pause.last["app"] == "stremio" and b.auto_pause.last["ok"] is True
    assert caplog.messages == ["Paused Sendspin because stremio started playing"]
    assert await b.check_auto_pause() is False


@pytest.mark.asyncio
async def test_a_failed_pause_is_recorded(bridge, tmp_path):
    b = await music_and_video(bridge, Registry(BridgeError("unsupported", "no")), tmp_path)
    assert await b.check_auto_pause() is True
    assert b.auto_pause.last["ok"] is False and b.auto_pause.last["error"] == "unsupported"
    b.sendspin = SendspinMonitor("/nonexistent", "/nonexistent")
    assert Recorder()._sendspin(b)["last_auto_pause"]["error"] == "unsupported"


@pytest.mark.asyncio
async def test_set_music_auto_pause_command(bridge, tmp_path):
    b, http = bridge
    async with http.ws_connect("/ws", headers=AUTH) as ws:
        await ws.receive_json()
        await ws.send_json({"id": "a1", "command": "set_music_auto_pause", "enabled": False})
        reply = await ws.receive_json()
        assert reply["error"]["code"] == "unsupported"  # no auto-pause on this bridge
        b.auto_pause = MusicAutoPause(tmp_path / "sendspin.json")
        await ws.send_json({"id": "a2", "command": "set_music_auto_pause", "enabled": False})
        while (reply := await ws.receive_json()).get("id") != "a2":
            pass
        assert reply["ok"] and reply["result"] == {"enabled": False, "changed": True}
        await ws.send_json({"id": "a3", "command": "set_music_auto_pause", "enabled": "off"})
        while (reply := await ws.receive_json()).get("id") != "a3":
            pass
        assert reply["error"]["code"] == "invalid_request"
    assert MusicAutoPause(tmp_path / "sendspin.json").enabled is False
