"""Media interruptions on top of the pause receipts, with the stand-ins of test_sessions."""

import asyncio
import logging

import pytest
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.sessions import EXPIRY
from test_sessions import Hook, controller

KEY = "app:vacuumtube"


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


async def setup(state="playing", players=None, **hooks):
    """A controller that has observed the players once, as the bridge's loop does."""
    youtube = Hook(state)
    sessions = controller({"vacuumtube": youtube, **hooks}, players)
    sessions.monotonic = Clock()
    await sessions.observe()
    return sessions, youtube


def held(sessions, interruption_id):
    return sessions.interruptions[interruption_id]["players"]


async def test_begin_pauses_what_is_playing_and_end_resumes_it():
    sessions, youtube = await setup()
    interruption = await sessions.begin("glance", "camera")
    assert youtube.calls == ["pause"]
    assert sessions.receipts == {KEY: {"identity": ("one", None, None, None)}}
    assert held(sessions, interruption) == {KEY: {"identity": ("one", None, None, None), "settled": True}}
    await sessions.end(interruption)
    assert youtube.calls == ["pause", "play"]
    assert sessions.receipts == {} and sessions.interruptions == {}


async def test_begin_with_nothing_playing_returns_an_id():
    sessions, youtube = await setup("idle")
    interruption = await sessions.begin("ambient", "idle")
    assert isinstance(interruption, str) and held(sessions, interruption) == {}
    await sessions.end(interruption)
    assert youtube.calls == []


async def test_end_with_an_unknown_id_does_nothing():
    sessions, youtube = await setup()
    await sessions.end("nothing-like-this")
    assert youtube.calls == [] and sessions.interruptions == {}


def resumed(sessions, youtube):
    youtube.state["media"]["state"] = "playing"


def stopped(sessions, youtube):
    youtube.state["media"]["state"] = "idle"


def changed(sessions, youtube):
    youtube.state["media"]["content_id"] = "two"


def resumed_and_paused_again(sessions, youtube):
    sessions.transition(KEY, "paused", "playing")
    sessions.transition(KEY, "playing", "paused")


def commanded(sessions, youtube):
    sessions.invalidate_app("vacuumtube")  # every explicit command for the application


@pytest.mark.parametrize("change", [resumed, stopped, changed, resumed_and_paused_again, commanded])
async def test_end_leaves_a_player_the_user_changed(change):
    sessions, youtube = await setup()
    interruption = await sessions.begin("glance", "camera")
    change(sessions, youtube)
    await sessions.observe()
    await sessions.end(interruption)
    assert youtube.calls == ["pause"]
    assert sessions.receipts == {} and sessions.interruptions == {}


async def test_a_second_interruption_keeps_the_player_paused_until_both_end():
    sessions, youtube = await setup()
    first = await sessions.begin("glance", "camera")
    second = await sessions.begin("assist", "listening")
    assert held(sessions, second) == {KEY: {"identity": ("one", None, None, None), "settled": True}}
    await sessions.end(first)
    assert youtube.calls == ["pause"] and KEY in sessions.receipts
    await sessions.end(second)
    assert youtube.calls == ["pause", "play"]


async def test_a_player_paused_before_begin_is_not_resumed():
    sessions, youtube = await setup("paused")
    interruption = await sessions.begin("glance", "camera")
    await sessions.end(interruption)
    assert youtube.calls == [] and sessions.receipts == {}


async def test_guard_pauses_nothing_and_resumes_a_player_that_paused_itself():
    sessions, youtube = await setup()
    interruption = await sessions.begin("glance", "tv-controls", pause=False)
    assert youtube.calls == []
    assert held(sessions, interruption)[KEY]["settled"] is False
    youtube.state["media"]["state"] = "paused"  # Stremio TV pauses when it loses focus
    await sessions.end(interruption)
    assert youtube.calls == ["play"]


async def test_guard_leaves_a_player_that_kept_playing():
    sessions, youtube = await setup()
    interruption = await sessions.begin("glance", "tv-controls", pause=False)
    await sessions.observe()
    await sessions.end(interruption)
    assert youtube.calls == [] and sessions.receipts == {}


