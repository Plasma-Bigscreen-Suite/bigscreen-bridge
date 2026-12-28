"""Serialized explicit playback operations and receipts for bridge-owned pauses.

Media interruptions sit on top of the receipts. An interruption (an overlay, the screensaver,
the assistant, Home Assistant) holds the players that were playing when it began. A hold is
*settled* once the player is paused with the same content, whether the bridge paused it or the
application paused itself (some pause when they lose focus); settling records the ordinary
receipt. Ending an interruption resumes a player only if its receipt is intact, its content is
unchanged, it is still paused and no other interruption holds it. Anything the user does to a
player in between releases it.

Whose pause it was decides, and a doubtful one counts as the viewer's: a film left paused costs one
press, a film that starts by itself is wrong. The callers map their surface only once `begin` has
answered, so an application cannot lose the focus to it before that. A pause that the bridge did not
make is therefore the application's own only if the player was still playing when `begin` was called,
by a reading made since then, and was not seen paused before the answer.

An interruption may also ask for the sound (`release_audio`): a paused player can keep the audio
device to itself (Dolby or DTS passthrough), so the applications that can are told to close it, and
the caller waits until they report that they did. A player that was paused already is only told to
close the device: it gets no hold, so nothing ever starts it.

`resume`, given when an interruption begins or ends, says whether its players may resume. What `end`
says wins; what `begin` said applies to every other ending, such as an owner that crashed. One
interruption that ends with false is enough: its players stay paused for every other one too.
"""

