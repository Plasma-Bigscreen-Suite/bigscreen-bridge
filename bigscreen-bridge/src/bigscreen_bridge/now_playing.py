"""What the TV is playing, and in which app, chosen from a snapshot.

Candidates are the apps whose own hook reports media (Stremio, Flimmer, VacuumTube)
and the MPRIS players the bridge sees, Sendspin among them (Couchside's music). The
focused app wins when it is playing; otherwise any playing app; otherwise the focused
app when paused; otherwise nothing.
"""

PLAYING = ("playing", "buffering")
FIELDS = ("artist", "album", "album_artist", "genre", "position", "duration", "updated_at")


def _title(media):
    if media.get("title"):
        return media["title"]
    channel = media.get("channel") or {}
    return (channel.get("current") or {}).get("title") or channel.get("name") or None


def _entry(app, state, media, source):
    entry = {
        "app": app,
        "state": state,
        "source": source,
        "title": _title(media),
        "image_url": media.get("image_url") or media.get("poster") or None,
    }
    entry.update({key: media.get(key) for key in FIELDS if media.get(key) is not None})
    return entry


def candidates(snapshot):
    found = []
    for app in snapshot.get("apps", []):
        media = app.get("media")
        if isinstance(media, dict) and media.get("state"):
            found.append(_entry(app["id"], media["state"], media, "app"))
    for player in snapshot.get("sessions", []):
        if str(player.get("id", "")).startswith("app:") or not player.get("available", True):
            continue
        found.append(_entry(player.get("app"), player.get("state"), player.get("media") or {}, "mpris"))
    return found


def choose(snapshot):
    found = candidates(snapshot)
    active = snapshot.get("active_app")
    playing = [entry for entry in found if entry["state"] in PLAYING]
    for entry in playing:
        if active and entry["app"] == active:
            return entry
    if playing:
        return playing[0]
    return next((e for e in found if active and e["app"] == active and e["state"] == "paused"), None)
