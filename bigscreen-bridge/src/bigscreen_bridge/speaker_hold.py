"""Keep the TV's speaker off while a video app is in front.

Couchside's supervisor keeps the Sendspin daemon off while its `sendspin.hold` file says so:
`{"until": <Unix time>, "reason": "<app>"}`, honoured only while `until` is in the future and at
most 120 s ahead. While Stremio TV, Flimmer or VacuumTube is the app in front the bridge writes
the file with `until` a minute ahead and writes it again every 20 s; as soon as none is in
front it deletes the file, so the speaker comes back. A bridge that stops or stalls lets the
hold run out on its own.

The file is written only into Couchside's existing state directory (Couchside installed and
run once); the bridge never creates Couchside's directories. Nothing here raises: a failed
write or delete is logged once per streak of failures and tried again on the next refresh.
"""

import contextlib
import json
import logging
import os
import time
from pathlib import Path

from .adapters import VIDEO_APPS
from .sendspin import DEFAULT_ROOT

LOG = logging.getLogger(__name__)
FILE = "sendspin.hold"
HOLD_SECONDS = 60  # how far ahead `until` is written
REWRITE_SECONDS = 20  # how often the file is written again while held


class SpeakerHold:
    """The hold file under Couchside's Flatpak home `root`, on wall clock `clock` (seconds)."""

    def __init__(self, root=DEFAULT_ROOT, clock=time.time):
        self.directory = Path(root) / ".local/state/couchside"
        self.path = self.directory / FILE
        self.clock = clock
        self.reason = None  # the video app in front, or None
        self.written = None  # (reason, at) of the file this bridge last put in place, or None
        self.leftover = True  # a file from an earlier run may be there until the first update
        self.failing = set()  # operations failing right now ("write", "delete"): logged once each

    @property
    def held(self):
        return self.written is not None

    def state(self):
        """The snapshot's `speaker_hold`."""
        return {"held": self.held, "reason": self.written[0] if self.written else None}

    def placing(self, active_app):
        """Whether `active_app` in front starts a hold: a video app, while none was in front."""
        return active_app in VIDEO_APPS and self.reason is None

    def update(self, active_app):
        """Place, renew or release the hold for the app in front; True when the state changed."""
        before = self.state()
        self.reason = active_app if active_app in VIDEO_APPS else None
        if self.reason is None:
            if self.written or self.leftover:
                self._delete()
        elif self.directory.is_dir():
            now = self.clock()
            reason, at = self.written or (None, None)
            # A clock set back counts as due, or the hold could run out before the next write.
            if reason != self.reason or not 0 <= now - at < REWRITE_SECONDS:
                self._write(now)
        return self.state() != before

    def release(self):
        """On shutdown: delete the file if this bridge put it there."""
        self.reason = None
        if self.written:
            self._delete()

    def _write(self, now):
        temporary = self.path.with_name(FILE + ".tmp")
        content = json.dumps({"until": int(now) + HOLD_SECONDS, "reason": self.reason})
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as stream:
                os.fchmod(stream.fileno(), 0o600)  # a temporary file left by a crash keeps its mode
                stream.write(content)
            os.replace(temporary, self.path)
        except OSError as exc:
            with contextlib.suppress(OSError):
                temporary.unlink()
            # The file in place, if any, is unchanged: `written` still describes it.
            self._failed("write", exc)
            return
        if self.written is None:
            LOG.info("Speaker off while %s is in front", self.reason)
        self.written, self.leftover = (self.reason, now), False
        self.failing.discard("write")

    def _delete(self):
        try:
            self.path.unlink(missing_ok=True)
        except OSError as exc:
            self._failed("delete", exc)
            return
        if self.written:
            LOG.info("Speaker on again: no video app in front")
        self.written, self.leftover = None, False
        self.failing.discard("delete")

    def _failed(self, operation, exc):
        if operation not in self.failing:
            self.failing.add(operation)
            LOG.warning("Could not %s Couchside's speaker hold: %s", operation, exc.strerror or exc)
