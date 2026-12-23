"""Serialized explicit playback operations and receipts for bridge-owned pauses.

Media interruptions sit on top of the receipts. An interruption (an overlay, the screensaver,
the assistant, Home Assistant) holds the players that were playing when it began. A hold is
*settled* once the player is paused with the same content, whether the bridge paused it or the
application paused itself (some pause when they lose focus); settling records the ordinary
receipt. Ending an interruption resumes a player only if its receipt is intact, its content is
unchanged, it is still paused and no other interruption holds it. Anything the user does to a
player in between releases it.
"""

import asyncio
import copy
import logging
import re
import time
import uuid

from .adapters import VIDEO_APPS, BridgeError
from .hooks import reported_audio

LOG = logging.getLogger(__name__)
OWNERS = ("glance", "ambient", "assist", "cast", "home_assistant")
EXPIRY = 6 * 3600  # seconds after which an interruption is dropped without resuming anything
BEGIN_DEADLINE = 1.0  # seconds `begin` waits for its pauses before it answers anyway
REASON_LIMIT = 128
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class SessionController:
    def __init__(self, bridge, mpris, monotonic=time.monotonic):
        self.bridge, self.mpris = bridge, mpris
        self.monotonic = monotonic
        self.lock = asyncio.Lock()
        self.receipts = {}
        self.observed = {}
        self.pending = set()
        self.players = {}
        # id -> {"owner", "reason", "started", "players": {key: {"identity", "settled"}}, "task"}
        self.interruptions = {}
        self._tasks = set()

    def transition(self, key, previous, current):
        # Signals invalidate ownership even when several transitions occur between polls.
        if key not in self.pending and previous != current:
            self.receipts.pop(key, None)
            # An application that pauses itself keeps its hold; the next refresh settles it.
            if not (previous == "playing" and current == "paused"):
                self.release(key)

    async def observe(self, full=True):
        async with self.lock, self.bridge.lock:
            return await self.refresh(full)

    async def refresh(self, full=True):
        # Sources that announce their own changes are re-read only when they said so.
        jobs = [hook.refresh() for hook in self.hooks().values() if full or getattr(hook, "stale", True)]
        if full or getattr(self.mpris, "dirty", True):
            jobs.append(self.mpris.refresh())
        await asyncio.gather(*jobs)
        players = {}
        native = set()
        for app, hook in self.hooks().items():
            state = hook.state
            if not state or not state.get("ready"):
                continue
            native.add(app)
            media = state.get("media", {})
            players["app:" + app] = {
                "id": "app:" + app,
                "app": app,
                "state": media.get("state", "unknown"),
                "media": media,
                "capabilities": state.get("capabilities", []),
                "audio_open": reported_audio(state),
                "available": True,
                "role": "video",
            }
        for key, player in self.mpris.players.items():
            # A native hook owns playback for its application; never also send MPRIS commands.
            if player.get("app") not in native:
                players[key] = player
        for key, receipt in list(self.receipts.items()):
            player = players.get(key)
            if (
                not player
                or not player.get("available")
                or player["state"] != "paused"
                or self.identity(player) != receipt["identity"]
            ):
                self.receipts.pop(key, None)
        self._settle(players)
        self.players = copy.deepcopy(players)
        self.observed = {key: player["state"] for key, player in players.items()}
        return self.players

    def _expire(self):
        now = self.monotonic()
        for interruption_id, record in list(self.interruptions.items()):
            if now - record["started"] > EXPIRY:
                del self.interruptions[interruption_id]  # dropped; nothing is resumed

    def _settle(self, players):
        """Release holds the user took back; settle those now paused with the same content."""
        self._expire()
        for record in self.interruptions.values():
            for key, hold in list(record["players"].items()):
                player = players.get(key)
                if (
                    not player
                    or not player.get("available")
                    or self.identity(player) != hold["identity"]
                    or (hold["settled"] and key not in self.receipts)
                ):
                    del record["players"][key]
                elif not hold["settled"] and player["state"] == "paused":
                    hold["settled"] = True
                    self.receipts[key] = {"identity": hold["identity"]}

    def release(self, key):
        """The player was commanded or changed by someone else: no interruption may resume it."""
        for record in self.interruptions.values():
            record["players"].pop(key, None)

    def _hold(self, record, players):
        for key, player in players.items():
            # Music Assistant's player is never paused or resumed as part of a group.
            if (
                player.get("role") != "music_assistant"
                and player.get("available")
                and player.get("state") == "playing"
            ):
                record["players"].setdefault(key, {"identity": self.identity(player), "settled": False})

    async def begin(self, owner, reason, pause=True, deadline=None):
        """Start an interruption and return its id within `deadline`, even while the bridge is busy."""
        if owner not in OWNERS:
            raise BridgeError("invalid_request", "Unknown interruption owner")
        if not isinstance(reason, str) or len(reason) > REASON_LIMIT:
            raise BridgeError("invalid_request", "The reason must be text of at most 128 characters")
        interruption_id = str(uuid.uuid4())
        record = {
            "owner": owner,
            "reason": CONTROL.sub("", reason),
            "started": self.monotonic(),
            "players": {},
            "task": None,
        }
        # What was playing a moment ago counts, even if the pausing has to wait for a lock.
        self._hold(record, self.players)
        self.interruptions[interruption_id] = record
        task = asyncio.create_task(self._begin(record, pause))
        record["task"] = task
        self._tasks.add(task)
        task.add_done_callback(self._finished)
        await asyncio.wait({task}, timeout=deadline or BEGIN_DEADLINE)
        return interruption_id

    def _finished(self, task):
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            LOG.warning("Pausing for an interruption failed: %s", type(task.exception()).__name__)

    async def _begin(self, record, pause):
        async with self.lock, self.bridge.lock:
            await self.refresh()
            self._hold(record, self.players)
            for other in self.interruptions.values():
                for key, hold in other["players"].items():
                    # Paused for another interruption: ending that one must not resume it under this one.
                    if other is not record and hold["settled"] and key in self.receipts:
                        record["players"].setdefault(key, dict(hold))
            if pause:
                # A signal may release a hold while a pause is awaited, so iterate over a copy.
                for key, hold in list(record["players"].items()):
                    player = self.players.get(key)
                    if hold["settled"] or not player or player["state"] != "playing":
                        continue
                    self.pending.add(key)
                    try:
                        result = await self._control(player, "pause")
                        if result.get("changed") and result.get("completion_confirmed"):
                            hold["settled"] = True
                            self.receipts[key] = {"identity": hold["identity"]}
                    except BridgeError:
                        pass  # an application that then pauses itself is still adopted
                    finally:
                        self.pending.discard(key)
            await self.refresh()

    async def end(self, interruption_id):
        """End an interruption and resume what it paused, if nobody else took it back. Unknown: no-op."""
        record = self.interruptions.get(interruption_id)
        if record is None:
            return
        await asyncio.wait({record["task"]})
        async with self.lock, self.bridge.lock:
            await self.refresh()
            record = self.interruptions.pop(interruption_id, None)
            if record is None:
                return  # ended meanwhile, or expired
            for key, hold in record["players"].items():
                player = self.players.get(key)
                receipt = self.receipts.get(key)
                if (
                    not hold["settled"]
                    or not receipt
                    or receipt["identity"] != hold["identity"]
                    or not player
                    or player["state"] != "paused"
                    or any(key in other["players"] for other in self.interruptions.values())
                ):
                    continue
                self.pending.add(key)
                try:
                    await self._control(player, "play")
                except BridgeError:
                    pass
                finally:
                    self.pending.discard(key)
                    self.receipts.pop(key, None)
            await self.refresh()

    async def end_owner(self, owner):
        """The owner left the bus: end its interruptions as if it had called `End`."""
        for interruption_id in [i for i, r in self.interruptions.items() if r["owner"] == owner]:
            await self.end(interruption_id)

    def listing(self):
        self._expire()
        return [
            {
                "id": interruption_id,
                "owner": record["owner"],
                "reason": record["reason"],
                "players": sorted(record["players"]),
            }
            for interruption_id, record in self.interruptions.items()
        ]

    def hooks(self):
        return {app: hook for app in VIDEO_APPS if (hook := getattr(self.bridge, app, None)) is not None}

    @staticmethod
    def identity(player):
        media = player.get("media", {})
        return tuple(media.get(key) for key in ("content_id", "video_id", "channel_id", "title"))

    def invalidate_app(self, app):
        for key, player in self.players.items():
            if player.get("app") == app:
                self.receipts.pop(key, None)
                self.release(key)

    async def _control(self, player, command):
        if player.get("role") == "music_assistant":
            raise BridgeError(
                "music_assistant_required",
                "Associate the local Music Assistant entity before controlling music",
            )
        key = player["id"]
        if key.startswith("mpris:"):
            return await self.mpris.control(key, command)
        hook = self.hooks()[player["app"]]
        desired = {"pause": "paused", "play": "playing", "stop": "idle"}[command]
        if player["state"] == desired:
            return {"changed": False, "completion_confirmed": True, "state": desired}
        if command not in player["capabilities"]:
            raise BridgeError("unsupported", "The application does not support this operation")
        await hook.control(str(uuid.uuid4()), command)
        for _ in range(20):
            await hook.refresh()
            state = hook.state
            if state and state.get("ready") and state.get("media", {}).get("state") == desired:
                return {"changed": True, "completion_confirmed": True, "state": desired}
            await asyncio.sleep(0.1)
        raise BridgeError("state_not_confirmed", "The application did not confirm playback state")

    async def execute(self, command):
        if command not in (
            "pause_active",
            "pause_all",
            "resume_active",
            "resume_previously_paused",
            "stop_active",
            "stop_all",
        ):
            raise BridgeError("unsupported", "Unsupported global playback command")
        async with self.lock, self.bridge.lock:
            await self.refresh()
            operation = "play" if command.startswith("resume") else command.split("_")[0]
            active = self.bridge.snapshot().get("active_app")
            targets = list(self.players.values())
            if command.endswith("_active"):
                targets = [player for player in targets if player.get("app") == active] if active else []
            if command == "resume_previously_paused":
                targets = [player for player in targets if player["id"] in self.receipts]
            else:
                wanted = (
                    ("playing", "paused")
                    if operation == "stop"
                    else ("paused",)
                    if operation == "play"
                    else ("playing",)
                )
                targets = [player for player in targets if player["state"] in wanted]
            results = []
            for player in targets:
                key = player["id"]
                self.release(key)
                self.pending.add(key)
                try:
                    result = await self._control(player, operation)
                    if operation == "pause" and result.get("changed") and result.get("completion_confirmed"):
                        self.receipts[key] = {"identity": self.identity(player)}
                    elif operation != "pause":
                        self.receipts.pop(key, None)
                    results.append({"player": key, "ok": True, **result})
                except BridgeError as exc:
                    self.receipts.pop(key, None)
                    results.append(
                        {"player": key, "ok": False, "error": {"code": exc.code, "message": str(exc)}}
                    )
                finally:
                    self.pending.discard(key)
            await self.refresh()
            complete = not self.mpris.overflow and all(
                row["ok"] and row.get("completion_confirmed") for row in results
            )
            return {
                "command": command,
                "status": "completed" if complete else "failed",
                "completion_confirmed": complete,
                "players": results,
                "paused_by_bridge": list(self.receipts),
                "inventory_complete": not self.mpris.overflow,
            }