async def test_begin_adopts_a_self_pause_when_its_own_pause_was_refused():
    sessions, youtube = await setup()
    youtube.state["capabilities"] = ["play"]
    await sessions.observe()
    interruption = await sessions.begin("glance", "camera")
    assert youtube.calls == [] and held(sessions, interruption)[KEY]["settled"] is False
    youtube.state["media"]["state"] = "paused"
    await sessions.observe()
    assert held(sessions, interruption)[KEY]["settled"] is True and KEY in sessions.receipts
    await sessions.end(interruption)
    assert youtube.calls == ["play"]


def mpris_player(state="playing", role="video"):
    return {"id": "mpris::1", "app": None, "state": state, "available": True, "role": role}


async def test_an_mpris_player_that_pauses_itself_is_adopted():
    sessions, _ = await setup("idle", {"mpris::1": mpris_player()})
    interruption = await sessions.begin("glance", "tv-controls", pause=False)
    sessions.transition("mpris::1", "playing", "paused")
    sessions.mpris.players["mpris::1"]["state"] = "paused"
    assert "mpris::1" in held(sessions, interruption)
    await sessions.end(interruption)
    assert sessions.mpris.calls == [("mpris::1", "play")]
    again = await sessions.begin("glance", "tv-controls", pause=False)
    sessions.transition("mpris::1", "playing", "paused")
    sessions.transition("mpris::1", "paused", "playing")  # the user resumed it
    assert held(sessions, again) == {}
    await sessions.end(again)
    assert sessions.mpris.calls == [("mpris::1", "play")]


async def test_music_assistant_players_are_never_held():
    sessions, _ = await setup("idle", {"mpris::1": mpris_player(role="music_assistant")})
    interruption = await sessions.begin("assist", "listening")
    assert held(sessions, interruption) == {}
    await sessions.end(interruption)
    assert sessions.mpris.calls == []


async def test_an_interruption_older_than_six_hours_is_dropped_without_resuming():
    sessions, youtube = await setup()
    interruption = await sessions.begin("glance", "camera")
    sessions.monotonic.now += EXPIRY + 1
    assert sessions.listing() == []
    await sessions.end(interruption)
    assert youtube.calls == ["pause"]
    youtube.state["media"]["state"] = "playing"
    await sessions.begin("home_assistant", "film")
    sessions.monotonic.now += EXPIRY + 1
    await sessions.observe()
    assert sessions.interruptions == {}


async def test_begin_replies_within_the_deadline_while_the_bridge_is_busy():
    sessions, youtube = await setup()
    await sessions.bridge.lock.acquire()  # a 25 s cold launch
    interruption = await asyncio.wait_for(sessions.begin("glance", "camera", deadline=0.05), 1)
    assert held(sessions, interruption) == {KEY: {"identity": ("one", None, None, None), "settled": False}}
    assert youtube.calls == []
    sessions.bridge.lock.release()
    await sessions.interruptions[interruption]["task"]
    assert youtube.calls == ["pause"]
    await sessions.end(interruption)
    assert youtube.calls == ["pause", "play"]


async def test_end_waits_for_a_begin_that_is_still_running():
    sessions, youtube = await setup()
    await sessions.bridge.lock.acquire()
    interruption = await sessions.begin("glance", "camera", deadline=0.01)
    ending = asyncio.create_task(sessions.end(interruption))
    await asyncio.sleep(0.05)
    assert not ending.done() and youtube.calls == []
    sessions.bridge.lock.release()
    await asyncio.wait_for(ending, 1)
    assert youtube.calls == ["pause", "play"]


async def test_ending_twice_at_once_resumes_once():
    sessions, youtube = await setup()
    interruption = await sessions.begin("glance", "camera")
    await asyncio.gather(sessions.end(interruption), sessions.end(interruption))
    assert youtube.calls == ["pause", "play"]


