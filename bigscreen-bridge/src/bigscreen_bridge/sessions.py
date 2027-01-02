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
make is therefore the application's own only if a reading requested after the answer went out said
that it was still playing; what was read earlier proves nothing, however short ago. A pause that the
bridge made counts as its own only if the reading right before it said playing.

What an application reports may trail what it does (VacuumTube publishes its state once a second). Where
it has an MPRIS player as well, a pause that one announced outweighs the hook's "playing", and a film it
announces as played again is the viewer's. This only ever withdraws a claim to a pause; it supports none.

What an interruption does not hold for these reasons it still takes over from another one that does, so
that nothing plays under it.

An interruption may also ask for the sound (`release_audio`): a paused player can keep the audio
device to itself (Dolby or DTS passthrough), so the applications that can are told to close it, and
the caller waits until they report that they did. A player that was paused already is only told to
close the device: it gets no hold, so nothing ever starts it.

`resume`, given when an interruption begins or ends, says whether its players may resume. What `end`
says wins; what `begin` said applies to every other ending, such as an owner that crashed. One
interruption that ends with false is enough: its players stay paused for every other one too.

A film may have the whole display, outside the desktop (`display.py`). Nothing an interruption is for
could be seen then, so the bridge pauses the film, whether `begin` was told to pause or not, and asks
for the display; the last interruption that ends gives up that claim before it resumes the film. One
that begins with `display` "keep" only pauses the film, whose picture stays.
"""

import asyncio
import contextlib
import copy
import logging
import re
import time
import uuid

from .adapters import VIDEO_APPS, BridgeError
from .display import ExclusiveDisplay
from .hooks import READ_LIMIT, reported_audio

LOG = logging.getLogger(__name__)
OWNERS = ("glance", "ambient", "assist", "cast", "home_assistant")
EXPIRY = 6 * 3600  # seconds after which an interruption is dropped without resuming anything
BEGIN_DEADLINE = 1.0  # seconds `begin` waits for its pauses before it answers anyway
RELEASE_DEADLINE = 3.0  # seconds a caller that asks for the sound waits for it, pauses included
ANSWER_SENT = 0.001  # seconds after which an answer returned to the caller's transport is on its way
TAKES_EFFECT = 2.0  # seconds an application may take to carry out a pause it accepted
RELEASE_POLL = 0.1  # seconds between reads of the applications that still have to close the device
REASON_LIMIT = 128
LIVE_LIMIT = 64  # interruptions at a time, of all owners together
OWNER_LIMITS = {"home_assistant": 16}  # a paired client must not lock the television's components out
# Why a film stays paused, for the journal.
TOLD = "it was paused through the bridge"
UNPROVEN = "it was not seen playing after the answer"
TAKEN_BACK = "it was played, commanded or changed meanwhile"
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class SessionController:
    def __init__(self, bridge, mpris, monotonic=time.monotonic, display=None):
        self.bridge, self.mpris = bridge, mpris
        self.display = display or ExclusiveDisplay()
        self.display_lock = asyncio.Lock()
        self.yielded = None  # {"id", "resume"}: the desktop was asked for, for all interruptions together
        self.monotonic = monotonic
        self.lock = asyncio.Lock()
        self.receipts = {}
        self.observed = {}
        self.pending = set()
        self.players = {}
        # id -> {"owner", "reason", "started", "players": {key: {"identity", "settled"}}, "task",
        #        "resume": None or what `begin` said, "display": whether it needs the desktop,
        #        "audio": None or {key: {"app", "identity", "ours"}}, the players asked for the sound
        #        "answered": None or when the caller had its answer, "played": players that played
        #        after it, "asked": players that took the bridge's pause without confirming it,
        #        "doubt": {key: since when}, players found paused, perhaps by the viewer,
        #        "why": {key: reason} for the players that were held and are not to be resumed}
        self.interruptions = {}
        self._tasks = set()
        self.read_since = None  # when the reading in `players` was requested; None: not all of it was
        self.told = {}  # player -> until when a pause of it is the viewer's, who sent it through the bridge
        self.heard = {}  # MPRIS player -> {state: when it announced it} since the bridge began to pause it

    def transition(self, key, previous, current):
        self._hear(key, previous, current)
        # Signals invalidate ownership even when several transitions occur between polls.
        if key not in self.pending and previous != current:
            self.receipts.pop(key, None)
            if not (previous == "playing" and current == "paused"):
                self.release(key)
                return
            # An application that pauses itself keeps its hold; the next refresh settles it.
            for record in self.interruptions.values():
                if key in record["players"] and not self._own_pause(record, key):
                    self._not_ours(record, key)

    def _hear(self, key, previous, current):
        """Keep what an MPRIS player announced, also for the application whose hook owns the playback."""
        if not key.startswith("mpris:") or previous == current == "playing":
            return  # some repeat it with every change of the title
        now = asyncio.get_running_loop().time()
        if current == "playing":
            self.heard[key] = {"playing": now}
            app = (self.mpris.players.get(key) or {}).get("app")
            if app and "app:" + app in self.receipts and "app:" + app not in self.pending:
                # The viewer plays it. The hook may show that late, or not at all if it is paused again.
                self.receipts.pop("app:" + app)
                self.release("app:" + app)
        elif current == "paused":
            self.heard.setdefault(key, {}).setdefault("paused", now)
        else:
            self.heard.pop(key, None)

    def _companions(self, key):
        """The MPRIS players of an application whose hook owns the playback."""
        return [other for other, player in self.mpris.players.items() if key == f"app:{player.get('app')}"]

    def _shown_paused(self, key):
        """Whether it is paused according to its MPRIS player, whatever its hook still says."""
        return any(self.mpris.players[other]["state"] == "paused" for other in self._companions(key))

    def noticed(self, hook, then=lambda: None):
        """An application announced a change. If the viewer plays a film that is held, it is theirs.

        Read at once and without the locks: by the time they are free it may be paused again.
        """
        key = "app:" + hook.app
        if key in self.receipts and key not in self.pending:
            self._run(self._look(key, hook))
        then()

    async def _look(self, key, hook):
        await hook.refresh()
        if self._playback(hook) == "playing" and key in self.receipts and key not in self.pending:
            self.receipts.pop(key)
            self.release(key)

    async def observe(self, full=True):
        async with self.lock, self.bridge.lock:
            return await self.refresh(full)

    async def refresh(self, full=True):
        since = asyncio.get_running_loop().time() if full else None  # when everything was asked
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
        self.read_since = since
        self._settle(players, since)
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

    def _own_pause(self, record, key):
        """Whether a pause found now, which the bridge did not see through, may be undone at the end."""
        return not self._told(key) and (key in record["asked"] or key in record["played"])

    def _told(self, key):
        return self.told.get(key, 0) > asyncio.get_running_loop().time()

    def _prove(self, record, key, state, since):
        """It played when read, and the reading was requested after the answer."""
        if (
            state in ("playing", "buffering")
            and None not in (since, record["answered"])
            and since >= record["answered"]
            and not self._told(key)
            and not self._shown_paused(key)
        ):
            record["played"].add(key)

    def _not_ours(self, record, key):
        """The viewer paused it, or may have: this interruption has no hold of its own on it."""
        record["why"].setdefault(key, TOLD if self._told(key) else UNPROVEN)
        record["players"].pop(key, None)
        record["doubt"][key] = asyncio.get_running_loop().time()
        # Its audio device is still wanted if it is open.
        if record["audio"] and self._released(key) is not False:
            record["audio"].pop(key, None)

    def _inherit(self, record, keys=None):
        """Take over what others have paused: ending those must not resume it under this one."""
        taken = {}
        for other in self.interruptions.values():
            for key, hold in other["players"].items():
                if (
                    other is not record
                    and hold["settled"]
                    and key in self.receipts
                    and key not in record["players"]
                    and (keys is None or key in keys)
                ):
                    taken[key] = dict(hold)
        record["players"].update(taken)
        return taken

    def _settle(self, players, since):
        """Release holds the user took back; settle those now paused with the same content.

        `since` is when the reading was requested, None if part of it is older.
        """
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
                    self._prove(record, key, player["state"], since)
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
        for record in self.interruptions.values():
            for key, doubted in list(record["doubt"].items()):
                player = players.get(key)
                if not player or (player["state"] != "paused" and since is not None and since >= doubted):
                    del record["doubt"][key]  # taken back
            self._inherit(record, record["doubt"])

    def release(self, key):
        """The player was commanded or changed by someone else: no interruption may resume it."""
        for record in self.interruptions.values():
            self._drop(record, key)

    @staticmethod
    def _drop(record, key):
        if record["players"].pop(key, None):
            record["why"][key] = TAKEN_BACK
        record["doubt"].pop(key, None)
        record["played"].discard(key)
        if record["audio"] and key in record["audio"]:
            record["audio"][key]["ours"] = False

    def _leave_paused(self, record):
        """Its paused players stay paused, also for every other interruption that holds them."""
        for key, hold in list(record["players"].items()):
            if hold["settled"]:
                self.receipts.pop(key, None)
                self.release(key)

    def _hold(self, record, players, since=None):
        for key, player in players.items():
            # Music Assistant's player is never paused or resumed as part of a group.
            if (
                player.get("role") != "music_assistant"
                and player.get("available")
                and player.get("state") == "playing"
            ):
                record["players"].setdefault(key, {"identity": self.identity(player), "settled": False})
                self._prove(record, key, player["state"], since)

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

    async def begin(self, owner, reason, pause=True, deadline=None, resume=None, display=None):
        """Start an interruption and return its id within `deadline`, even while the bridge is busy."""
        interruption_id, record = self._start(owner, reason, pause, resume, display)
        await asyncio.wait({record["task"]}, timeout=deadline or BEGIN_DEADLINE)
        self._run(self._answered(record))
        return interruption_id

    async def begin_release(self, owner, reason, deadline=None, resume=None, display=None):
        """Start an interruption that also frees the audio device; answer once it is free.

        The answer comes within `deadline` in any case and says per player whether the device was
        released: true, false (not confirmed in time) or None (the application cannot tell).
        """
        until = asyncio.get_running_loop().time() + (deadline or RELEASE_DEADLINE)
        interruption_id, record = self._start(owner, reason, True, resume, display, release=True)
        await asyncio.wait({record["task"]}, timeout=until - asyncio.get_running_loop().time())
        await self._closed(record, until)
        self._run(self._answered(record))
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

    async def _answered(self, record):
        """Once the answer is on its way, see which of the players still play.

        Asked after the answer, and in that order also when the bridge hangs in between: a player that
        plays then was not paused by the viewer before. It does not wait for the locks, which a slow
        launch may hold for long, nor for the players that do not answer.
        """
        await asyncio.sleep(ANSWER_SENT)
        record["answered"] = asyncio.get_running_loop().time()
        await asyncio.gather(
            *(self._ask(record, key) for key, hold in list(record["players"].items()) if not hold["settled"])
        )

    async def _ask(self, record, key):
        if hook := self._hook(key):
            await hook.refresh()
            state = self._playback(hook)
        else:
            state = await self.mpris.look(key)
        self._prove(record, key, state, record["answered"])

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
            self._run(read)
            await asyncio.wait({read}, timeout=left)
            await asyncio.sleep(min(RELEASE_POLL, max(until - loop.time(), 0)))

    def _start(self, owner, reason, pause, resume, display, release=False):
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
            "display": display != "keep",
            "audio": {} if release else None,
            "answered": None,
            "played": set(),
            "asked": set(),
            "doubt": {},
            "why": {},
        }
        # What was playing a moment ago counts, even if the pausing has to wait for a lock, unless
        # it turns out to have been paused since.
        self._hold(record, self.players)
        self._inherit(record)  # an `end` may be waiting for the same lock, before this one
        self._target(record, self.players)
        self.interruptions[interruption_id] = record
        record["task"] = self._run(self._clear(record, pause))
        return interruption_id, record

    def _run(self, work):
        """Let `work` go on by itself; a failure is logged."""
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._finished)
        return task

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

    async def _clear(self, record, pause):
        """Pause the players, then have the desktop in front."""
        await self._begin(record, pause)
        if not record["display"]:
            return
        # Without the locks of the players: this takes seconds.
        async with self.display_lock:
            if not self.display.in_use:
                return  # as nearly always, or another interruption has asked already
            earlier = self.yielded
            claim = f"{record['owner']}:{record['reason']}"
            try:
                yield_id, free = await self.display.ask(claim, record["resume"] is not False)
            except BridgeError as exc:
                LOG.warning("The film did not give the display to %s: %s", record["owner"], exc.code)
                return
            self.yielded = {"id": yield_id, "resume": earlier["resume"] if earlier else True}
            if earlier:  # somebody else ended it, or the display did not come back in time
                await self.display.end(earlier["id"], True)
            if not free:
                LOG.warning("The film did not give the display to %s in time", record["owner"])

    async def _unclear(self, resume):
        """An interruption has ended, and may be the last that needed the desktop."""
        if not self.yielded:
            return
        self.yielded["resume"] &= resume is not False
        if not any(record["display"] for record in self.interruptions.values()):
            yielded, self.yielded = self.yielded, None
            # Under one that keeps the display the film stays paused as well.
            await self.display.end(yielded["id"], yielded["resume"] and not self.interruptions)

    async def _begin(self, record, pause):
        async with self.lock, self.bridge.lock:
            await self.refresh()
            self._hold(record, self.players, self.read_since)
            self._inherit(record)
            self._target(record, self.players)
            film = self.display.holder if record["display"] and self.display.in_use else None
            if pause or film:
                # A signal may release a hold while a pause is awaited, so iterate over a copy.
                for key, hold in list(record["players"].items()):
                    player = self.players.get(key)
                    if hold["settled"] or not player or player["state"] != "playing":
                        continue
                    if not pause and player.get("app") != film:
                        continue
                    self.pending.add(key)
                    # The viewer has just paused it, only its state does not show that yet.
                    theirs = (
                        TOLD
                        if self._told(key)
                        else "its MPRIS player said paused"
                        if self._shown_paused(key)
                        else None
                    )
                    for source in (key, *self._companions(key)):
                        self.heard.pop(source, None)
                    try:
                        release = record["audio"] is not None and self._can_release(player)
                        result = await self._control(player, "pause", release)
                        if not result.get("changed"):
                            theirs = theirs or "it was paused already"
                        if reason := theirs or self._not_stopped(player):
                            record["why"][key] = reason
                        elif result.get("completion_confirmed"):
                            hold["settled"] = True
                            self.receipts[key] = {"identity": hold["identity"]}
                    except BridgeError as exc:
                        # One that takes the pause late, or pauses itself after the answer, is still
                        # adopted. After any other error it is unknown whether the pause arrived.
                        if exc.code == "state_not_confirmed":
                            if reason := theirs or self._not_stopped(player):
                                record["why"][key] = reason
                            else:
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
            # One that paused itself for another interruption since the first read.
            taken = self._inherit(record)
            self._target(record, {key: self.players[key] for key in taken})

    def _not_stopped(self, player):
        """Why the pause just sent is not what paused it; None if it played right before, and nobody
        else did."""
        key = player["id"]
        if self._told(key):
            return TOLD
        found = getattr(self._hook(key) or self.mpris, "found", None)
        if found is None:
            return "it was not read before the pause"
        state, asked, sent = found
        for heard in (self.heard.get(source, {}) for source in (key, *self._companions(key))):
            if heard.get("paused", sent) < sent:
                return "its MPRIS player announced a pause before that of the bridge"
            if heard.get("playing", sent) > sent:
                return TAKEN_BACK
        if state == "paused":
            return "it was paused already"
        return None if sent - asked <= READ_LIMIT else "it answered too slowly"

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
            await self._unclear(resume)  # first: a film cannot go on while the desktop is asked for
            if record["audio"] is not None or resume is not None:
                LOG.info(
                    "The interruption of %s ended; its players %s",
                    record["owner"],
                    "stay paused" if resume is False else "may resume",
                )
            if resume is False:
                self._leave_paused(record)
                return
            for key, reason in record["why"].items():
                player = self.players.get(key)
                if key not in record["players"] and player and player["state"] == "paused":
                    app = player.get("app") or "another player"
                    LOG.info("%s stays paused after %s: %s", app, record["owner"], reason)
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
                **({} if record["display"] else {"display": "keep"}),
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
        for key in self._of(app):
            self.receipts.pop(key, None)
            self.release(key)

    def _of(self, app):
        return {"app:" + app} | {key for key, player in self.players.items() if player.get("app") == app}

    @contextlib.contextmanager
    def commanded(self, app, command):
        """Around an explicit command for `app`, from its arrival on: no interruption may undo it.

        It may wait for a launch, and one that begins, or pauses the player, meanwhile must not take it.
        `invalidate_app` comes first, also for a command that is then refused.
        """
        if command == "play":
            for key in self._of(app):
                self.told.pop(key, None)
        with self._telling(self._of(app) if command == "pause" else ()):
            try:
                yield
            finally:
                self.invalidate_app(app)

    @contextlib.contextmanager
    def _telling(self, keys):
        """The viewer pauses these: until that is done, and has taken effect, a pause is theirs."""
        self.told.update(dict.fromkeys(keys, float("inf")))
        try:
            yield
        finally:
            for key in keys:
                self.told[key] = asyncio.get_running_loop().time() + TAKES_EFFECT
                hook = self._hook(key)
                player = self.mpris.players.get(key, {})
                if (self._playback(hook) if hook else player.get("state")) == "paused":
                    del self.told[key]  # it took effect; what comes now is news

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
        found = getattr(hook, "found", None)  # what it read right before it sent the command
        changed = changed if found is None else found[0] != desired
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
        paused = set()
        if command.startswith("pause"):
            # Theirs from now on, also those an interruption pauses before the locks are free.
            paused = self._scope(command)
        with self._telling(paused):
            for key in paused:
                self.release(key)
            try:
                return await self._execute(command, paused)
            finally:
                for key in paused:
                    self.release(key)

    def _scope(self, command):
        """The players a global pause is about, whatever their state."""
        active = self.bridge.snapshot().get("active_app")
        return {
            key
            for key, player in self.players.items()
            if command == "pause_all" or (active and player.get("app") == active)
        }

    async def _execute(self, command, paused):
        async with self.lock, self.bridge.lock:
            await self.refresh()
            if command.startswith("pause"):
                # Also one that a launch has started since, and that an interruption may have paused already.
                started = self._scope(command) - paused
                self.told.update(dict.fromkeys(started, float("inf")))
                for key in started:
                    self.release(key)
                paused |= started  # for the caller, which ends this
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
                if operation == "play":
                    self.told.pop(key, None)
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
