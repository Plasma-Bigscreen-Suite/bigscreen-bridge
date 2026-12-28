"""Media interruptions on top of the pause receipts, with the stand-ins of test_sessions."""

import asyncio
import functools
import json
import logging

import pytest
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.hooks import Hook as RealHook
from bigscreen_bridge.sessions import EXPIRY
from component_peers import until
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


async def seen_playing(sessions, interruption_id, key=KEY):
    """The answer went out, and the player was read as playing after it: before any surface is mapped."""
    await until(lambda: key in sessions.interruptions[interruption_id]["played"])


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
    await seen_playing(sessions, interruption)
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
    await seen_playing(sessions, interruption)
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
    await seen_playing(sessions, interruption, "mpris::1")
    sessions.transition("mpris::1", "playing", "paused")
    sessions.mpris.players["mpris::1"]["state"] = "paused"
    assert "mpris::1" in held(sessions, interruption)
    await sessions.end(interruption)
    assert sessions.mpris.calls == [("mpris::1", "play")]
    again = await sessions.begin("glance", "tv-controls", pause=False)
    await seen_playing(sessions, again, "mpris::1")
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
    await sessions.end(interruption)
    assert youtube.calls == []


async def test_a_film_that_pauses_itself_after_an_early_answer_is_resumed():
    sessions, youtube = await setup()
    async with sessions.bridge.lock:
        interruption = await sessions.begin("glance", "camera", deadline=0.3)
        await seen_playing(sessions, interruption)
        paused(youtube)  # the surface has the focus; the bridge has paused nothing yet
    await sessions.end(interruption)
    assert youtube.calls == ["play"]


@pytest.mark.parametrize("answers", ["never", "too late"])
async def test_a_film_that_could_not_be_read_after_the_answer_stays_paused(answers):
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
        interruption = await sessions.begin("glance", "camera", deadline=0.1)
        await asyncio.wait_for(reached.wait(), 5)
        await asyncio.sleep(0.02)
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
    assert stremio.calls == ["pause", "play"] and "play" not in youtube.calls


async def test_a_pause_the_application_confirms_late_is_the_bridges_own(monkeypatch):
    sessions, youtube = await setup()
    real_sleep = asyncio.sleep
    monkeypatch.setattr("bigscreen_bridge.sessions.asyncio.sleep", lambda _: real_sleep(0))

    async def control(request_id, command):
        youtube.found = ("playing", *[asyncio.get_running_loop().time()] * 2)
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
            await seen_playing(sessions, interruption, "mpris::1")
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
        if not begun_early.is_set():  # the read made after the answer, while the bridge was busy
            begun_early.set()
            await late.wait()

    async def pause(request_id, command):
        await control(request_id, command)
        late.set()
        await asyncio.sleep(0.02)

    async with sessions.bridge.lock:
        begin = asyncio.create_task(sessions.begin("glance", "camera", deadline=0.1))
        youtube.refresh, youtube.control = refresh, pause
        await asyncio.wait_for(begun_early.wait(), 5)
    interruption = await begin
    assert list(held(sessions, interruption)) == [KEY]
    await sessions.end(interruption)
    assert youtube.calls == ["pause", "play"]


# --- nothing plays under an interruption that is still held --------------------------------------


@pytest.mark.parametrize("outer_first", [True, False])
@pytest.mark.parametrize("inner", ["guard", "begin", "release"])
@pytest.mark.parametrize("reads", [0, 1, 2, 3, None])
async def test_no_end_plays_a_film_under_another_interruption(reads, inner, outer_first):
    """A film loses the focus to the first surface, and pauses itself after the second interruption has
    read it `reads` times (None: once that is answered). Whatever ends first, only the last one plays."""
    sessions, youtube = await setup()
    outer = await sessions.begin("glance", "controls", pause=False)
    await seen_playing(sessions, outer)
    seen, control = 0, youtube.control

    async def refresh():
        nonlocal seen
        if seen == reads:
            paused(youtube)
        seen += 1

    async def checked(request_id, command):
        assert command != "play" or not sessions.interruptions, "it plays under the other one"
        await control(request_id, command)

    youtube.refresh, youtube.control = refresh, checked
    if inner == "release":
        second = (await sessions.begin_release("assist", "speech"))["interruption_id"]
    else:
        second = await sessions.begin("assist", "speech", pause=inner == "begin")
    youtube.refresh = lambda: asyncio.sleep(0)
    if youtube.state["media"]["state"] == "playing":
        await asyncio.sleep(0.02)
        paused(youtube)
    order = [outer, second] if outer_first else [second, outer]
    await sessions.end(order[0])
    assert "play" not in youtube.calls and list(held(sessions, order[1])) == [KEY]
    await sessions.end(order[1])
    assert youtube.calls[-1] == "play" and youtube.calls.count("play") == 1