async def test_end_owner_ends_only_that_owners_interruptions():
    stremio = Hook()
    sessions, youtube = await setup(stremio=stremio)
    await sessions.begin("glance", "camera")
    assistant = await sessions.begin("assist", "listening")
    await sessions.end_owner("glance")
    assert youtube.calls == stremio.calls == ["pause"]
    assert [row["id"] for row in sessions.listing()] == [assistant]
    await sessions.end_owner("assist")
    assert youtube.calls == stremio.calls == ["pause", "play"]
    assert sessions.listing() == []


async def test_listing_names_owner_reason_and_players():
    stremio = Hook()
    sessions, _ = await setup(stremio=stremio)
    interruption = await sessions.begin("home_assistant", "door\nbell\x7f")
    assert sessions.listing() == [
        {
            "id": interruption,
            "owner": "home_assistant",
            "reason": "doorbell",
            "players": ["app:stremio", KEY],
        }
    ]


@pytest.mark.parametrize("owner,reason", [("kodi", "x"), ("glance", "r" * 129), ("glance", None)])
async def test_an_unknown_owner_is_refused(owner, reason):
    sessions, youtube = await setup()
    with pytest.raises(BridgeError) as caught:
        await sessions.begin(owner, reason)
    assert caught.value.code == "invalid_request"
    assert sessions.interruptions == {} and youtube.calls == []


async def test_a_failed_resume_still_drops_the_receipt():
    sessions, youtube = await setup()
    interruption = await sessions.begin("glance", "camera")
    youtube.state["capabilities"] = ["pause"]
    await sessions.end(interruption)
    assert youtube.calls == ["pause"] and sessions.receipts == {}


async def test_a_failure_while_pausing_is_logged_by_class(caplog):
    sessions, _ = await setup()

    async def broken():
        raise RuntimeError("secret detail")

    sessions.mpris.refresh = broken
    with caplog.at_level(logging.WARNING, "bigscreen_bridge.sessions"):
        await sessions.begin("glance", "camera")
    assert "Pausing for an interruption failed: RuntimeError" in caplog.text
    assert "secret detail" not in caplog.text


async def test_existing_commands_are_unchanged():
    sessions, youtube = await setup()
    result = await sessions.execute("pause_all")
    assert sessions.receipts == {KEY: {"identity": ("one", None, None, None)}}
    assert result == {
        "command": "pause_all",
        "status": "completed",
        "completion_confirmed": True,
        "players": [
            {"player": KEY, "ok": True, "changed": True, "completion_confirmed": True, "state": "paused"}
        ],
        "paused_by_bridge": [KEY],
        "inventory_complete": True,
    }
    await sessions.execute("resume_previously_paused")
    guard = await sessions.begin("glance", "tv-controls", pause=False)
    await sessions.execute("pause_all")  # an explicit command takes the player back
    assert held(sessions, guard) == {}
    await sessions.end(guard)
    assert youtube.calls == ["pause", "play", "pause"]
    assert KEY in sessions.receipts  # still resumable with resume_previously_paused


@pytest.mark.parametrize(
    "at_begin,at_end,plays",
    [
        (False, None, False),
        (False, True, True),  # what `End` says wins, either way
        (False, False, False),
        (True, None, True),
        (True, False, False),
        (None, None, True),
    ],
)
async def test_what_begin_said_applies_unless_end_says_otherwise(at_begin, at_end, plays):
    sessions, youtube = await setup()
    interruption = await sessions.begin("cast", "mirror", resume=at_begin)
    await sessions.end(interruption, at_end)
    assert youtube.calls == (["pause", "play"] if plays else ["pause"])
    assert sessions.receipts == {} and sessions.interruptions == {}


@pytest.mark.parametrize("at_begin,plays", [(False, False), (True, True), (None, True)])
async def test_an_owner_that_vanishes_leaves_what_begin_said(at_begin, plays):
    sessions, youtube = await setup()
    await sessions.begin("cast", "mirror", resume=at_begin)
    await sessions.end_owner("cast")
    assert youtube.calls == (["pause", "play"] if plays else ["pause"])


