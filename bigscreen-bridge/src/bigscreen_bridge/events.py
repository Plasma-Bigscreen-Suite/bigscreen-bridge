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


def _overlay(active):
    return {key: active.get(key) for key in ("overlay_id", "key", "content_type", "presentation", "priority")}


def _glance(previous, current):
    events = []
    before, after = _object(previous.get("active")), _object(current.get("active"))
    if after and (not before or before.get("overlay_id") != after.get("overlay_id")):
        events.append(("overlay_shown", _overlay(after)))
    elif before and not after:
        events.append(("overlay_dismissed", {"overlay_id": before.get("overlay_id")}))
    elif before and after:
        was = PRESENTATIONS.get(before.get("presentation"), 0)
        now = PRESENTATIONS.get(after.get("presentation"), 0)
        if now != was:
            name = "overlay_expanded" if now > was else "overlay_minimized"
            data = {"overlay_id": after.get("overlay_id"), "presentation": after.get("presentation")}
            events.append((name, data))
    was, now = previous.get("experience"), current.get("experience")
    if was != now:
        if was is not None:
            events.append(("experience_closed", {"experience": was}))
        if now is not None:
            events.append(("experience_opened", {"experience": now}))
    return events


DERIVE = {"glance": _glance, "ambient": _ambient, "assist": _assist}


def derive(previous, current):
    """[(event name, data)] for the changes from `previous` to `current` (name -> state)."""
    events = []
    for name, rule in DERIVE.items():
        if name in current and name not in previous:
            events.append(("component_available", {"component": name}))  # its arrival only
        elif name in previous and name not in current:
            events.append(("component_unavailable", {"component": name}))
        elif name in current:
            events += rule(previous[name], current[name])
    return [(event, _clean(data)) for event, data in events]
