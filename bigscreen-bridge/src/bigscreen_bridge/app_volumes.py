"""Put every application's own playback stream back at 100%.

The TV's loudness is set on the TV or receiver and on the default sink, so each application's
stream (a PulseAudio sink input) belongs at 100%. A lower level can stick: WirePlumber remembers
a program's stream volume, so one turned down while Assist listened can come back turned down
in that program's next stream.

The bridge sets every stream that is not at 100% to 100%:

- once at start (all streams),
- each time Assist goes back to `idle` from any other state (all streams),
- for a stream it sees for the first time (that stream only).

Never while Assist is in any state but `idle`: it is turning other sound down then. What is due
waits until it is idle again; an Assist that is not on the bus counts as idle. Only the volume of
playback streams changes: never their mute, never the default sink, never recording streams.
Between those moments a volume set by hand is left alone.

New streams are noticed from the bridge's own stream listing (`AudioManager`, read every 10 s).
Nothing here raises: without `pactl` it logs once and does nothing; a failing `pactl` is logged
once per run of failures, and a listing that failed is tried again after `RETRY_SECONDS`.
"""

import json
import logging
import shutil
import time

from .adapters import BridgeError
from .runtime_io import run

LOG = logging.getLogger(__name__)
FULL = 65536  # PulseAudio's normal volume: 100%
NAME_LIMIT = 64
RETRY_SECONDS = 30
IDLE = (None, "idle")  # Assist's states in which volumes may change; None: not on the bus


def _level(channel):
    """One channel's raw volume, or None when it cannot be read."""
    if not isinstance(channel, dict):
        return None
    value = channel.get("value")
    if type(value) is int:
        return value
    try:
        return round(float(str(channel["value_percent"]).rstrip("%")) * FULL / 100)
    except (KeyError, ValueError):
        return None


def parse_sink_inputs(rows):
    """`[{"index", "name", "full"}]` from `pactl --format=json list sink-inputs`; unreadable rows skipped."""
    streams = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or type(row.get("index")) is not int:
            continue
        volume = row.get("volume")
        levels = [_level(channel) for channel in volume.values()] if isinstance(volume, dict) else []
        if not levels or None in levels:
            continue
        props = row.get("properties")
        name = props.get("application.name") if isinstance(props, dict) else None
        streams.append(
            {
                "index": row["index"],
                "name": name[:NAME_LIMIT] if isinstance(name, str) and name else "unknown",
                "full": all(level == FULL for level in levels),
            }
        )
    return streams


def _reason(exc):
    return getattr(exc, "strerror", None) or str(exc)


class AppVolumes:
    def __init__(self, enabled=True, runner=run, pactl=None, clock=time.monotonic):
        self.enabled = bool(enabled)
        self.runner = runner
        self.pactl = shutil.which("pactl") if pactl is None else pactl
        self.clock = clock
        self.everything = True  # all streams are due: at start, and after Assist's turn
        self.waiting = set()  # stream indices seen for the first time, still to be checked
        self.seen = None  # stream indices in the last listing; None before the first
        self.retry_at = None  # after a failed listing: not before this (clock)
        self.failing = set()  # "read", "set": logged once per run of failures
        self.missing_logged = False

    async def check(self, assist, streams):
        """One pass with Assist's `state` (None when absent) and the bridge's stream listing.

        Returns the names of the applications whose stream was set to 100%.
        """
        if not self.enabled:
            return []
        indices = {stream["index"] for stream in streams}
        if self.seen is not None:
            self.waiting |= indices - self.seen
        self.seen = indices
        if assist not in IDLE:
            # Assist is turning sound down: leave it, and set everything once it is idle again.
            self.everything, self.waiting = True, set()
            return []
        if not (self.everything or self.waiting) or (
            self.retry_at is not None and self.clock() < self.retry_at
        ):
            return []
        if not self.pactl:
            if not self.missing_logged:
                self.missing_logged = True
                LOG.info("pactl is not installed: application volumes are left as they are")
            self.everything, self.waiting = False, set()
            return []
        try:
            current = parse_sink_inputs(
                json.loads(await self.runner(self.pactl, "--format=json", "list", "sink-inputs"))
            )
        except (BridgeError, OSError, ValueError) as exc:
            self.retry_at = self.clock() + RETRY_SECONDS
            self._failed("read", "Could not read application volumes: %s", exc)
            return []
        self.failing.discard("read")
        self.retry_at = None
        only = None if self.everything else self.waiting
        self.everything, self.waiting = False, set()
        changed, failed = [], False
        for stream in current:
            if stream["full"] or (only is not None and stream["index"] not in only):
                continue
            try:
                await self.runner(self.pactl, "set-sink-input-volume", str(stream["index"]), "100%")
            except (BridgeError, OSError) as exc:
                failed = True
                self._failed("set", "Could not set an application volume: %s", exc)
                continue
            changed.append(stream["name"])
        if not failed:
            self.failing.discard("set")
        if changed:
            LOG.info(
                "Set %d application stream%s to 100%%: %s",
                len(changed),
                "" if len(changed) == 1 else "s",
                ", ".join(sorted(set(changed))),
            )
        return changed

    def _failed(self, operation, message, exc):
        if operation not in self.failing:
            self.failing.add(operation)
            LOG.warning(message, _reason(exc))
