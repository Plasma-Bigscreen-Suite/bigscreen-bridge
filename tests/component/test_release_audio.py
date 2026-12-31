"""Interruptions that ask for the sound: Stremio TV's real hook in front of a stand-in application."""

import asyncio
import json
import logging

import pytest
from bigscreen_bridge import sessions as sessions_module
from bigscreen_bridge.stremio import StremioHook
from component_peers import until
from test_sessions import Hook, controller

KEY = "app:stremio"


class FakeStremio(StremioHook):
    """Stremio TV behind its hook. A plain pause keeps the device open, as the real one does."""

    def __init__(self, state="playing", audio_open=True, capable=True, stuck=False, slow=0):
        super().__init__(bus=None, enabled=True)
        self.playback, self.open_device, self.capable = state, audio_open, capable
        self.stuck, self.slow = stuck, slow  # never closes the device; closes it `slow` reads later
        self.closing = None
        self.title, self.sent = "Secret Film", []

    async def transport(self, payload):
        request = json.loads(payload)
        command = request.pop("command")
        request_id = request.pop("id")
        if command == "get_state":
            if self.closing is not None:
                self.closing -= 1
                if self.closing < 0:
                    self.open_device, self.closing = False, None
            return json.dumps({"id": request_id, "ok": True, "result": self.report()})
        self.sent.append((command, request))
        if command == "play":
            self.playback, self.open_device = "playing", True
        else:
            self.playback = "paused"
            if request.get("release_audio") and not self.stuck:
                self.closing = self.slow
        return json.dumps({"id": request_id, "ok": True, "result": {"command": command}})

    def report(self):
        state = {
            "protocol": 1,
            "ready": True,
            "content_types": ["movie"],
            "capabilities": ["play", "pause", "stop", "seek"],
            "media": {"state": self.playback, "content_id": "tt1", "title": self.title},
        }
        if self.capable:
            state["capabilities"].append("release_audio")
            state["media"]["audio_open"] = self.open_device
        return state


async def setup(stremio, players=None, **hooks):
    sessions = controller({"stremio": stremio, **hooks}, players)
    await sessions.observe()
    return sessions


def result(released, key=KEY, app="stremio"):
    return [{"player": key, "app": app, "released": released}]


PLAIN = ("pause", {})
RELEASE = ("pause", {"release_audio": True})
PLAY = ("play", {})


async def test_a_playing_film_is_paused_and_closes_the_device():
    stremio = FakeStremio(slow=5)
    sessions = await setup(stremio)
    reply = await sessions.begin_release("cast", "mirror")
    assert reply["players"] == result(True) and not stremio.open_device
    assert stremio.sent == [RELEASE]
    assert sessions.listing() == [
        {
            "id": reply["interruption_id"],
            "owner": "cast",
            "reason": "mirror",
            "players": [KEY],
            "release_audio": True,
            "released": {KEY: True},
        }
    ]
    await sessions.end(reply["interruption_id"])
    assert stremio.sent == [RELEASE, PLAY]


async def test_an_old_stremio_is_paused_and_cannot_tell(monkeypatch):
    monkeypatch.setattr(sessions_module, "RELEASE_DEADLINE", 30)
    stremio = FakeStremio(capable=False)
    sessions = await setup(stremio)
    # Nothing to wait for: the answer does not take the whole deadline.
    reply = await asyncio.wait_for(sessions.begin_release("cast", "mirror"), 5)
    assert reply["players"] == result(None) and stremio.sent == [PLAIN]
    assert sessions.listing()[0]["released"] == {KEY: None}


async def test_an_mpris_player_is_paused_and_cannot_tell():
    players = {
        "mpris::1": {"id": "mpris::1", "app": None, "state": "playing", "available": True, "role": "other"},
        "mpris::2": {
            "id": "mpris::2",
            "app": "couchside",
            "state": "playing",
            "available": True,
            "role": "music_assistant",
        },
    }
    sessions = await setup(FakeStremio("idle", audio_open=False), players)
    reply = await sessions.begin_release("cast", "music")
    assert reply["players"] == result(None, "mpris::1", None)
    assert sessions.mpris.calls == [("mpris::1", "pause")]


async def test_a_film_paused_by_the_viewer_only_closes_the_device():
    stremio = FakeStremio("paused")
    sessions = await setup(stremio)
    reply = await sessions.begin_release("cast", "airplay")
    assert reply["players"] == result(True) and stremio.sent == [RELEASE]
    assert sessions.receipts == {}
    listed = sessions.listing()[0]
    assert listed["players"] == [] and listed["released"] == {KEY: True}
    await sessions.end(reply["interruption_id"], resume=True)
    assert stremio.sent == [RELEASE]  # it was not playing, so nothing starts it


@pytest.mark.parametrize("stremio", [FakeStremio("paused", audio_open=False), FakeStremio("idle")])
async def test_nothing_to_release_is_an_empty_answer(stremio, caplog):
    caplog.set_level(logging.INFO)
    sessions = await setup(stremio)
    reply = await sessions.begin_release("cast", "mirror")
    assert reply["players"] == [] and stremio.sent == []
    assert "Asked for the sound for cast: nothing held it" in caplog.text


