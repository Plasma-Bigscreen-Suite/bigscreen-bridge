"""Pause Sendspin's music when another app starts playing on this TV.

Edge-triggered: only a player that *starts* playing while the music plays causes a
pause, so music resumed by hand during a video is left alone. Nothing is resumed
automatically. The setting is stored in a user-private file next to the bridge config.
"""

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path

from .adapters import BridgeError

LOG = logging.getLogger(__name__)
# Only real playback: a player stuck buffering (VacuumTube on a video that never loads)
# would otherwise already count as playing and hide the moment it really starts.
PLAYING = ("playing",)


def players_playing(snapshot):
    """Names of the non-Couchside players playing: the app, else the MPRIS player's name or ID."""
    names = set()
    for app in snapshot.get("apps", []):
        media = app.get("media")
        if app.get("id") != "couchside" and isinstance(media, dict) and media.get("state") in PLAYING:
            names.add(app["id"])
    for player in snapshot.get("sessions", []):
        if (
            str(player.get("id", "")).startswith("app:")
            or player.get("role") == "music_assistant"
            or player.get("app") == "couchside"
            or not player.get("available", True)
        ):
            continue
        if player.get("state") in PLAYING:
            names.add(player.get("app") or player.get("name") or player.get("id"))
    return names


class MusicAutoPause:
    def __init__(self, path=None, default=True, clock=lambda: datetime.now(UTC)):
        self.path = Path(path) if path else None
        self.clock = clock
        self.enabled = self._load(default)
        self.seen = None  # players playing at the last check; None until the first one
        self.last = None  # the last automatic pause: {"at", "app", "ok", "error"}

    def _load(self, default):
        try:
            value = json.loads(self.path.read_text()).get("auto_pause") if self.path else None
        except (OSError, ValueError, AttributeError):
            value = None
        return value if isinstance(value, bool) else bool(default)

    def set(self, enabled):
        if not isinstance(enabled, bool):
            raise BridgeError("invalid_request", "enabled must be true or false")
        if self.path:
            temporary = self.path.with_suffix(".tmp")
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as stream:
                json.dump({"auto_pause": enabled}, stream)
            os.replace(temporary, self.path)
        changed, self.enabled = self.enabled != enabled, enabled
        return {"enabled": enabled, "changed": changed}

    def due(self, snapshot, music_state):
        """The player that just started over playing music, or None. Call once per refresh."""
        current = players_playing(snapshot)
        previous, self.seen = self.seen, current
        if previous is None or not self.enabled or music_state != "playing":
            return None
        started = sorted(str(name) for name in current - previous)
        return started[0] if started else None

    def record(self, app, error=None):
        self.last = {
            "at": self.clock().isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "app": app,
            "ok": error is None,
            "error": getattr(error, "code", None) if error else None,
        }
        if error:
            LOG.warning("Could not pause Sendspin for %s (%s)", app, self.last["error"] or "error")
        else:
            LOG.info("Paused Sendspin because %s started playing", app)