@pytest.mark.parametrize("cast_first", [True, False])
@pytest.mark.parametrize("glance_resume", [None, True])
async def test_one_owner_that_wants_it_paused_is_enough(cast_first, glance_resume):
    sessions, youtube = await setup()
    glance = await sessions.begin("glance", "camera", resume=glance_resume)
    await sessions.begin("cast", "mirror", resume=False)
    if cast_first:
        await sessions.end_owner("cast")
        await sessions.end(glance, glance_resume)
    else:
        await sessions.end(glance, glance_resume)
        await sessions.end_owner("cast")
    assert youtube.calls == ["pause"] and sessions.receipts == {}


async def test_a_vanished_owner_with_a_guard_and_a_paused_film_leaves_it_paused():
    sessions, youtube = await setup()
    await sessions.begin("cast", "incoming cast", pause=False)
    await sessions.begin("cast", "mirror", resume=False)
    await sessions.end_owner("cast")
    assert youtube.calls == ["pause"] and sessions.interruptions == {}


@pytest.mark.parametrize("at_begin,plays", [(False, False), (True, True), (None, True)])
async def test_expiry_starts_nothing_and_keeps_paused_what_begin_said(at_begin, plays):
    """The film resumes, if at all, only when the other owner's interruption ends."""
    sessions, youtube = await setup()
    await sessions.begin("cast", "mirror", resume=at_begin)
    sessions.monotonic.now += 100
    glance = await sessions.begin("glance", "camera")
    sessions.monotonic.now += EXPIRY - 50
    assert [row["owner"] for row in sessions.listing()] == ["glance"]
    assert youtube.calls == ["pause"]
    await sessions.end(glance)
    assert youtube.calls == (["pause", "play"] if plays else ["pause"])


async def test_the_listing_shows_what_begin_said():
    sessions, _ = await setup()
    for resume in (False, True, None):
        await sessions.begin("cast", "mirror", resume=resume)
    assert [row.get("resume", "absent") for row in sessions.listing()] == [False, True, "absent"]


# --- whose pause it was ------------------------------------------------------------------------


def paused(youtube):
    youtube.state["media"]["state"] = "paused"


@pytest.mark.parametrize("pause", [True, False])
async def test_a_film_paused_after_the_last_read_and_before_begin_stays_paused(pause):
    sessions, youtube = await setup()
    paused(youtube)  # by the viewer; the bridge still has it as playing
    interruption = await sessions.begin("glance", "camera", pause=pause)
    assert held(sessions, interruption) == {} and sessions.receipts == {}
    await sessions.end(interruption)
    assert youtube.calls == []


@pytest.mark.parametrize("pause", [True, False])
async def test_a_film_paused_while_begin_waits_for_the_bridge_stays_paused(pause):
    sessions, youtube = await setup()
    async with sessions.bridge.lock:
        begin = asyncio.create_task(sessions.begin("glance", "camera", pause=pause))
        await asyncio.sleep(0.05)
        paused(youtube)
    interruption = await begin
    assert held(sessions, interruption) == {}
    await sessions.end(interruption)
    assert youtube.calls == []


@pytest.mark.parametrize("before_begin", [True, False])
async def test_a_film_paused_before_an_answer_the_pausing_outlasts_stays_paused(before_begin):
    sessions, youtube = await setup()
    async with sessions.bridge.lock:
        if before_begin:
            paused(youtube)
        begin = asyncio.create_task(sessions.begin("glance", "camera", deadline=0.6))
        await asyncio.sleep(0.25)
        paused(youtube)
        interruption = await begin
        assert held(sessions, interruption) == {}  # known before the bridge is free
    await sessions.end(interruption)
    assert youtube.calls == []


async def test_a_film_that_pauses_itself_after_an_early_answer_is_resumed():
    sessions, youtube = await setup()
    async with sessions.bridge.lock:
        interruption = await sessions.begin("glance", "camera", deadline=0.3)
        paused(youtube)  # the surface has the focus; the bridge has paused nothing yet
    await sessions.end(interruption)
    assert youtube.calls == ["play"]


