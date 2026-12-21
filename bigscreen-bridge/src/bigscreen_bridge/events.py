"""Events derived from successive component states, so components need no event channel.

`derive` compares the components seen last time with those seen now. Event data carries ids,
types and enumerations only: never titles, URLs or anything a person said.
"""

import re

PRESENTATIONS = {"passive": 0, "interactive": 1, "fullscreen": 2}
OUTCOMES = ("done", "cancelled", "error")
VALUE_LIMIT = 128
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _clean(data):
    """Keep only short plain strings, integers and nulls."""
    return {
        key: value
        for key, value in data.items()
        if value is None
        or type(value) is int
        or (isinstance(value, str) and len(value) <= VALUE_LIMIT and not CONTROL.search(value))
    }


def _object(value):
    return value if isinstance(value, dict) else None


def _outcome(previous, current):
    reported = current.get("last_outcome")
    if reported in OUTCOMES:
        return reported
    left = previous.get("state")
    return "error" if left == "error" else "done" if left in ("responding", "executing") else "cancelled"


def _assist(previous, current):
    was, now = previous.get("state"), current.get("state")
    if was == now:
        return []
    if was == "idle":
        return [("assist_activated", {})]
    if now == "idle":
        return [("assist_completed", {"outcome": _outcome(previous, current)})]
    return []


def _ambient(previous, current):
    was, now = previous.get("state"), current.get("state")
    if was != "active" and now == "active":
        started = {"source": current.get("source"), "collection": current.get("collection")}
        return [("ambient_started", started)]
    if was == "active" and now != "active":
        return [("ambient_stopped", {})]
    return []


# What every overlay event says about the overlay, null when Glance does not report it.
OVERLAY_FIELDS = ("overlay_id", "key", "content_type", "presentation", "camera", "experience")
CONTENT_FIELDS = ("key", "content_type", "camera", "experience")  # a keyed show can change these
UNKNOWN = "unknown"  # a dismissal Glance gave no reason for (a Glance from before reasons)
GONE = "unavailable"  # Glance left the bus while it showed the overlay
PREEMPTED = "preempted"  # a higher priority overlay took the screen; this one waits in the queue
RECORDS = "overlay_events"  # Glance's feature: it records every dismissal in `last_dismissed`


def _overlay(active, *extra):
    return {key: active.get(key) for key in OVERLAY_FIELDS + extra}


def _dismissed(overlay, reason=UNKNOWN):
    return (
        "overlay_dismissed",
        {**_overlay(overlay), "reason": reason if isinstance(reason, str) else UNKNOWN},
    )


def _new_dismissal(previous, current):
    """Glance's record of its latest dismissal, when it is not the one seen last time."""
    record = _object(current.get("last_dismissed"))
    return record if record and record != _object(previous.get("last_dismissed")) else None


def _records(state):
    features = state.get("features")
    return isinstance(features, list) and RECORDS in features


def _glance(previous, current):
    events = []
    before, after = _object(previous.get("active")), _object(current.get("active"))
    record = _new_dismissal(previous, current)
    gone = before and (not after or before.get("overlay_id") != after.get("overlay_id"))
    matched = gone and record and record.get("overlay_id") == before.get("overlay_id")
    if matched:
        # Glance's record carries the reason; the overlay as last seen fills in what it leaves out.
        events.append(_dismissed({**before, **record}, record.get("reason")))
    elif gone and not after:
        events.append(_dismissed(before))
    elif gone and _records(current):
        # Glance records every dismissal: one that left the screen without a record was sent back
        # to the queue. Without records it stays unreported, as before.
        events.append(("overlay_hidden", {**_overlay(before), "reason": PREEMPTED}))
    if record and not matched:
        # One that came and went between two reads, or a queued one: Glance's record is all there is.
        events.append(_dismissed(record, record.get("reason")))
    if after and (not before or before.get("overlay_id") != after.get("overlay_id")):
        events.append(("overlay_shown", _overlay(after, "priority", "expires_at")))
    elif before and after:
        if any(before.get(key) != after.get(key) for key in CONTENT_FIELDS):
            events.append(("overlay_updated", _overlay(after)))  # a keyed show replaced it in place
        was = PRESENTATIONS.get(before.get("presentation"), 0)
        now = PRESENTATIONS.get(after.get("presentation"), 0)
        if now != was:
            events.append(("overlay_expanded" if now > was else "overlay_minimized", _overlay(after)))
    was, now = previous.get("experience"), current.get("experience")
    if was != now:
        if was is not None:
            events.append(("experience_closed", {"experience": was}))
        if now is not None:
            events.append(("experience_opened", {"experience": now}))
    return events


DERIVE = {
    "glance": _glance,
    "ambient": _ambient,
    "assist": _assist,
    # Couchloom Cast: only its arrival and departure. What it plays is in its state, and the
    # application's own player reports the playback; an event would only repeat them.
    "cast": lambda previous, current: [],
}


def derive(previous, current):
    """[(event name, data)] for the changes from `previous` to `current` (name -> state)."""
    events = []
    for name, rule in DERIVE.items():
        if name in current and name not in previous:
            events.append(("component_available", {"component": name}))  # its arrival only
        elif name in previous and name not in current:
            showing = _object(previous[name].get("active")) if name == "glance" else None
            if showing:  # its overlay went with it; said first, while the component still counts
                events.append(_dismissed(showing, GONE))
            events.append(("component_unavailable", {"component": name}))
        elif name in current:
            events += rule(previous[name], current[name])
    return [(event, _clean(data)) for event, data in events]