@pytest.mark.parametrize("state", ["playing", "paused"])
async def test_a_device_that_never_closes_is_reported_within_the_bound(state):
    stremio = FakeStremio(state, stuck=True)
    sessions = await setup(stremio)
    started = asyncio.get_running_loop().time()
    reply = await sessions.begin_release("cast", "mirror", deadline=0.5)
    assert 0.4 < asyncio.get_running_loop().time() - started < 1.5
    assert reply["players"] == result(False) and stremio.playback == "paused"
    assert sessions.listing()[0]["released"] == {KEY: False}
    stremio.open_device = False
    await sessions.observe()
    assert sessions.listing()[0]["released"] == {KEY: True}  # `List` shows the device as it is now


async def test_the_bound_holds_while_the_bridge_is_busy():
    stremio = FakeStremio(audio_open=False)
    sessions = await setup(stremio)
    async with sessions.bridge.lock:
        reply = await asyncio.wait_for(sessions.begin_release("cast", "mirror", deadline=0.05), 1)
        # Still playing, so it may open the device at any moment: not confirmed.
        assert reply["players"] == result(False) and stremio.sent == []
    await sessions.end(reply["interruption_id"], resume=False)
    assert stremio.sent == [RELEASE]  # the pausing went on; `End` waited for it


async def test_a_refused_release_is_not_released():
    stremio = FakeStremio("paused")
    stremio.report = lambda real=stremio.report: {**real(), "capabilities": ["play", "release_audio"]}
    sessions = await setup(stremio)
    reply = await sessions.begin_release("cast", "mirror", deadline=0.2)
    assert reply["players"] == result(False) and stremio.sent == []


@pytest.mark.parametrize("audio_open", [True, False])
async def test_a_film_the_viewer_paused_since_the_last_read_only_closes_the_device(audio_open):
    stremio = FakeStremio(audio_open=audio_open)
    sessions = await setup(stremio)
    stremio.playback = "paused"  # with the remote; the bridge has not read it yet
    reply = await sessions.begin_release("glance", "glance_fullscreen")
    sent = [RELEASE] if audio_open else []
    assert reply["players"] == (result(True) if audio_open else []) and stremio.sent == sent
    assert sessions.listing()[0]["players"] == [] and sessions.receipts == {}
    await sessions.end(reply["interruption_id"], resume=True)
    assert stremio.sent == sent and stremio.playback == "paused"


async def test_a_film_paused_while_another_is_being_paused_still_closes_the_device():
    stremio, youtube = FakeStremio(), Hook()
    sessions = await setup(stremio, vacuumtube=youtube)
    sessions.players = dict(reversed(sessions.players.items()))
    pause = youtube.control

    async def control(request_id, command):
        await pause(request_id, command)
        stremio.playback = "paused"

    youtube.control = control
    reply = await sessions.begin_release("glance", "glance_fullscreen")
    assert youtube.calls == ["pause"] and stremio.sent == [RELEASE] and not stremio.open_device
    await sessions.end(reply["interruption_id"], resume=False)


async def test_an_open_device_of_a_paused_film_is_not_free_while_the_bridge_is_busy():
    stremio = FakeStremio()
    sessions = await setup(stremio)
    stremio.playback = "paused"
    async with sessions.bridge.lock:
        reply = await sessions.begin_release("glance", "glance_fullscreen", deadline=0.4)
        assert reply["players"] == result(False)
    await sessions.end(reply["interruption_id"])
    assert stremio.sent == [RELEASE] and stremio.playback == "paused"


async def test_the_state_before_the_read_does_not_hide_a_film_that_plays_now():
    stremio = FakeStremio("paused", slow=3)
    sessions = await setup(stremio)
    stremio.playback = "playing"  # resumed with the remote; the bridge has not read it yet
    reply = await sessions.begin_release("cast", "mirror")
    assert reply["players"] == result(True) and stremio.sent == [RELEASE]
    assert sessions.listing()[0]["players"] == [KEY]


@pytest.mark.parametrize(
    "resume,expected", [(None, [RELEASE, PLAY]), (True, [RELEASE, PLAY]), (False, [RELEASE])]
)
async def test_end_resumes_unless_told_not_to(resume, expected, caplog):
    caplog.set_level(logging.INFO)
    stremio = FakeStremio()
    sessions = await setup(stremio)
    reply = await sessions.begin_release("cast", "mirror")
    await sessions.end(reply["interruption_id"], resume)
    assert stremio.sent == expected
    assert sessions.receipts == {} and sessions.interruptions == {}
    text = "stay paused" if resume is False else "may resume"
    assert f"The interruption of cast ended; its players {text}" in caplog.text
    assert "stremio released it" in caplog.text
    assert "Secret" not in caplog.text and "mirror" not in caplog.text