import asyncio
import contextlib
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
RELEASE_DEADLINE = 3.0  # seconds a caller that asks for the sound waits for it, pauses included
RELEASE_POLL = 0.1  # seconds between reads of the applications that still have to close the device
REASON_LIMIT = 128
LIVE_LIMIT = 64  # interruptions at a time, of all owners together
OWNER_LIMITS = {"home_assistant": 16}  # a paired client must not lock the television's components out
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
        # id -> {"owner", "reason", "started", "players": {key: {"identity", "settled"}}, "task",
        #        "resume": None or what `begin` said,
        #        "audio": None or {key: {"app", "identity", "ours"}}, the players asked for the sound
        #        "unread": players held as they were last known, not read since `begin` was called,
        #        "read": whether the first full read is over, "asked": players that took the bridge's
        #        pause without confirming it, "answered": whether the caller has its answer}
        self.interruptions = {}
        self._tasks = set()

    def transition(self, key, previous, current):
        # Signals invalidate ownership even when several transitions occur between polls.
        if key not in self.pending and previous != current:
            self.receipts.pop(key, None)
            if not (previous == "playing" and current == "paused"):
                self.release(key)
                return
            # An application that pauses itself keeps its hold; the next refresh settles it.
            for record in self.interruptions.values():
                if record["answered"]:
                    record["unread"].discard(key)  # it played until now
                elif key in record["players"] and not self._own_pause(record, key):
                    self._not_ours(record, key)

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
        self._settle(players, full)
        self.players = copy.deepcopy(players)
        self.observed = {key: player["state"] for key, player in players.items()}
        return self.players

    def _expire(self):
        now = self.monotonic()
        for interruption_id, record in list(self.interruptions.items()):
            if now - record["started"] > EXPIRY:
                del self.interruptions[interruption_id]  # dropped; nothing is resumed
                if record["resume"] is False:
                    self._leave_paused(record)

    @staticmethod
    def _own_pause(record, key):
        """Whether a pause found now, which the bridge did not see through, may be undone at the end."""
        return key in record["asked"] or (record["answered"] and key not in record["unread"])

    def _not_ours(self, record, key):
        """The viewer paused it, or may have: this interruption does not hold it."""
        record["players"].pop(key, None)
        record["unread"].discard(key)
        # Its audio device is still wanted if it is open.
        if record["audio"] and self._released(key) is not False:
            record["audio"].pop(key, None)

    def _settle(self, players, full):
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
                    self._drop(record, key)
                elif hold["settled"]:
                    continue
                elif player["state"] != "paused":
                    if full:  # else this may be what was known before
                        record["unread"].discard(key)
                elif self._own_pause(record, key):
                    hold["settled"] = True
                    self.receipts[key] = {"identity": hold["identity"]}
                else:
                    self._not_ours(record, key)
            for key, target in (record["audio"] or {}).items():
                player = players.get(key)
                if key not in record["players"] and (
                    not player or self.identity(player) != target["identity"] or player["state"] == "playing"
                ):
                    target["ours"] = False

    def release(self, key):
        """The player was commanded or changed by someone else: no interruption may resume it."""
        for record in self.interruptions.values():
            self._drop(record, key)

    @staticmethod
    def _drop(record, key):
        record["players"].pop(key, None)
        if record["audio"] and key in record["audio"]:
            record["audio"][key]["ours"] = False

    def _leave_paused(self, record):
        """Its paused players stay paused, also for every other interruption that holds them."""
        for key, hold in list(record["players"].items()):
            if hold["settled"]:
                self.receipts.pop(key, None)
                self.release(key)

    def _hold(self, record, players):
        for key, player in players.items():
            # Music Assistant's player is never paused or resumed as part of a group.
            if (
                player.get("role") != "music_assistant"
                and player.get("available")
                and player.get("state") == "playing"
            ):
                record["players"].setdefault(key, {"identity": self.identity(player), "settled": False})

    def _target(self, record, players):
        """The players whose sound is wanted: those held, and those paused with the device open."""
        if record["audio"] is None:
            return
        for key, player in players.items():
            if key in record["players"] or (player["state"] == "paused" and player.get("audio_open")):
                # Over what was known before the read: it may have been paused then and play now.
                record["audio"][key] = {
                    "app": player.get("app"),
                    "identity": self.identity(player),
                    "ours": True,
                }

    async def begin(self, owner, reason, pause=True, deadline=None, resume=None):
        """Start an interruption and return its id within `deadline`, even while the bridge is busy."""
        interruption_id, record = self._start(owner, reason, pause, resume)
        await asyncio.wait({record["task"]}, timeout=deadline or BEGIN_DEADLINE)
        record["answered"] = True
        return interruption_id

    async def begin_release(self, owner, reason, deadline=None, resume=None):
        """Start an interruption that also frees the audio device; answer once it is free.

        The answer comes within `deadline` in any case and says per player whether the device was
        released: true, false (not confirmed in time) or None (the application cannot tell).
        """
        until = asyncio.get_running_loop().time() + (deadline or RELEASE_DEADLINE)
        interruption_id, record = self._start(owner, reason, True, resume, release=True)
        await asyncio.wait({record["task"]}, timeout=until - asyncio.get_running_loop().time())
        await self._closed(record, until)
        record["answered"] = True
        players = [
            {"player": key, "app": target["app"], "released": self._released(key)}
            for key, target in sorted(record["audio"].items())
        ]
        LOG.info(
            "Asked for the sound for %s: %s",
            owner,
            ", ".join(
                f"{row['app'] or 'another player'} "
                + {True: "released it", False: "did not release it", None: "cannot tell"}[row["released"]]
                for row in players
            )
            or "nothing held it",
        )
        return {"interruption_id": interruption_id, "players": players}

    def _released(self, key):
        """Whether the application has let go of the audio device by now; None when it cannot tell."""
        hook = self._hook(key)
        audio_open = reported_audio(hook.state) if hook else None
        if audio_open is None:
            return None
        # One that still plays may open the device at any moment.
        return not audio_open and hook.state.get("media", {}).get("state") != "playing"

    async def _closed(self, record, until):
        """Read the applications until all have closed the device, or `until`.

        Without the locks: a command from the viewer must not wait for this.
        """
        loop = asyncio.get_running_loop()
        while (left := until - loop.time()) > 0:
            waiting = [
                self.hooks()[target["app"]]
                for key, target in record["audio"].items()
                if target["ours"] and self._released(key) is False
            ]
            if not waiting:
                return
            # A slow read is left to finish by itself; cancelling it could lose the app's announcement.
            read = asyncio.gather(*(hook.refresh() for hook in waiting))
            self._tasks.add(read)
            read.add_done_callback(self._finished)
            await asyncio.wait({read}, timeout=left)
            await asyncio.sleep(min(RELEASE_POLL, max(until - loop.time(), 0)))

    def _start(self, owner, reason, pause, resume, release=False):
        if owner not in OWNERS:
            raise BridgeError("invalid_request", "Unknown interruption owner")
        if not isinstance(reason, str) or len(reason) > REASON_LIMIT:
            raise BridgeError("invalid_request", "The reason must be text of at most 128 characters")
        self._expire()
        owned = sum(record["owner"] == owner for record in self.interruptions.values())
        if len(self.interruptions) >= LIVE_LIMIT or owned >= OWNER_LIMITS.get(owner, LIVE_LIMIT):
            raise BridgeError("busy", "Too many interruptions are already running")
        interruption_id = str(uuid.uuid4())
        record = {
            "owner": owner,
            "reason": CONTROL.sub("", reason),
            "started": self.monotonic(),
            "players": {},
            "task": None,
            "resume": resume,
            "audio": {} if release else None,
            "unread": set(),
            "read": False,
            "asked": set(),
            "answered": False,
        }
        # What was playing a moment ago counts, even if the pausing has to wait for a lock, unless
        # it turns out to have been paused since.
        self._hold(record, self.players)
        record["unread"].update(record["players"])
        self._target(record, self.players)
        self.interruptions[interruption_id] = record
        task = asyncio.create_task(self._begin(record, pause))
        record["task"] = task
        # MPRIS players announce their pauses (`transition`); applications with a hook are asked.
        watches = [
            asyncio.create_task(self._watch(record, key, hook))
            for key in record["players"]
            if (hook := self._hook(key))
        ]
        for started in (task, *watches):
            self._tasks.add(started)
            started.add_done_callback(self._finished)
        return interruption_id, record

    async def _watch(self, record, key, hook):
        """Until `begin` has read everything or answered: whether the application still plays.

        Without the locks, which a slow launch may hold for long. A `begin` that need not wait is
        over before the first read.
        """
        while True:
            await asyncio.sleep(RELEASE_POLL)
            if record["read"] or record["answered"] or key not in record["players"]:
                return
            await hook.refresh()
            if record["read"]:
                return  # the bridge may have paused it by now
            state = self._playback(hook)
            if state == "paused":
                if not record["answered"]:
                    self._not_ours(record, key)
                return
            if state is not None:
                record["unread"].discard(key)

    def _hook(self, key):
        return self.hooks().get(key.removeprefix("app:"))

    @staticmethod
    def _playback(hook):
        """What the application last reported; None when it did not answer."""
        state = hook.state
        return state.get("media", {}).get("state") if state and state.get("ready") else None

    def _finished(self, task):
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            LOG.warning("Pausing for an interruption failed: %s", type(task.exception()).__name__)

    async def _begin(self, record, pause):
        async with self.lock, self.bridge.lock:
            try:
                await self.refresh()
            finally:
                record["read"] = True
            self._hold(record, self.players)
            for other in self.interruptions.values():
                for key, hold in other["players"].items():
                    # Paused for another interruption: ending that one must not resume it under this one.
                    if other is not record and hold["settled"] and key in self.receipts:
                        record["players"].setdefault(key, dict(hold))
            self._target(record, self.players)
            if pause:
                # A signal may release a hold while a pause is awaited, so iterate over a copy.
                for key, hold in list(record["players"].items()):
                    player = self.players.get(key)
                    if hold["settled"] or not player or player["state"] != "playing":
                        continue
                    if await self._paused_meanwhile(player):
                        continue  # the last read decides whose pause it was
                    self.pending.add(key)
                    try:
                        release = record["audio"] is not None and self._can_release(player)
                        result = await self._control(player, "pause", release)
                        if result.get("changed") and result.get("completion_confirmed"):
                            hold["settled"] = True
                            self.receipts[key] = {"identity": hold["identity"]}
                    except BridgeError as exc:
                        # One that takes the pause late, or then pauses itself, is still adopted.
                        if exc.code == "state_not_confirmed":
                            record["asked"].add(key)
                    finally:
                        self.pending.discard(key)
            for key in list(record["audio"] or ()):
                # Paused already, by the viewer or for another interruption, but the device is open.
                player = self.players.get(key)
                if (
                    player
                    and player["state"] == "paused"
                    and player.get("audio_open")
                    and self._can_release(player)
                ):
                    with contextlib.suppress(BridgeError):  # then reported as not released
                        await self._control(player, "pause", release=True)
            await self.refresh()

    async def _paused_meanwhile(self, player):
        """Whether an application read as playing is paused by now: other players can take seconds."""
        hook = self._hook(player["id"])
        if hook is None:
            return False  # MPRIS control reads the player itself
        await hook.refresh()
        if self._playback(hook) != "paused":
            return False
        player.update(state="paused", audio_open=reported_audio(hook.state))
        return True

    @staticmethod
    def _can_release(player):
        return player["id"].startswith("app:") and "release_audio" in player.get("capabilities", [])

    async def end(self, interruption_id, resume=None):
        """End an interruption and resume what it paused, if nobody else took it back. Unknown: no-op.

        With `resume` false its players stay paused, also once every other interruption has ended.
        None: what `begin` was told.
        """
        record = self.interruptions.get(interruption_id)
        if record is None:
            return
        await asyncio.wait({record["task"]})
        async with self.lock, self.bridge.lock:
            await self.refresh()
            record = self.interruptions.pop(interruption_id, None)
            if record is None:
                return  # ended meanwhile, or expired
            if resume is None:
                resume = record["resume"]
            if record["audio"] is not None or resume is not None:
                LOG.info(
                    "The interruption of %s ended; its players %s",
                    record["owner"],
                    "stay paused" if resume is False else "may resume",
                )
            if resume is False:
                self._leave_paused(record)
                return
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
                **({} if record["resume"] is None else {"resume": record["resume"]}),
                **(
                    {}
                    if record["audio"] is None
                    else {
                        "release_audio": True,
                        "released": {
                            key: self._released(key)
                            for key, target in sorted(record["audio"].items())
                            if target["ours"]
                        },
                    }
                ),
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

    async def _control(self, player, command, release=False):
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
        changed = player["state"] != desired
        if not changed and not release:
            return {"changed": False, "completion_confirmed": True, "state": desired}
        if command not in player["capabilities"]:
            raise BridgeError("unsupported", "The application does not support this operation")
        await hook.control(str(uuid.uuid4()), command, **({"release_audio": True} if release else {}))
        for _ in range(20):
            await hook.refresh()
            state = hook.state
            if state and state.get("ready") and state.get("media", {}).get("state") == desired:
                return {"changed": changed, "completion_confirmed": True, "state": desired}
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