async def test_a_film_that_an_end_would_play_is_taken_over_by_one_that_begins_meanwhile():
    sessions, youtube = await setup()
    first = await sessions.begin("glance", "camera")
    async with sessions.bridge.lock:  # a launch; `End` waits for it, and so does the second one
        ending = asyncio.create_task(sessions.end(first))
        await asyncio.sleep(0.01)
        second = await sessions.begin("assist", "speech", deadline=0.05)
    await ending
    assert youtube.calls == ["pause"]
    await sessions.end(second)
    assert youtube.calls == ["pause", "play"]


async def test_a_pause_confirmed_late_for_the_first_one_is_taken_over():
    """The first one's pause is still on its way when the second one is answered."""
    sessions, youtube = await setup()
    first = await sessions.begin("glance", "controls", pause=False)
    second = await sessions.begin("assist", "controls", pause=False)
    record = sessions.interruptions[first]
    await seen_playing(sessions, first)
    await seen_playing(sessions, second)
    sessions.interruptions[second]["played"].clear()  # as if it had not answered in time
    record["asked"].add(KEY)
    paused(youtube)
    await sessions.observe()
    await sessions.end(first)
    assert youtube.calls == []
    await sessions.end(second)
    assert youtube.calls == ["play"]


# --- a pause that comes through the bridge -------------------------------------------------------


@pytest.mark.parametrize("command", ["pause_all", "pause_active"])
@pytest.mark.parametrize("answered", [True, False])
async def test_a_global_pause_while_begin_waits_is_the_viewers(command, answered):
    sessions, youtube = await setup()
    async with sessions.bridge.lock:
        begin = asyncio.create_task(sessions.begin("glance", "camera", deadline=0.05))
        await asyncio.sleep(0.1 if answered else 0.01)
        pausing = asyncio.create_task(sessions.execute(command))
        await asyncio.sleep(0.1)
    await pausing
    await sessions.end(await begin)
    assert "play" not in youtube.calls and youtube.state["media"]["state"] == "paused"


async def test_a_pause_that_takes_effect_after_the_command_is_still_the_viewers():
    """The application accepts it and pauses a moment later; an interruption begins in between."""
    sessions, youtube = await setup()
    with sessions.commanded("vacuumtube", "pause"):
        pass  # accepted, and it still plays
    control = youtube.control

    async def slowly(request_id, command):
        await control(request_id, command)
        sessions.told.clear()  # by the time it is confirmed, the two seconds are over

    youtube.control = slowly
    interruption = await sessions.begin("glance", "camera")
    await sessions.end(interruption)
    assert youtube.calls == ["pause"]


@pytest.mark.parametrize("how", ["player", "global"])
async def test_a_play_after_the_viewers_pause_makes_the_film_resumable_again(how):
    sessions, youtube = await setup()
    with sessions.commanded("vacuumtube", "pause"):
        pass
    if how == "player":
        with sessions.commanded("vacuumtube", "play"):
            pass
    else:
        paused(youtube)
        await sessions.execute("resume_active")
    interruption = await sessions.begin("glance", "camera")
    await sessions.end(interruption)
    assert youtube.calls[-2:] == ["pause", "play"]


@pytest.mark.parametrize("pause", [True, False])
async def test_a_film_started_since_the_last_read_and_paused_before_the_answer_stays_paused(pause):
    """Another source is slow, so the reading that says playing is old when it is used."""
    sessions, youtube = await setup("idle")
    youtube.state["media"]["state"] = "playing"
    sessions.mpris.refresh = lambda: asyncio.sleep(0.3)

    async def refresh():
        youtube.state = {**youtube.state, "media": {"state": "paused", "content_id": "one"}}

    begin = asyncio.create_task(sessions.begin("glance", "camera", pause=pause, deadline=0.2))
    await asyncio.sleep(0.1)  # read as playing; paused by the viewer now, as the next read says
    youtube.refresh = refresh
    await sessions.end(await begin)
    assert "play" not in youtube.calls


