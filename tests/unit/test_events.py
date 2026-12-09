"""Events derived from two successive component snapshots (pure)."""

import pytest
from bigscreen_bridge.events import derive
from component_peers import state_of

OVERLAY = {
    "overlay_id": "ov-1",
    "key": "doorbell",
    "content_type": "camera",
    "presentation": "passive",
    "title": "Front door",
    "priority": 80,
    "camera": "camera.front_door",
    "expandable": True,
    "expires_at": 1796000000,
}


def glance(**changes):
    return {"glance": state_of("glance", **changes)}


def overlay(**changes):
    return {**OVERLAY, **changes}


def test_component_available_and_unavailable():
    assert derive({}, glance()) == [("component_available", {"component": "glance"})]
    assert derive(glance(), {}) == [("component_unavailable", {"component": "glance"})]


def test_a_component_that_appears_reports_only_its_arrival():
    showing = glance(state="passive", active=OVERLAY, experience="camera")
    assert derive({}, showing) == [("component_available", {"component": "glance"})]
    # Leaving takes its overlay with it, which is said first (reason `unavailable`).
    assert [name for name, _ in derive(showing, {})] == ["overlay_dismissed", "component_unavailable"]


def test_no_change_no_events():
    everything = {name: state_of(name) for name in ("glance", "ambient", "assist")}
    assert derive(everything, everything) == []
    assert derive({}, {}) == []


def assist(state, **changes):
    return {"assist": state_of("assist", state=state, **changes)}


def test_assist_activated_and_busy_states_in_between():
    assert derive(assist("idle"), assist("wake")) == [("assist_activated", {})]
    assert derive(assist("listening"), assist("processing")) == []


@pytest.mark.parametrize(
    "left,outcome",
    [
        ("error", "error"),
        ("responding", "done"),
        ("executing", "done"),
        ("wake", "cancelled"),
        ("listening", "cancelled"),
        ("processing", "cancelled"),
    ],
)
def test_assist_completed_is_inferred_without_last_outcome(left, outcome):
    assert derive(assist(left), assist("idle")) == [("assist_completed", {"outcome": outcome})]


@pytest.mark.parametrize("reported", ["done", "cancelled", "error"])
def test_assist_completed_uses_the_reported_outcome(reported):
    events = derive(assist("responding"), assist("idle", last_outcome=reported))
    assert events == [("assist_completed", {"outcome": reported})]


def test_an_unknown_reported_outcome_falls_back_to_inference():
    events = derive(assist("executing"), assist("idle", last_outcome="maybe"))
    assert events == [("assist_completed", {"outcome": "done"})]


def ambient(state, **changes):
    return {"ambient": state_of("ambient", state=state, **changes)}


def test_ambient_started_and_stopped():
    started = derive(ambient("idle"), ambient("active", source="immich", collection="album:7"))
    assert started == [("ambient_started", {"source": "immich", "collection": "album:7"})]
    assert derive(ambient("active"), ambient("idle")) == [("ambient_stopped", {})]
    assert derive(ambient("active"), ambient("active", collection="cities")) == []


def test_overlay_shown_with_ids_and_types_only():
    events = derive(glance(), glance(state="passive", active=OVERLAY))
    assert events == [
        (
            "overlay_shown",
            {
                "overlay_id": "ov-1",
                "key": "doorbell",
                "content_type": "camera",
                "presentation": "passive",
                "camera": "camera.front_door",
                "experience": None,
                "priority": 80,
                "expires_at": 1796000000,
            },
        )
    ]


def test_overlay_expanded_minimized_and_dismissed():
    passive = glance(state="passive", active=OVERLAY)
    full = glance(state="fullscreen", active=overlay(presentation="fullscreen"))
    interactive = glance(state="interactive", active=overlay(presentation="interactive"))
    same = {"overlay_id": "ov-1", "key": "doorbell", "content_type": "camera", "camera": "camera.front_door"}
    same["experience"] = None
    assert derive(passive, full) == [("overlay_expanded", {**same, "presentation": "fullscreen"})]
    assert derive(full, interactive) == [("overlay_minimized", {**same, "presentation": "interactive"})]
    assert derive(full, passive) == [("overlay_minimized", {**same, "presentation": "passive"})]
    # A Glance that reports no reason: the overlay as last seen, and `unknown`.
    dismissed = {**same, "presentation": "passive", "reason": "unknown"}
    assert derive(passive, glance()) == [("overlay_dismissed", dismissed)]
    assert derive(passive, glance(state="passive", active=overlay(title="Changed"))) == []


def test_a_replaced_overlay_is_shown_not_dismissed():
    events = derive(glance(active=OVERLAY), glance(active=overlay(overlay_id="ov-2", key=None)))
    assert [name for name, _ in events] == ["overlay_shown"]
    assert events[0][1]["overlay_id"] == "ov-2" and events[0][1]["key"] is None


def test_experience_opened_and_closed():
    assert derive(glance(), glance(experience="camera")) == [("experience_opened", {"experience": "camera"})]
    assert derive(glance(experience="camera"), glance()) == [("experience_closed", {"experience": "camera"})]
    assert derive(glance(experience="camera"), glance(experience="tv-controls")) == [
        ("experience_closed", {"experience": "camera"}),
        ("experience_opened", {"experience": "tv-controls"}),
    ]


def test_a_malformed_active_overlay_counts_as_none():
    assert derive(glance(active="ov-1"), glance(active=["x"])) == []


def test_data_never_carries_text_or_urls():
    url = "https://ha.example/api/camera_proxy/camera.front_door?authSig=secret"
    shown = overlay(title=url, key="k" * 300, content_type="line\nbreak", priority=True)
    events = derive(glance(), glance(active=shown, state="passive"))
    assert events == [
        (
            "overlay_shown",
            {
                "overlay_id": "ov-1",
                "presentation": "passive",
                "camera": "camera.front_door",
                "experience": None,
                "expires_at": 1796000000,
            },
        )
    ]
    assert "authSig" not in repr(events)