@pytest.mark.parametrize("answers", ["never", "too late"])
async def test_a_film_that_could_not_be_read_before_the_answer_stays_paused(answers):
    """Whether it paused before or after the answer is unknown, so nothing starts it."""
    sessions, youtube = await setup()
    reached, gate = asyncio.Event(), asyncio.Event()

    async def slow():
        reached.set()
        await gate.wait()

    youtube.refresh = slow
    if answers == "never":
        youtube.state["ready"] = False
        gate.set()
    async with sessions.bridge.lock:
        interruption = await sessions.begin("glance", "camera", deadline=0.3)
        assert reached.is_set()
        youtube.state["ready"] = True
        paused(youtube)
        gate.set()
        await asyncio.sleep(0.05)
    await sessions.end(interruption)
    assert youtube.calls == [] and sessions.receipts == {}


async def test_a_film_paused_while_another_one_is_being_paused_stays_paused():
    stremio = Hook()
    sessions, youtube = await setup(stremio=stremio)
    pause = stremio.control

    async def control(request_id, command):
        await pause(request_id, command)
        if command == "pause":
            paused(youtube)  # by the viewer, after both were read as playing

    stremio.control = control
    interruption = await sessions.begin("glance", "camera")
    assert list(held(sessions, interruption)) == ["app:stremio"]
    await sessions.end(interruption)
    assert stremio.calls == ["pause", "play"] and youtube.calls == []


async def test_a_pause_the_application_confirms_late_is_the_bridges_own(monkeypatch):
    sessions, youtube = await setup()
    real_sleep = asyncio.sleep
    monkeypatch.setattr("bigscreen_bridge.sessions.asyncio.sleep", lambda _: real_sleep(0))

    async def control(request_id, command):
        youtube.calls.append(command)

    async def refresh():
        if youtube.calls:  # the read after the pausing
            paused(youtube)

    youtube.control, sessions.mpris.refresh = control, refresh
    interruption = await sessions.begin("glance", "camera")
    assert held(sessions, interruption)[KEY]["settled"] is True
    await sessions.end(interruption)
    assert youtube.calls[:2] == ["pause", "play"]


@pytest.mark.parametrize("answered", [True, False])
async def test_an_mpris_pause_counts_as_its_own_only_after_the_answer(answered):
    sessions, _ = await setup("idle", {"mpris::1": mpris_player()})

    def signalled():
        sessions.mpris.players["mpris::1"]["state"] = "paused"
        sessions.transition("mpris::1", "playing", "paused")

    async with sessions.bridge.lock:
        begin = asyncio.create_task(sessions.begin("glance", "camera", deadline=0.1))
        await asyncio.sleep(0.02)
        if not answered:
            signalled()
        interruption = await begin
        if answered:
            signalled()
        assert list(held(sessions, interruption)) == (["mpris::1"] if answered else [])
    await sessions.end(interruption)
    assert sessions.mpris.calls == ([("mpris::1", "play")] if answered else [])


async def test_two_interruptions_that_begin_at_once_both_hold_the_film():
    sessions, youtube = await setup()
    first, second = await asyncio.gather(
        sessions.begin("glance", "camera"), sessions.begin("assist", "listening")
    )
    assert list(held(sessions, first)) == list(held(sessions, second)) == [KEY]
    await sessions.end(first)
    assert youtube.calls == ["pause"]
    await sessions.end(second)
    assert youtube.calls == ["pause", "play"]


async def test_a_read_that_ends_during_the_bridges_own_pause_does_not_disown_it():
    sessions, youtube = await setup()
    begun_early, late = asyncio.Event(), asyncio.Event()
    control = youtube.control

    async def refresh():
        if not begun_early.is_set():  # the read made while the bridge was busy
            begun_early.set()
            await late.wait()

    async def pause(request_id, command):
        await control(request_id, command)
        late.set()
        await asyncio.sleep(0.02)

    async with sessions.bridge.lock:
        begin = asyncio.create_task(sessions.begin("glance", "camera"))
        youtube.refresh, youtube.control = refresh, pause
        await begun_early.wait()
    interruption = await begin
    assert list(held(sessions, interruption)) == [KEY]
    await sessions.end(interruption)
    assert youtube.calls == ["pause", "play"]
