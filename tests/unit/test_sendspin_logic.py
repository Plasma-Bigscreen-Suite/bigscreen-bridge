"""Sendspin metadata and log parsing, the now-playing choice and the auto-pause rules."""

from bigscreen_bridge.mpris import media_state
from bigscreen_bridge.now_playing import choose
from bigscreen_bridge.sendspin import parse_log, parse_remote, parse_server
from bigscreen_bridge.server import significant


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


def test_the_server_url_couchside_dials():
    assert parse_server("ws://192.0.2.10:8927/sendspin") == ("192.0.2.10", 8927, "192.0.2.10")
    assert parse_server("wss://Music.Example/sendspin") == ("music.example", 443, None)
    assert parse_server("ws://music.example/sendspin") == ("music.example", 80, None)
    assert parse_server("ws://[2001:db8::a]:8927/sendspin") == ("2001:db8::a", 8927, "2001:db8::a")
    assert parse_server("ws://[::ffff:192.0.2.10]:8927/") == ("::ffff:192.0.2.10", 8927, "192.0.2.10")
    bad = ["ws://", "tcp://192.0.2.10:8927", "ws://192.0.2.10:65536/", "ws://a b/", "ws://x@192.0.2.10/"]
    bad += ["ws://a..b/", "ws://" + "a" * 300, "ws://192.0.2.10:8927/\x00", None, 8927, ""]
    for url in bad:
        assert parse_server(url) is None, url


HEADER = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"


def test_established_connections_out_to_a_port():
    table = HEADER + (
        "   0: 0B02000A:D3A4 0A0200C0:22DF 01 0 0 0 1000 0 1\n"  # 192.0.2.10:8927
        "   1: 0B02000A:D3A5 0B0200C0:22DF 01 0 0 0 1000 0 2\n"  # 192.0.2.11:8927
        "   2: 0B02000A:D3A6 0A0200C0:22DF 0A 0 0 0 1000 0 3\n"  # not established
        "   3: 0B02000A:D3A7 0A0200C0:1F90 01 0 0 0 1000 0 4\n"  # another port
        "   4: short line\n"
        "   5: 0B02000A:D3A8 zz:22DF 01 0 0 0 1000 0 5\n"
        "   6: 0B02000A:D3A9 nocolon 01 0 0 0 1000 0 6\n"
    )
    assert parse_remote(table, 8927) == ["192.0.2.10", "192.0.2.11"]
    assert parse_remote(table, 8927, "192.0.2.10") == ["192.0.2.10"]
    assert parse_remote(table, 8927, "192.0.2.99") == []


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


# -- pausing the music for video -------------------------------------------------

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
