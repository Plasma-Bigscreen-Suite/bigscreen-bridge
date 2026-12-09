"""An overlay's life as Home Assistant hears of it: shown, expanded, minimized, dismissed and why.

Pure: event derivation from two Glance states, and the `key` form of expand, minimize and dismiss.
"""

import pytest
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.component_commands import validate
from bigscreen_bridge.events import derive
from component_peers import state_of

DOOR = {
    "overlay_id": "ov-1",
    "key": "doorbell",
    "content_type": "camera",
    "presentation": "passive",
    "title": "Front door",
    "priority": 80,
    "expandable": True,
    "camera": "camera.front_door",
    "expires_at": None,
}
# What every overlay event says about the doorbell overlay.
ABOUT = {
    "overlay_id": "ov-1",
    "key": "doorbell",
    "content_type": "camera",
    "presentation": "passive",
    "camera": "camera.front_door",
    "experience": None,
}


def glance(active=None, last=None, **changes):
    state = state_of("glance", state="passive" if active else "idle", active=active, **changes)
    if last is not None:
        state["last_dismissed"] = last
    return {"glance": state}


def record(reason, **changes):
    """Glance's record of the dismissal of the doorbell overlay."""
    return {"overlay_id": "ov-1", "key": "doorbell", "reason": reason, "at": 1796000000, **changes}


def test_a_persistent_camera_is_shown_with_its_entity_and_no_end():
    assert derive(glance(), glance(DOOR)) == [
        ("overlay_shown", {**ABOUT, "priority": 80, "expires_at": None})
    ]


@pytest.mark.parametrize("reason", ["timeout", "user", "command", "locked", "error"])
def test_a_dismissal_carries_glance_s_reason(reason):
    assert derive(glance(DOOR), glance(last=record(reason))) == [
        ("overlay_dismissed", {**ABOUT, "reason": reason})
    ]


def test_the_record_completes_and_corrects_the_overlay_as_last_seen():
    # Expanded to fullscreen after the last read, then dismissed: Glance knows the last presentation.
    last = record("user", presentation="fullscreen")
    events = derive(glance(DOOR), glance(last=last))
    assert events == [("overlay_dismissed", {**ABOUT, "presentation": "fullscreen", "reason": "user"})]


RECORDING = {"features": ["key_targets", "overlay_events"]}  # the Glance that records dismissals
GARDEN = {**DOOR, "overlay_id": "ov-2", "key": "garden", "camera": "camera.garden"}


def test_a_dismissed_overlay_is_reported_before_the_next_one_is_shown():
    events = derive(glance(DOOR, **RECORDING), glance(GARDEN, last=record("timeout"), **RECORDING))
    assert [name for name, _ in events] == ["overlay_dismissed", "overlay_shown"]
    assert events[0][1] == {**ABOUT, "reason": "timeout"}
    assert events[1][1]["overlay_id"] == "ov-2" and events[1][1]["camera"] == "camera.garden"


def test_an_overlay_sent_back_to_the_queue_is_hidden_then_shown_again():
    hidden = derive(glance(DOOR, **RECORDING), glance(GARDEN, **RECORDING))
    assert hidden[0] == ("overlay_hidden", {**ABOUT, "reason": "preempted"})
    assert hidden[1][0] == "overlay_shown"
    back = derive(
        glance(GARDEN, **RECORDING), glance(DOOR, last=record("timeout", overlay_id="ov-2"), **RECORDING)
    )
    assert [name for name, _ in back] == ["overlay_dismissed", "overlay_shown"]
    assert back[1][1]["overlay_id"] == "ov-1"


def test_without_records_an_overlay_that_lost_the_screen_is_only_followed_by_the_next():
    assert [name for name, _ in derive(glance(DOOR), glance(GARDEN))] == ["overlay_shown"]
    assert [name for name, _ in derive(glance(DOOR), glance(GARDEN, features="overlay_events"))] == [
        "overlay_shown"
    ]


def test_a_keyed_show_that_changes_the_camera_in_place_is_an_update():
    same_id = {**DOOR, "camera": "camera.garden", "title": "Garden"}
    assert derive(glance(DOOR), glance(same_id)) == [
        ("overlay_updated", {**ABOUT, "camera": "camera.garden"})
    ]
    # A new title or end alone is not announced.
    assert derive(glance(DOOR), glance({**DOOR, "title": "Door", "expires_at": 1796000100})) == []


def test_an_update_and_an_expansion_together_are_both_reported():
    both = {**DOOR, "camera": "camera.garden", "presentation": "fullscreen"}
    assert [name for name, _ in derive(glance(DOOR), glance(both))] == ["overlay_updated", "overlay_expanded"]


def test_an_overlay_that_came_and_went_between_two_reads_is_reported_from_the_record():
    last = {"overlay_id": "ov-7", "key": "doorbell", "content_type": "camera", "reason": "timeout"}
    events = derive(glance(), glance(last=last))
    assert events == [
        (
            "overlay_dismissed",
            {
                "overlay_id": "ov-7",
                "key": "doorbell",
                "content_type": "camera",
                "presentation": None,
                "camera": None,
                "experience": None,
                "reason": "timeout",
            },
        )
    ]


def test_a_record_about_another_overlay_does_not_give_its_reason_away():
    # The overlay on screen vanished without a record of its own; a queued one was dismissed.
    queued = {"overlay_id": "ov-3", "reason": "command"}
    events = derive(glance(DOOR), glance(last=queued))
    assert events == [
        ("overlay_dismissed", {**ABOUT, "reason": "unknown"}),
        ("overlay_dismissed", {**dict.fromkeys(ABOUT), "overlay_id": "ov-3", "reason": "command"}),
    ]