async def test_a_film_the_viewer_plays_under_an_interruption_is_theirs():
    """Paused by the viewer before the first answer and played again since: another one that pauses it
    gives it back when it ends, and does not leave it paused for the first."""
    sessions, youtube = await setup()
    paused(youtube)
    first = await sessions.begin("glance", "controls", pause=False)
    youtube.state["media"]["state"] = "playing"
    await sessions.observe()
    second = await sessions.begin("assist", "speech")
    await sessions.end(second)
    assert youtube.calls == ["pause", "play"] and held(sessions, first) == {}
    await sessions.end(first)
    assert youtube.calls == ["pause", "play"]


async def test_a_film_that_was_buffering_when_the_second_one_began_is_taken_over():
    """It pauses itself between the reads of the second one, which had no hold on it until then."""
    sessions, youtube = await setup()
    first = await sessions.begin("glance", "controls", pause=False)
    await seen_playing(sessions, first)
    youtube.state["media"]["state"] = "buffering"
    await sessions.observe()
    reads = 0

    async def refresh():
        nonlocal reads
        reads += 1
        if reads == 2:
            paused(youtube)

    youtube.refresh = refresh
    second = await sessions.begin("assist", "speech")
    await sessions.end(first)
    assert youtube.calls == []
    await sessions.end(second)
    assert youtube.calls == ["play"]


async def test_a_pause_without_evidence_that_the_film_played_is_not_the_bridges():
    sessions, youtube = await setup()
    control = youtube.control

    async def silent(request_id, command):
        await control(request_id, command)
        youtube.found = None

    youtube.control = silent
    await sessions.end(await sessions.begin("glance", "camera"))
    assert youtube.calls == ["pause"]


@pytest.mark.parametrize("command", ["pause_all", "pause_active"])
@pytest.mark.parametrize("pause", [True, False])
async def test_a_global_pause_of_a_film_that_a_launch_has_just_started_is_the_viewers(command, pause):
    """The bridge did not know the film when the command came, and `Begin` was in the queue before it."""
    sessions, youtube = await setup()
    youtube.state["ready"] = False
    await sessions.observe()
    assert sessions.players == {}
    async with sessions.bridge.lock:  # the launch
        interruption = await sessions.begin("glance", "camera", pause=pause, deadline=0.05)
        youtube.state["ready"] = True
        pausing = asyncio.create_task(sessions.execute(command))
        await asyncio.sleep(0.02)
    await pausing
    assert held(sessions, interruption) == {}
    await sessions.end(interruption)
    assert youtube.calls == ["pause"]


async def test_a_global_pause_that_was_confirmed_says_nothing_about_the_next_one_of_an_mpris_player():
    sessions, _ = await setup("idle", {"mpris::1": mpris_player()})
    await sessions.execute("pause_all")
    sessions.mpris.players["mpris::1"]["state"] = "playing"  # by the viewer, at once
    await sessions.end(await sessions.begin("glance", "camera"))
    assert [command for _, command in sessions.mpris.calls] == ["pause", "pause", "play"]


class SlowApp(RealHook):
    """An application that takes `delays` for its next answers, and none after them."""

    app = label = "vacuumtube"

    def __init__(self):
        super().__init__(True)
        self.playback, self.audio, self.delays, self.calls = "playing", True, [], []

    async def transport(self, payload):
        request = json.loads(payload)
        if self.delays:
            await asyncio.sleep(self.delays.pop(0))
        if request["command"] != "get_state":
            self.calls.append(request["command"])
            self.playback = {"play": "playing", "pause": "paused"}[request["command"]]
            self.audio = not request.get("release_audio")
        media = {"state": self.playback, "content_id": "one", "audio_open": self.audio}
        capabilities = ["play", "pause", "release_audio"]
        result = {"protocol": 1, "ready": True, "content_types": [], "capabilities": capabilities}
        return json.dumps({"id": request["id"], "ok": True, "result": {**result, "media": media}})