async def test_resume_false_works_for_an_ordinary_interruption():
    youtube = Hook()
    sessions = await setup(FakeStremio("idle", audio_open=False), vacuumtube=youtube)
    interruption = await sessions.begin("glance", "camera")
    await sessions.end(interruption, resume=False)
    assert youtube.calls == ["pause"] and sessions.receipts == {}


async def test_resume_false_leaves_a_player_that_never_paused():
    youtube = Hook()
    sessions = await setup(FakeStremio("idle", audio_open=False), vacuumtube=youtube)
    guard = await sessions.begin("glance", "controls", pause=False)
    other = await sessions.begin("ambient", "idle", pause=False)
    await sessions.end(guard, resume=False)
    assert list(sessions.interruptions[other]["players"]) == ["app:vacuumtube"]


async def test_a_command_during_the_hold_takes_the_player_back():
    stremio = FakeStremio()
    sessions = await setup(stremio)
    reply = await sessions.begin_release("cast", "mirror")
    sessions.invalidate_app("stremio")  # what every explicit player command does first
    listed = sessions.listing()[0]
    assert listed["players"] == [] and listed["released"] == {}
    await sessions.end(reply["interruption_id"], resume=True)
    assert stremio.sent == [RELEASE] and sessions.receipts == {}


async def test_a_command_ends_the_wait():
    stremio = FakeStremio(stuck=True)
    sessions = await setup(stremio)
    begin = asyncio.create_task(sessions.begin_release("cast", "mirror", deadline=30))
    await until(lambda: sessions.receipts)
    async with asyncio.timeout(2):
        async with sessions.bridge.lock:  # free while the caller waits for the device
            sessions.invalidate_app("stremio")
        assert (await begin)["players"] == result(False)


async def test_a_viewer_who_plays_a_released_film_takes_it_back():
    stremio = FakeStremio("paused")
    sessions = await setup(stremio)
    await sessions.begin_release("cast", "mirror")
    stremio.playback, stremio.open_device = "playing", True
    await sessions.observe()
    assert sessions.listing()[0]["released"] == {}


@pytest.mark.parametrize("first", ["glance", "cast"])
async def test_two_owners_hold_the_film_until_both_have_ended(first):
    stremio = FakeStremio()
    sessions = await setup(stremio)
    glance = await sessions.begin("glance", "camera")
    assert stremio.sent == [PLAIN] and stremio.open_device
    cast = (await sessions.begin_release("cast", "mirror"))["interruption_id"]
    assert stremio.sent == [PLAIN, RELEASE] and not stremio.open_device
    order = [glance, cast] if first == "glance" else [cast, glance]
    await sessions.end(order[0])
    assert stremio.sent == [PLAIN, RELEASE]
    await sessions.end(order[1])
    assert stremio.sent == [PLAIN, RELEASE, PLAY]


async def test_a_film_kept_paused_after_a_cast_is_not_resumed_by_the_other_owner():
    stremio = FakeStremio()
    sessions = await setup(stremio)
    glance = await sessions.begin("glance", "camera")
    cast = (await sessions.begin_release("cast", "mirror"))["interruption_id"]
    await sessions.end(cast, resume=False)
    await sessions.end(glance)
    assert stremio.sent == [PLAIN, RELEASE] and stremio.playback == "paused"


@pytest.mark.parametrize("resume,expected", [(False, [RELEASE]), (True, [RELEASE, PLAY])])
async def test_a_cast_that_crashes_leaves_the_film_as_begin_said(resume, expected, caplog):
    caplog.set_level(logging.INFO)
    stremio = FakeStremio()
    sessions = await setup(stremio)
    await sessions.begin_release("cast", "mirror", resume=resume)
    assert sessions.listing()[0]["resume"] is resume
    await sessions.end_owner("cast")
    assert stremio.sent == expected and sessions.receipts == {}
    text = "may resume" if resume else "stay paused"
    assert f"The interruption of cast ended; its players {text}" in caplog.text


async def test_an_ordinary_interruption_neither_releases_nor_shows_it():
    stremio = FakeStremio()
    sessions = await setup(stremio)
    interruption = await sessions.begin("ambient", "idle")
    assert stremio.sent == [PLAIN] and stremio.open_device
    assert sessions.listing() == [
        {"id": interruption, "owner": "ambient", "reason": "idle", "players": [KEY]}
    ]


async def test_the_snapshot_says_whether_the_device_is_open(bridge):
    b, _ = bridge
    b.stremio = FakeStremio()
    b.sessions = await setup(b.stremio)

    def seen():
        snapshot = b.snapshot()
        return next(app for app in snapshot["apps"] if app["id"] == "stremio"), snapshot["sessions"][0]

    app, session = seen()
    assert app["audio_open"] is True and "release_audio" in app["capabilities"]
    assert session["audio_open"] is True and "release_audio" in session["capabilities"]
    b.stremio.capable = False
    await b.sessions.observe()
    app, session = seen()
    assert app["audio_open"] is None and "release_audio" not in app["capabilities"]
    assert session["audio_open"] is None