def test_the_same_record_is_reported_once():
    once = glance(last=record("timeout"))
    assert derive(once, once) == []
    assert derive(once, glance(DOOR, last=record("timeout")))[0][0] == "overlay_shown"


@pytest.mark.parametrize("reason", [None, 7, ["user"]])
def test_a_reason_that_is_not_text_is_unknown(reason):
    events = derive(glance(DOOR), glance(last=record(reason)))
    assert events == [("overlay_dismissed", {**ABOUT, "reason": "unknown"})]


def test_a_malformed_record_is_ignored():
    assert derive(glance(DOOR), glance(last="ov-1")) == [
        ("overlay_dismissed", {**ABOUT, "reason": "unknown"})
    ]


def test_a_reason_never_carries_text():
    events = derive(glance(DOOR), glance(last=record("x" * 300)))
    assert events == [("overlay_dismissed", ABOUT)]  # too long: left out, as any value is


def test_glance_leaving_the_bus_dismisses_what_it_showed_first():
    assert derive(glance(DOOR), {}) == [
        ("overlay_dismissed", {**ABOUT, "reason": "unavailable"}),
        ("component_unavailable", {"component": "glance"}),
    ]
    assert derive(glance(), {}) == [("component_unavailable", {"component": "glance"})]


def test_glance_arriving_with_an_overlay_reports_only_its_arrival():
    # The snapshot carries the overlay; nothing about it is announced again.
    assert derive({}, glance(DOOR, last=record("timeout"))) == [
        ("component_available", {"component": "glance"})
    ]


def test_expanding_and_minimizing_name_the_overlay():
    full = {**DOOR, "presentation": "fullscreen"}
    assert derive(glance(DOOR), glance(full)) == [
        ("overlay_expanded", {**ABOUT, "presentation": "fullscreen"})
    ]
    assert derive(glance(full), glance(DOOR)) == [("overlay_minimized", ABOUT)]


def test_an_experience_overlay_names_its_experience():
    controls = {"overlay_id": "ov-4", "content_type": "experience", "experience": "tv-controls"}
    shown = derive(glance(), glance({**controls, "presentation": "interactive"}))
    assert shown[0][1]["experience"] == "tv-controls"


# The `key` form of expand, minimize and dismiss.

STATE = state_of("glance", active=DOOR)


@pytest.mark.parametrize("command", ["glance_expand", "glance_minimize", "glance_dismiss"])
def test_a_key_names_the_overlay_on_screen(command):
    assert validate(command, {"id": "c", "command": command, "key": "doorbell"}, STATE) == {
        "overlay_id": "ov-1"
    }


def test_without_a_key_arguments_pass_unchanged():
    assert validate("glance_dismiss", {"id": "c", "command": "glance_dismiss"}, STATE) == {}
    request = {"id": "c", "command": "glance_dismiss", "overlay_id": "ov-9"}
    assert validate("glance_dismiss", request, STATE) == {"overlay_id": "ov-9"}


@pytest.mark.parametrize(
    "state",
    [
        STATE | {"active": None},
        STATE | {"active": {**DOOR, "key": "garden"}},
        STATE | {"active": {**DOOR, "key": None}},
        STATE | {"active": {k: v for k, v in DOOR.items() if k != "overlay_id"}},
        STATE | {"active": {**DOOR, "overlay_id": "bad id"}},
        STATE | {"active": ["doorbell"]},
    ],
)
def test_a_key_not_on_screen_is_not_found(state):
    with pytest.raises(BridgeError) as error:
        validate("glance_dismiss", {"id": "c", "command": "glance_dismiss", "key": "doorbell"}, state)
    assert error.value.code == "not_found"


@pytest.mark.parametrize(
    "arguments",
    [
        {"key": "doorbell", "overlay_id": "ov-1"},
        {"key": "doorbell", "all": True},
        {"key": "Door Bell"},
        {"key": ""},
        {"key": "k" * 65},
        {"key": 7},
    ],
)
def test_a_malformed_key_request_is_invalid(arguments):
    with pytest.raises(BridgeError) as error:
        validate("glance_dismiss", {"id": "c", "command": "glance_dismiss", **arguments}, STATE)
    assert error.value.code == "invalid_request"


@pytest.mark.parametrize("command", ["glance_expand", "glance_minimize", "glance_dismiss"])
def test_a_glance_that_takes_keys_gets_the_key_itself(command):
    # It also finds a queued overlay by its key, which the bridge cannot see.
    state = STATE | RECORDING | {"active": None}
    assert validate(command, {"id": "c", "command": command, "key": "doorbell"}, state) == {"key": "doorbell"}
    with pytest.raises(BridgeError) as error:
        validate(command, {"id": "c", "command": command, "key": "doorbell", "overlay_id": "ov-1"}, state)
    assert error.value.code == "invalid_request"


def test_show_open_and_toggle_take_no_key_of_this_kind():
    with pytest.raises(BridgeError) as error:
        validate("glance_toggle", {"id": "c", "command": "glance_toggle", "key": "doorbell"}, STATE)
    assert error.value.code == "invalid_request"


def test_only_key_targets_means_glance_takes_the_key_itself():
    state = STATE | {"features": ["overlay_events"]}
    request = {"id": "c", "command": "glance_dismiss", "key": "doorbell"}
    assert validate("glance_dismiss", request, state) == {"overlay_id": "ov-1"}