async def slow_app(*delays):
    app = SlowApp()
    sessions = controller({"vacuumtube": app})
    app.on_change = functools.partial(sessions.noticed, app)
    await sessions.observe()
    app.delays = list(delays)
    return sessions, app


@pytest.mark.parametrize(
    "delays,plays",
    [
        ([0.2] * 20, True),
        ([0, 0.6], True),  # one slow answer right before the pause: it is read once more
        ([0, 0.6, 0.6], False),  # then the bridge no longer knows that it played until its pause
    ],
)
@pytest.mark.parametrize("release", [False, True])
async def test_an_application_that_answers_slowly(delays, plays, release):
    sessions, app = await slow_app(*delays)
    if release:
        interruption = (await sessions.begin_release("glance", "camera"))["interruption_id"]
    else:
        interruption = await sessions.begin("glance", "camera", deadline=3)
    await sessions.end(interruption)
    assert app.calls == (["pause", "play"] if plays else ["pause"])


@pytest.mark.parametrize("release,plays", [(False, True), (True, False)])
async def test_an_application_whose_every_answer_takes_too_long(release, plays):
    """`Begin` answers before the pausing is done and sees it play after that; `release_audio` waits."""
    sessions, app = await slow_app(*[0.6] * 12)
    if release:
        interruption = (await sessions.begin_release("glance", "camera"))["interruption_id"]
    else:
        interruption = await sessions.begin("glance", "camera")
    await sessions.end(interruption)
    assert app.calls == (["pause", "play"] if plays else ["pause"])


@pytest.mark.parametrize(
    "announced,plays", [((), True), (("paused",), False), (("playing", "paused"), False)]
)
async def test_what_an_mpris_player_announces_around_the_bridges_pause(announced, plays):
    """A pause between the last answer and the bridge's own, or a play right after it, is the viewer's."""
    sessions, _ = await setup("idle", {"mpris::1": mpris_player()})
    control = sessions.mpris.control

    async def around(key, command):
        if command == "play" or announced != ("paused",):
            result = await control(key, command)
            sent = True
        else:
            sent = False
        await asyncio.sleep(0.01)
        if command == "pause":
            for state in announced:
                sessions.transition(key, "", state)
        await asyncio.sleep(0.01)
        return result if sent else await control(key, command)

    sessions.mpris.control = around
    await sessions.end(await sessions.begin("glance", "camera"))
    assert [command for _, command in sessions.mpris.calls] == (["pause", "play"] if plays else ["pause"])


@pytest.mark.parametrize(
    "found,told,plays",
    [("playing", False, True), ("playing", True, False), ("paused", False, False)],
)
async def test_an_unconfirmed_pause_is_the_bridges_only_if_nobody_else_paused(found, told, plays, caplog):
    """The player shows the pause only after the bridge has stopped waiting for it."""
    sessions, _ = await setup("idle", {"mpris::1": mpris_player()})
    control = sessions.mpris.control

    async def unconfirmed(key, command):
        if command == "play":
            return await control(key, command)
        sessions.mpris.calls.append((key, command))
        sessions.mpris.found = (found, *[asyncio.get_running_loop().time()] * 2)
        if told:  # the viewer pauses it through the bridge at this moment
            sessions.told[key] = asyncio.get_running_loop().time() + 0.05
            await asyncio.sleep(0.01)
        raise BridgeError("state_not_confirmed", "no")

    sessions.mpris.control = unconfirmed
    sessions.mpris.look = lambda key: asyncio.sleep(0, "unknown")
    caplog.set_level(logging.INFO, "bigscreen_bridge.sessions")
    interruption = await sessions.begin("glance", "camera")
    await asyncio.sleep(0.1)
    sessions.interruptions[interruption]["played"].clear()  # only the bridge's own pause may count
    sessions.mpris.players["mpris::1"]["state"] = "paused"
    await sessions.end(interruption)
    assert [command for _, command in sessions.mpris.calls] == (["pause", "play"] if plays else ["pause"])
    reason = "it was paused through the bridge" if told else "it was paused already"
    expected = [] if plays else [f"another player stays paused after glance: {reason}"]
    assert [text for text in caplog.messages if "stays paused" in text] == expected
