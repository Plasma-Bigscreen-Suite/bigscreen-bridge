"""Authenticated local bridge for KDE app lifecycle and verified media controls."""

import argparse
import asyncio
import contextlib
import copy
import functools
import getpass
import hmac
import json
import logging
import signal
import socket
import sys
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from aiohttp import web
from dbus_fast import BusType
from dbus_fast.aio import MessageBus

from .adapters import APPS, BridgeError
from .app_volumes import AppVolumes
from .audio import AudioManager
from .autopause import MusicAutoPause
from .component_commands import COMMANDS as COMPONENT_COMMANDS
from .component_commands import validate as validate_component
from .component_commands import validate_request
from .components import FEATURES, Components
from .config import load_config
from .couchside import KINDS, CouchsideHook, validate_content
from .deep_links import parse_uri
from .diagnostics import Recorder, close_reason
from .discovery import advertise
from .display import ExclusiveDisplay
from .events import derive
from .flimmer import FlimmerHook, validate_channel
from .hooks import reported_audio, validate_page
from .kwin import KWin
from .lights import COMMANDS as LIGHT_COMMANDS
from .lights import Lights
from .local import (
    CONTROL_COMMANDS,
    REQUEST_LIMIT,
    ControlInterface,
    InterruptionsInterface,
    RequestsInterface,
    check_option,
    envelope,
    refusal,
)
from .mpris import MprisRegistry
from .mqtt import MqttLink
from .mqtt import settings as mqtt_settings
from .now_playing import choose as choose_now_playing
from .pairing import Pairing
from .power import PowerManager
from .sendspin import SendspinMonitor
from .sessions import SessionController
from .speaker_hold import SpeakerHold
from .status import PATH as STATUS_PATH
from .status import PairingInterface, StatusInterface, StatusSignal
from .stremio import StremioHook, validate_seek
from .stremio import validate_content as validate_stremio
from .tls import identity as tls_identity
from .tls import tls_port
from .update import is_playing
from .update_control import COMMANDS as UPDATE_COMMANDS
from .update_control import Updates
from .update_control import cli as update_cli
from .vacuumtube import VacuumTubeHook, validate_volume
from .vacuumtube import validate_content as validate_youtube

LOG = logging.getLogger(__name__)


async def process(*argv):
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 15)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise
    if proc.returncode:
        raise BridgeError("launch_failed", "Application command failed")
    return out.decode().strip()


async def launch_app(*argv):
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
    )
    if await proc.wait():
        raise BridgeError("launch_failed", "Application exited unsuccessfully")


FAST_POLL = 2  # seconds between checks of hooks that cannot announce changes
SLOW_POLL = 10  # seconds between full refreshes, including system state
LIGHTS_POLL = 5  # seconds between reads of LedFx and HyperHDR
LIGHT_ARGUMENTS = {
    "ledfx_pause": {"paused"},
    "ledfx_scene": {"scene", "active"},
    "ledfx_light": {"virtual", "on", "effect", "brightness", "color"},
    "hyperhdr_light": {"instance", "on", "effect", "brightness", "color"},
}
PLAYER_COMMANDS = ("play", "pause", "stop", "seek", "volume_set", "volume_mute")


def _open_couchside(request):
    return validate_content(request.get("content_type"), request.get("content_id"))


def _open_stremio(request):
    resume = request.get("resume", False)
    return (*validate_stremio(request.get("content_type"), request.get("content_id"), resume), resume)


def _open_flimmer(request):
    if request.get("content_type") != "channel":
        raise BridgeError("unsupported", "Flimmer supports channel IDs without resume")
    return (validate_channel(request.get("content_id")),)


def _open_youtube(request):
    return validate_youtube(request.get("content_type"), request.get("content_id"))


def _steady(media):
    """Media without the fields that advance on their own while nothing actually changed."""
    media = dict(media)
    stamp, position = media.pop("updated_at", None), media.get("position")
    if media.get("state") == "playing" and isinstance(position, (int, float)):
        try:
            started = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() - position
            media["position"] = round(started / 3)  # the implied start; moves only on seek or stall
        except (AttributeError, ValueError, OverflowError):
            del media["position"]  # no anchor to compare against
    return media


def significant(snapshot):
    """A snapshot reduced to what clients must be told about; they interpolate position."""
    snapshot = copy.deepcopy(snapshot)
    for entry in snapshot.get("apps", []) + snapshot.get("sessions", []):
        if isinstance(entry.get("media"), dict):
            entry["media"] = _steady(entry["media"])
    if isinstance(snapshot.get("now_playing"), dict):
        snapshot["now_playing"] = _steady(snapshot["now_playing"])
    player = (snapshot.get("sendspin") or {}).get("player")
    if isinstance(player, dict) and isinstance(player.get("media"), dict):
        player["media"] = _steady(player["media"])
    return snapshot


@dataclass(frozen=True)
class Adapter:
    """What the bridge needs to know about one application hook; the rest is shared."""

    app: str
    prefix: str  # Home Assistant media content type prefix
    kinds: tuple  # content types assumed until the app reports its own
    parse_open: callable  # validated request -> arguments for `deliver`
    deliver: str = "open"  # hook coroutine that performs the navigation
    commands: tuple = ()  # player commands the app may negotiate
    abilities: tuple = ("release_audio",)  # what else it may negotiate; not player commands
    resume: bool = False
    owner: str | None = None  # an external playback owner; never add transport controls

    def content_types(self, hook):
        return (
            [self.prefix + kind for kind in getattr(hook, "content_types", self.kinds)]
            if hook.enabled
            else []
        )


ADAPTERS = {
    adapter.app: adapter
    for adapter in (
        Adapter(
            "couchside", "couchside_", KINDS, _open_couchside, deliver="navigate", owner="music_assistant"
        ),
        Adapter(
            "stremio", "stremio_", (), _open_stremio, commands=("play", "pause", "stop", "seek"), resume=True
        ),
        Adapter("flimmer", "flimmer_", ("channel",), _open_flimmer, commands=("play", "pause", "stop")),
        Adapter(
            "vacuumtube",
            "youtube_",
            (),
            _open_youtube,
            commands=PLAYER_COMMANDS,
            abilities=("release_audio", "search_results"),
        ),
    )
}


class Bridge:
    def __init__(self, config, wm, launcher=launch_app, diagnostics=None, pairing=None):
        self.config = config
        self.pairing = pairing
        self.wm = wm
        self.launcher = launcher
        self.diagnostics = diagnostics or Recorder()
        self.diagnostics.protect(config.get("token"))
        self.installed = set()
        self.clients = set()
        self.client_auth = {}  # client -> handshake credential, checked again before every frame
        self.close_reasons = {}  # client -> why the bridge itself dropped it
        self.publishers = []  # extra transports told about every state change
        self.announced = []  # the interruptions as clients were last told
        self.lock = asyncio.Lock()
        self.launch_tasks = {}
        self.couchside = None
        self.stremio = None
        self.flimmer = None
        self.vacuumtube = None
        self.power = None
        self.display = ExclusiveDisplay()  # a player with the whole display; the real one is set by serve()
        self.audio = None
        self.lights = None
        self.sessions = None
        self.sendspin = None
        self.auto_pause = None
        self.speaker_hold = None  # Couchside's speaker held off for video (SpeakerHold); set by serve()
        self.app_volumes = None  # application streams back at 100% (AppVolumes); set by serve()
        self.components = None  # Glance, Ambient and Assist; set by serve()
        self.updates = None  # manual updates (update_control.Updates); set by serve()
        self.local_cache = OrderedDict()  # request ids of org.bigscreen.Bridge.Control
        self.background = set()
        self.tls = None  # {"port", "fingerprint"} while the TLS listener is up; set by serve()

    def hook(self, app_id, enabled=True):
        hook = getattr(self, app_id, None) if app_id in ADAPTERS else None
        return hook if hook and (hook.enabled or not enabled) else None

    def _describe(self, app, adapter, hook):
        """Add what an application hook reports to its snapshot entry."""
        state = hook.state or {}
        app["content_types"] = adapter.content_types(hook)
        app["browse"] = bool(hook.enabled and getattr(hook, "browsable", False))
        if adapter.owner:
            app["playback_owner"] = adapter.owner
            if state:
                app["ma_player_id"] = state.get("ma_player_id")
                app["view"] = state.get("view")
            return
        app["hook_installed"] = hook.enabled
        app["control_available"] = bool(state.get("ready"))
        if not app["control_available"]:
            return
        media = state["media"]
        app["media"] = media
        app["audio_open"] = reported_audio(state)
        app["state"] = media.get("state", "idle")
        if "view" in state:
            app["view"] = state["view"]
        negotiated = state.get("capabilities", [])
        # Volume belongs to the app; transport only exists while something is loaded.
        loaded = app["state"] in ("playing", "paused", "buffering")
        app["capabilities"] += [
            c
            for c in adapter.commands
            if c in negotiated
            and (loaded or c.startswith("volume_"))
            and (c != "seek" or media.get("duration", 0) > 0)
        ]
        # `release_audio`: the bridge can have the app close the audio device.
        # `search_results`: a search with results is on screen, for the command of that name.
        app["capabilities"] += [c for c in adapter.abilities if c in negotiated]

    def active_app(self):
        """The snapshot's `active_app`: the app whose window is active, or the one under Glance.

        While a film has the whole display it is the film's, whatever window the desktop has active.
        """
        if self.display.in_use and any(app.id == self.display.holder for app in APPS):
            return self.display.holder
        active = next(
            (app.id for app in APPS for w in self.wm.windows if w.get("active") and app.matches(w)), None
        )
        return self._held_focus() if active is None else active

    def snapshot(self):
        active = self.active_app()
        snapshot = {
            "type": "state",
            "protocol": 1,
            "device_id": self.config["device_id"],
            "name": self.config.get("name", socket.gethostname()),
            "active_app": active,
            "available": self.wm.ready.is_set(),
            "apps": [
                {
                    "id": a.id,
                    "name": a.name,
                    "installed": a.flatpak in self.installed,
                    "running": any(a.matches(w) for w in self.wm.windows),
                    "capabilities": ["focus"] if a.flatpak in self.installed else [],
                    "state": "idle" if any(a.matches(w) for w in self.wm.windows) else "off",
                }
                for a in APPS
            ],
        }
        for app in snapshot["apps"]:
            hook = self.hook(app["id"], enabled=False)
            if hook:
                self._describe(app, ADAPTERS[app["id"]], hook)
        if self.power:
            # At once: the screen may have been switched off when the film took the display.
            taken = {"display": self.power.taken()} if self.display.in_use else {}
            snapshot["power"] = {**self.power.state, **taken}
        if self.audio:
            snapshot["audio"] = self.audio.state
        if self.lights and self.lights.state:
            snapshot["lights"] = self.lights.state
        if self.sessions:
            interruptions = self.sessions.listing()  # first: it drops those that have expired
            snapshot["sessions"] = list(self.sessions.players.values())
            snapshot["paused_by_bridge"] = list(self.sessions.receipts)
            snapshot["interruptions"] = interruptions
        if self.sendspin and (self.sendspin.state.get("available") or self._couchside_installed()):
            streams = (self.audio.state.get("streams") if self.audio else None) or []
            ours = [row for row in streams if row.get("role") == "sendspin"]
            snapshot["sendspin"] = {
                **self.sendspin.state,
                "player": self.sendspin_player(),
                "stream_active": any(row.get("stream_active") for row in ours) if self.audio else None,
                "auto_pause": self.auto_pause.enabled if self.auto_pause else None,
            }
        if self.speaker_hold:
            snapshot["speaker_hold"] = self.speaker_hold.state()
        if self.components is not None:
            snapshot["components"] = self.components.snapshot()
            snapshot["features"] = list(FEATURES)
        snapshot["now_playing"] = choose_now_playing(snapshot)
        if self.updates is not None:
            snapshot["update"] = self.updates.state()
        if self.tls:
            snapshot["tls"] = dict(self.tls)
        return copy.deepcopy(snapshot)

    def _held_focus(self):
        """The application under a Glance surface that holds the keyboard, if any.

        KWin reports only normal windows, so an interactive or fullscreen overlay leaves no window
        active. The application underneath is still the one being watched.
        """
        if (
            self.components is None
            or self.components.state("glance") not in ("interactive", "fullscreen")
            or any(w.get("active") for w in self.wm.windows)
        ):
            return None
        last = getattr(self.wm, "last_active", None)
        window = next((w for w in self.wm.windows if w.get("id") == last), None)
        return next((app.id for app in APPS if window and app.matches(window)), None)

    async def window_changed(self):
        """KWin reported its windows. With none active, Glance may have just taken the keyboard."""
        if not any(w.get("active") for w in self.wm.windows) and self.owned("glance"):
            await self.components.hooks["glance"].refresh()
        await self.notify()

    def _couchside_installed(self):
        return any(app.id == "couchside" and app.flatpak in self.installed for app in APPS)

    async def check_auto_pause(self):
        """Pause Sendspin when another player has just started; True when it tried."""
        if not self.auto_pause or not self.sessions:
            return False
        player = self.sendspin_player()
        app = self.auto_pause.due(self.snapshot(), player and player["state"])
        if not app:
            return False
        try:
            await self.pause_music()
        except BridgeError as exc:
            self.auto_pause.record(app, exc)
        else:
            self.auto_pause.record(app)
        self.diagnostics.changed()
        return True

    async def pause_music(self):
        """Pause Sendspin through MPRIS: Music Assistant pauses the group and still owns playback."""
        key = next(k for k, p in self.sessions.players.items() if p.get("role") == "music_assistant")
        async with self.sessions.lock:
            await self.sessions.mpris.pause_music(key)

    async def check_speaker_hold(self):
        """Hold the speaker off while a video app is in front; True when anything changed.

        Music playing when the hold is first placed is paused first (and never resumed); a pause
        that fails is logged and the hold is placed anyway.
        """
        if not self.speaker_hold:
            return False
        active, paused = self.active_app(), False
        player = self.sendspin_player()
        if self.speaker_hold.placing(active) and player and player["state"] == "playing":
            try:
                await self.pause_music()
            except Exception as exc:  # best effort: the hold matters more than the pause
                LOG.warning(
                    "Could not pause the music for %s: %s", active, getattr(exc, "code", type(exc).__name__)
                )
            else:
                paused = True
                LOG.info("Paused Sendspin because %s came to the front", active)
        return self.speaker_hold.update(active) or paused

    async def check_app_volumes(self):
        """Put application streams back at 100% when due; the names of those it changed."""
        if not self.app_volumes:
            return []
        assist = self.components.state("assist") if self.components is not None else None
        streams = (self.audio.state.get("streams") if self.audio else None) or []
        return await self.app_volumes.check(assist, streams)

    def sendspin_player(self):
        """Sendspin's MPRIS player (state and music metadata), or None while it has none."""
        players = self.sessions.players.values() if self.sessions else ()
        player = next((p for p in players if p.get("role") == "music_assistant"), None)
        return {"state": player.get("state"), "media": player.get("media", {})} if player else None

    def status(self):
        """The token-free local read: what clients are sent, plus the bridge's own diagnostics."""
        return {
            "snapshot": self.snapshot(),
            "diagnostics": self.diagnostics.to_dict(self),
            "pairing": self.pairing.public() if self.pairing else None,
        }

    def authorized(self, header):
        expected = "Bearer " + self.config["token"]
        if hmac.compare_digest(header.encode(), expected.encode()):
            return True
        return bool(self.pairing and header.startswith("Bearer ") and self.pairing.accepts(header[7:]))

    async def notify(self):
        self.diagnostics.changed()
        self.announced = self.sessions.listing() if self.sessions else []
        if self.clients:
            await asyncio.gather(*(self.send(c, self.snapshot()) for c in list(self.clients)))
        for publish in list(self.publishers):
            try:
                await publish()
            except Exception as exc:  # a secondary transport must not block WebSocket clients
                LOG.warning("State publisher failed: %s", type(exc).__name__)
        if self.components is not None:
            # After the state frame, so an automation started by an event reads fresh state.
            previous, current = self.components.take_changes()
            for event, data in derive(previous, current):
                frame = {"type": "event", "event": event, "at": round(time.time(), 3), "data": data}
                await self.broadcast(frame)

    async def broadcast(self, frame):
        """Send `frame` to every client; whether it went out to at least one."""
        return any(await asyncio.gather(*(self.send(client, frame) for client in list(self.clients))))

    def later(self, coroutine):
        """Run `coroutine` without waiting for it; a failure is logged by class name only."""
        task = asyncio.create_task(coroutine)
        self.background.add(task)
        task.add_done_callback(self._background_done)

    def _background_done(self, task):
        self.background.discard(task)
        if not task.cancelled() and task.exception() is not None:
            LOG.warning("Background update failed: %s", type(task.exception()).__name__)

    def owned(self, name):
        """Whether component `name` is on the session bus."""
        return self.components is not None and self.components.hooks[name].owner is not None

    async def interruption_begin(
        self, owner, reason, pause=True, release_audio=False, resume=None, display=None
    ):
        """`{"interruption_id"}`; with `release_audio` also `players`, once the sound is free.

        `resume` applies whenever the interruption ends without its own `resume`. `display` "keep": a
        film with the whole display keeps it, paused.
        """
        if not self.sessions:
            raise BridgeError("unsupported", "Media sessions are unavailable")
        if release_audio:
            result = await self.sessions.begin_release(owner, reason, resume=resume, display=display)
        else:
            begun = await self.sessions.begin(owner, reason, pause, resume=resume, display=display)
            result = {"interruption_id": begun}
        # The reply must not wait for clients.
        self.later(self._notify_begun(self.sessions.interruptions.get(result["interruption_id"])))
        return result

    async def _notify_begun(self, record):
        """Clients hear about the pauses once they are done, and before that if they take long."""
        if record and not record["task"].done():
            await self.notify()
            await asyncio.wait({record["task"]})
        await self.notify()

    async def interruption_end(self, interruption_id, resume=None):
        if not self.sessions:
            raise BridgeError("unsupported", "Media sessions are unavailable")
        await self.sessions.end(interruption_id, resume)
        await self.notify()

    def owner_lost(self, name):
        """A component left the bus: end its interruptions so it never leaves the TV paused."""
        if self.sessions:
            self.later(self.interruption_end_owner(name))

    async def interruption_end_owner(self, name):
        await self.sessions.end_owner(name)
        await self.notify()

    async def local(self, payload):
        """`org.bigscreen.Bridge.Control.Execute`: the allow-listed commands, in the section 1 envelope."""
        if len(payload.encode()) > REQUEST_LIMIT:
            return json.dumps(refusal("invalid_request", "The request is larger than 16 KiB"))
        response = await self.handle(payload, self.local_cache, transport="local", allowed=CONTROL_COMMANDS)
        return json.dumps(envelope(response))

    async def glance_request(self, payload):
        """`org.bigscreen.Bridge.Requests.Glance`: pass a camera request or a selection on."""
        request_id = ""
        try:
            if len(payload.encode()) > REQUEST_LIMIT:
                raise BridgeError("invalid_request", "The request is larger than 16 KiB")
            try:
                data = json.loads(payload)
            except (ValueError, RecursionError) as exc:  # not only JSONDecodeError: see `handle`
                raise BridgeError("invalid_request", "Expected a JSON object") from exc
            given = data.get("request_id") if isinstance(data, dict) else None
            if isinstance(given, str) and 1 <= len(given) <= 128:
                request_id = given
            if not self.owned("glance") or self.components.hooks["glance"].state is None:
                raise BridgeError("unsupported", "Glance is not running")
            data = validate_request(data, self.components.hooks["glance"].state)
            # Which client is Home Assistant is not known: none of them says so.
            if not await self.broadcast(
                {"type": "event", "event": "glance_request", "at": round(time.time(), 3), "data": data}
            ):
                raise BridgeError("unavailable", "No client is connected")
        except BridgeError as exc:
            return json.dumps(refusal(exc.code, str(exc), request_id))
        return json.dumps({"id": request_id, "ok": True, "result": {"delivered": True}})

    async def client_authorized(self, client):
        header = self.client_auth.get(client)
        if header is not None and not self.authorized(header):
            self.close_reasons[client] = "revoked"
            await client.close(code=1008)
            return False
        return True

    async def send(self, client, data):
        """Whether it went out; a client that is no longer paired, or whose connection broke, is closed."""
        try:
            async with asyncio.timeout(5):
                if not await self.client_authorized(client):
                    return False
                await client.send_json(data)
                return True
        except (ConnectionError, RuntimeError, TimeoutError) as exc:
            if client in self.clients:
                self.close_reasons[client] = (
                    "send_timeout" if isinstance(exc, TimeoutError) else "connection_lost"
                )
            self.clients.discard(client)
            await client.close()
            return False

    async def refresh_installed(self):
        """Re-read the installed Flatpak apps; on failure keep what the bridge knew."""
        try:
            listed = await process("flatpak", "list", "--app", "--columns=application")
        except (OSError, TimeoutError, BridgeError) as exc:
            LOG.warning("Could not list installed apps: %s", type(exc).__name__)
            return
        self.installed = set(listed.splitlines())

    async def require_installed(self, app):
        """Refuse an app that is not installed, after looking once more: it may be new."""
        if app.flatpak not in self.installed:
            await self.refresh_installed()
        if app.flatpak not in self.installed:
            raise BridgeError("not_installed", "Application is not installed")

    async def focus(self, app_id):
        app = next((a for a in APPS if a.id == app_id), None)
        if not app:
            raise BridgeError("unknown_app", "Unknown application")
        await self.require_installed(app)
        if not self.wm.ready.is_set():
            raise BridgeError("window_manager_unavailable", "No authoritative window snapshot")
        async with self.lock:
            return await self._focus(app)

    async def _focus(self, app):
        if self.display.in_use and self.display.holder == app.id:
            if self.display.state != "returning":
                return {"app": app.id}  # its film is what is on the screen
            await self.display.back()
        # Before anything is launched or activated: behind a film nobody would see it.
        async with self.display.desktop("focus"):
            return await self._activate(app)

    async def _activate(self, app):
        # Compositor closing animations can outlive a process; query live windows before launch decisions.
        await self.wm.refresh()
        hook = self.hook(app.id)
        if hook:
            await hook.refresh()
        # The IPC name disappears before KWin finishes animating a closing window.
        # A patched app's D-Bus name lock prevents another UI during a repeated launch.
        need_control = bool(hook and hook.state is None)
        windows = [w for w in self.wm.windows if app.matches(w)]
        if not windows or need_control:
            # Keep the subprocess reaped without waiting for the GUI process to exit.
            task = self.launch_tasks.get(app.id)
            if task is None or task.done() or need_control:
                running = (await process("flatpak", "ps", "--columns=application")).splitlines()
                if app.flatpak in running and not hook:
                    raise BridgeError(
                        "readiness_timeout",
                        "App is running without a controllable window; no duplicate launched",
                    )
                LOG.info(
                    "Launching %s; missing window=%s, missing control=%s", app.id, not windows, need_control
                )
                task = asyncio.create_task(self.launcher("flatpak", "run", app.flatpak))
                self.launch_tasks[app.id] = task
                # Retrieve errors even when the application exits after readiness.
                task.add_done_callback(lambda done: done.exception() if not done.cancelled() else None)
            if need_control:
                windows = []
            try:
                async with asyncio.timeout(25):
                    while not windows:
                        if task.done():
                            task.result()  # surface immediate launch failure
                        await asyncio.sleep(0.1)
                        if need_control:
                            await hook.refresh()
                        windows = [w for w in self.wm.windows if app.matches(w)]
                        if need_control and (not hook.state or not hook.state.get("ready")):
                            windows = []
            except TimeoutError as exc:
                if need_control and any(app.matches(w) for w in self.wm.windows):
                    # The app is up, but this build (or this start) never offered its control endpoint.
                    raise BridgeError(
                        "readiness_timeout",
                        "Application window appeared but its control endpoint did not answer",
                    ) from exc
                raise BridgeError("readiness_timeout", "Application did not acquire a window") from exc
        window = next((w for w in windows if w.get("active")), windows[0])
        await self.wm.focus(window["id"])
        return {"app": app.id}

    async def open_content(self, request):
        """Validate everything first, so unsupported content never launches or focuses an app."""
        adapter = ADAPTERS.get(request.get("app"))
        hook = self.hook(request.get("app"))
        if not adapter or not hook:
            raise BridgeError("unsupported", "No verified content hook for this application")
        if "resume" in request and not adapter.resume:
            raise BridgeError("unsupported", "Resume is supported only by Stremio")
        arguments = adapter.parse_open(request)
        if adapter.prefix + request["content_type"] not in adapter.content_types(hook):
            raise BridgeError("unsupported", "The application does not advertise this navigation type")
        app = next(a for a in APPS if a.id == adapter.app)
        await self.require_installed(app)
        if not self.wm.ready.is_set():
            raise BridgeError("window_manager_unavailable", "No authoritative window snapshot")
        async with self.lock:
            await self._focus(app)
            try:
                result = await getattr(hook, adapter.deliver)(request["id"], *arguments)
            except BridgeError as exc:
                self.diagnostics.hook_error(hook, exc)
                raise
            if adapter.app == "couchside":
                # The kind and request only: Music Assistant URIs and search text stay out of the journal.
                LOG.info(
                    "Couchside acknowledged navigation to %s (request %s)",
                    request["content_type"],
                    request["id"][:8],
                )
            # UI navigation cannot bypass Wayland's focus policy; KWin confirms it.
            await self._focus(app)
            await self.notify()
            if adapter.owner:
                return {"app": adapter.app, "view": result["view"], "playback_owner": adapter.owner}
            return {"app": adapter.app, **result}

    async def player_command(self, request):
        if self.sessions:
            self.sessions.invalidate_app(request.get("app"))
        adapter = ADAPTERS.get(request.get("app"))
        hook = self.hook(request.get("app"))
        if not adapter or not hook or not adapter.commands:
            raise BridgeError("unsupported", "No verified playback controller for this application")
        command = request["command"]
        if command not in adapter.commands:
            raise BridgeError("unsupported", "This application does not support that player command")
        kwargs = {}
        if command == "seek":
            validate_seek(request.get("position"))
            kwargs["position"] = request["position"]
        if command == "volume_set":
            validate_volume(request.get("volume_level"))
            kwargs["volume_level"] = request["volume_level"]
        if command == "volume_mute":
            if not isinstance(request.get("muted"), bool):
                raise BridgeError("invalid_request", "Muted must be boolean")
            kwargs["muted"] = request["muted"]
        sessions = self.sessions
        with sessions.commanded(adapter.app, command) if sessions else contextlib.nullcontext():
            async with self.lock:
                try:
                    result = await hook.control(request["id"], command, **kwargs)
                except BridgeError as exc:
                    self.diagnostics.hook_error(hook, exc)
                    raise
                await self.notify()
                return result

    async def search_results(self, request):
        """The videos of the YouTube search on screen. Read-only: no focus, launch or `self.lock`."""
        if request.keys() - {"id", "command", "app"}:
            raise BridgeError("invalid_request", "Unexpected command arguments")
        hook = self.hook("vacuumtube") if request.get("app") == "vacuumtube" else None
        if hook is None:
            raise BridgeError("unsupported", "No search results for this application")
        previous = significant(self.snapshot())
        try:
            return {"app": "vacuumtube", **await hook.search_results()}
        finally:
            # The service's loop compares with what it read last, so it would miss a change read here.
            if previous != significant(self.snapshot()):
                await self.notify()

    async def component_command(self, request):
        """Validate, then forward as one `Execute`. No `self.lock`: a cold launch holds it for 25 s."""
        name, target = COMPONENT_COMMANDS[request["command"]]
        hook = self.components.hooks[name] if self.components is not None else None
        if hook is None or hook.owner is None or hook.state is None:
            raise BridgeError("unsupported", f"{name.capitalize()} is not running")
        arguments = validate_component(request["command"], request, hook.state)
        try:
            result = await hook.request(target, request["id"], **arguments)
        except BridgeError as exc:
            self.diagnostics.hook_error(hook, exc)
            raise
        await hook.refresh()
        await self.notify()
        return result

    async def update_command(self, request):
        """`update_check` and `update_install`: nothing in the request chooses what is installed."""
        install = request["command"] == "update_install"
        if request.keys() - ({"id", "command", "even_if_playing"} if install else {"id", "command"}):
            raise BridgeError("invalid_request", "Unexpected command arguments")
        if self.updates is None:
            raise BridgeError("unsupported", "Updates are unavailable")
        if not install:
            result = await self.updates.check()
        else:
            even_if_playing = request.get("even_if_playing", False)
            if not isinstance(even_if_playing, bool):
                raise BridgeError("invalid_request", "even_if_playing must be boolean")
            playing = is_playing({"snapshot": self.snapshot()})
            result = await self.updates.install(playing, even_if_playing)
        await self.notify()
        return result

    async def execute(self, request):
        command = request.get("command")
        global_media = (
            "pause_active",
            "pause_all",
            "resume_active",
            "resume_previously_paused",
            "stop_active",
            "stop_all",
        )
        local_power = ("screen_off", "screen_on", "lock_screen", "get_power_state")
        system_audio = ("mute", "unmute", "set_volume")
        if command in global_media + local_power + system_audio:
            allowed = {"id", "command", "volume_level"} if command == "set_volume" else {"id", "command"}
            if request.keys() - allowed:
                raise BridgeError("invalid_request", "Unexpected command arguments")
            if command in global_media and self.sessions:
                result = await self.sessions.execute(command)
            elif command in local_power and self.power:
                if command == "get_power_state":
                    result = await self.power.refresh()
                elif command == "lock_screen":
                    result = await self.power.lock()
                else:
                    result = await self.power.display(command == "screen_on")
            elif command in system_audio and self.audio:
                result = await self.audio.execute(command, request.get("volume_level"))
            else:
                raise BridgeError("unsupported", "The requested system module is unavailable")
            await self.notify()
            return result
        if command in LIGHT_COMMANDS:
            if request.keys() - {"id", "command"} - LIGHT_ARGUMENTS[command]:
                raise BridgeError("invalid_request", "Unexpected command arguments")
            if not self.lights or not self.lights.enabled:
                raise BridgeError("unsupported", "LedFx and HyperHDR control is turned off")
            result = await self.lights.execute(
                command, {k: v for k, v in request.items() if k not in ("id", "command")}
            )
            await self.notify()
            return result
        if command == "set_music_auto_pause":
            if request.keys() - {"id", "command", "enabled"}:
                raise BridgeError("invalid_request", "Unexpected command arguments")
            if not self.auto_pause:
                raise BridgeError("unsupported", "Music auto-pause is unavailable")
            result = self.auto_pause.set(request.get("enabled"))
            await self.notify()
            return result
        if command in COMPONENT_COMMANDS:
            return await self.component_command(request)
        if command in ("interrupt_begin", "interrupt_end"):
            # The owner is always Home Assistant; `id` is the request's own id.
            begin = command == "interrupt_begin"
            argument, names = (
                ("reason", ("release_audio", "resume", "display"))
                if begin
                else ("interruption_id", ("resume",))
            )
            options = {name: request[name] for name in names if name in request}
            if request.keys() - {"id", "command", argument, *names}:
                raise BridgeError("invalid_request", "Unexpected command arguments")
            for name, value in options.items():
                if problem := check_option(name, value):
                    raise BridgeError("invalid_request", problem)
            if begin:
                return await self.interruption_begin("home_assistant", request.get("reason", ""), **options)
            if not isinstance(request.get("interruption_id"), str):
                raise BridgeError("invalid_request", "An interruption id is required")
            record = self.sessions and self.sessions.interruptions.get(request["interruption_id"])
            if not record or record["owner"] == "home_assistant":
                await self.interruption_end(request["interruption_id"], **options)
            # Clients can read every id, but one of a component is as unknown here as a made-up one.
            return {}
        if command in UPDATE_COMMANDS:
            return await self.update_command(request)
        if command == "search_results":
            return await self.search_results(request)
        if command == "diagnostics":
            if request.keys() - {"id", "command"}:
                raise BridgeError("invalid_request", "Unexpected command arguments")
            return self.diagnostics.to_dict(self)
        if command not in (
            "get_state",
            "browse",
            "focus",
            "open",
            "open_uri",
            "play",
            "pause",
            "stop",
            "seek",
            "volume_set",
            "volume_mute",
        ):
            raise BridgeError("unsupported", "Command is not supported")
        allowed = {"id", "command", "app"} if command == "focus" else {"id", "command"}
        if command == "open_uri":
            allowed = {"id", "command", "uri", "app"}
        if command == "browse":
            allowed = {"id", "command", "app", "path", "offset", "limit"}
        if command == "open":
            allowed = {"id", "command", "app", "content_type", "content_id", "resume"}
        if command in ("play", "pause", "stop", "seek", "volume_set", "volume_mute"):
            arguments = {"seek": {"position"}, "volume_set": {"volume_level"}, "volume_mute": {"muted"}}
            allowed = {"id", "command", "app"} | arguments.get(command, set())
        if request.keys() - allowed:
            raise BridgeError("unsupported", "Content and additional arguments are not supported yet")
        if command == "open_uri":
            resolved = parse_uri(request.get("uri"))
            if "app" in request and request["app"] != resolved["app"]:
                raise BridgeError("unsupported", "This URI targets a different app player")
            return await self.execute({"id": request["id"], **resolved})
        if command in ("play", "pause", "stop", "seek", "volume_set", "volume_mute"):
            return await self.player_command(request)
        if command == "open":
            return await self.open_content(request)
        if command == "focus":
            return await self.focus(request.get("app"))
        if command == "browse":
            if "app" in request:
                adapter, hook = ADAPTERS.get(request["app"]), self.hook(request["app"])
                if not adapter or not hook:
                    raise BridgeError("unsupported", "No library for this application")
                path, offset, limit = request.get("path"), request.get("offset", 0), request.get("limit", 50)
                validate_page(offset, limit, path)
                if adapter.app == "flimmer":
                    if path is not None:
                        raise BridgeError("invalid_request", "The channel catalogue has no sections")
                    result = await hook.browse(offset, limit)
                    kinds = ["channel"] * len(result["items"])
                else:
                    result = await hook.browse(path, offset, limit)
                    kinds = [item["content_type"] for item in result["items"]]
                for item, kind in zip(result["items"], kinds, strict=True):
                    # The typed ID a client passes straight back to `open`.
                    item["media_content_type"] = adapter.prefix + kind if kind else None
                return result
            if "offset" in request or "limit" in request or "path" in request:
                raise BridgeError("invalid_request", "Pagination requires an application catalogue")
            return {
                "items": [
                    {"id": a.id, "title": a.name, "media_content_type": "app"}
                    for a in APPS
                    if a.flatpak in self.installed
                ]
            }
        return self.snapshot()

    async def handle(self, payload, cache, transport="websocket", allowed=None):
        """Run one JSON request from any transport and return its acknowledgement.

        `cache` is the caller's per-connection memory that makes retries idempotent; `allowed`,
        when given, is the only commands this transport may run.
        """
        request_id = None
        data = None
        entry = None
        try:
            try:
                data = json.loads(payload)
            except (ValueError, RecursionError) as exc:
                # Not only JSONDecodeError: a number of thousands of digits, and deep nesting.
                raise BridgeError("invalid_request", "Expected a JSON object") from exc
            if not isinstance(data, dict):
                raise BridgeError("invalid_request", "Expected an object")
            request_id = data.get("id")
            if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
                request_id = None
                raise BridgeError("invalid_request", "A request ID is required")
            if allowed is not None and data.get("command") not in allowed:
                raise BridgeError("unsupported", "This command is not available here")
            if transport == "mqtt" and data.get("command") in UPDATE_COMMANDS:
                # Anyone who may publish on the broker could otherwise update the TV.
                raise BridgeError("unsupported", "Updates are not available over MQTT")
            if request_id in cache and data == cache[request_id][0]:
                return cache[request_id][1]  # a retry: answered and recorded once already
            entry = self.diagnostics.command_started(request_id, data, transport)
            if request_id in cache:
                raise BridgeError("invalid_request", "Request ID reused with different data")
            result = await self.execute(data)
            response = {"type": "result", "id": request_id, "ok": True, "result": result}
        except BridgeError as exc:
            response = {
                "type": "result",
                "id": request_id,
                "ok": False,
                "error": {"code": exc.code, "message": str(exc)},
            }
            if getattr(exc, "origin", None):
                # The origin Glance refused a camera for, so the client can say which one to trust.
                response["error"]["origin"] = exc.origin
        except Exception:
            LOG.exception("Request failed")
            response = {
                "type": "result",
                "id": request_id,
                "ok": False,
                "error": {"code": "internal_error", "message": "Bridge operation failed"},
            }
        if entry is None:
            entry = self.diagnostics.command_started(request_id, data, transport)
        self.diagnostics.command_finished(entry, response, id(cache))
        if not response["ok"]:
            self._log_failure(entry, response)
        if request_id and request_id not in cache:
            cache[request_id] = (data, response)
            if len(cache) > 128:
                cache.popitem(last=False)
        return response

    @staticmethod
    def _log_failure(entry, response):
        """One journal line per failed request, from the recorder's sanitized names only."""
        entry = entry or {}
        code = entry.get("error_code") or "error"
        # A client's own mistake is routine; anything else means the TV could not do what was asked.
        level = (
            logging.INFO
            if code in ("invalid_request", "unsupported", "playing", "up_to_date")
            else logging.WARNING
        )
        LOG.log(
            level,
            "Request %s failed: %s %s via %s (%s)",
            (entry.get("id") or "-")[:8],
            entry.get("command") or "-",
            entry.get("app") or "system",
            entry.get("transport") or "-",
            code,
        )

    async def pair(self, request):
        """Swap the code shown on the TV for this client's own token. No browser origins."""
        status = {"invalid_request": 400, "invalid_code": 403, "too_many_clients": 409, "rate_limited": 429}
        try:
            if request.headers.get("Origin"):
                raise BridgeError("invalid_request", "Browser origins cannot pair")
            if not self.pairing:
                raise BridgeError("unsupported", "Pairing is not available")
            try:
                body = await request.json()
            except ValueError as exc:
                raise BridgeError("invalid_request", "Expected a JSON object") from exc
            if not isinstance(body, dict) or body.keys() - {"code", "name"}:
                raise BridgeError("invalid_request", "Expected code and name only")
            # The peer address itself: a forwarded-for header is not trusted, anyone can set it.
            token = self.pairing.redeem(body.get("code"), body.get("name"), request.remote)
        except BridgeError as exc:
            return web.json_response(
                {"ok": False, "error": {"code": exc.code, "message": str(exc)}},
                status=status.get(exc.code, 404),
            )
        reply = {
            "ok": True,
            "token": token,
            "device_id": self.config["device_id"],
            "name": self.config.get("name", socket.gethostname()),
        }
        if self.tls:
            reply["tls"] = dict(self.tls)  # the certificate a client pins from now on
        return web.json_response(reply)

    async def websocket(self, request):
        authorization = request.headers.get("Authorization", "")
        if request.headers.get("Origin") or not self.authorized(authorization):
            raise web.HTTPUnauthorized()
        ws = web.WebSocketResponse(max_msg_size=16384, heartbeat=20)
        await ws.prepare(request)
        self.clients.add(ws)
        self.client_auth[ws] = authorization
        self.diagnostics.ws_connected()
        cache = OrderedDict()
        unexpected = False
        await self.send(ws, self.snapshot())
        try:
            async for msg in ws:
                if not await self.client_authorized(ws):
                    break
                if msg.type != web.WSMsgType.TEXT:
                    unexpected = msg.type != web.WSMsgType.ERROR
                    break
                await self.send(ws, await self.handle(msg.data, cache))
        finally:
            self.clients.discard(ws)
            self.client_auth.pop(ws, None)
            reason = self.close_reasons.pop(ws, None) or close_reason(ws, unexpected)
            self.diagnostics.ws_disconnected(reason)
            LOG.info("WebSocket client closed (%s)", reason)
        return ws


def application(bridge):
    app = web.Application(client_max_size=16384)
    app.router.add_get("/ws", bridge.websocket)
    app.router.add_post("/pair", bridge.pair)

    async def health(request):
        reply = {"ok": bridge.wm.ready.is_set(), "protocol": 1}
        if bridge.tls:
            reply["tls_port"] = bridge.tls["port"]
        return web.json_response(reply)

    app.router.add_get("/health", health)
    return app


async def serve(config_path, diagnostics=None):
    config = load_config(config_path)
    mqtt_options = mqtt_settings(config)
    mqtt_link = None
    monitor = Path(config["monitor_path"])
    wm = KWin(monitor)
    bridge = Bridge(config, wm, diagnostics=diagnostics)
    bridge.pairing = Pairing(Path(config_path).parent / "clients.json", changed=bridge.diagnostics.changed)
    wm.recorder = bridge.diagnostics
    notification = None

    # Applications and MPRIS players announce their own changes; the timer is only a
    # safety net, plus the sole source for hooks that never announce anything.
    wake = asyncio.Event()

    def changed():
        nonlocal notification
        if notification is None or notification.done():
            notification = asyncio.create_task(bridge.window_changed())
        wake.set()  # the app in front may have changed: place or release the speaker hold now

    wm.changed = changed
    runner = None
    hook_poll = None
    system_bus = None
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stopping.set)
    try:
        await bridge.refresh_installed()
        await wm.start()
        bridge.diagnostics.started(config.get("port", 8765))
        # A second, read-only interface on the name the KWin receiver already owns.
        status = StatusInterface(lambda: json.dumps(bridge.status()))
        wm.bus.export(STATUS_PATH, status)
        wm.bus.export(STATUS_PATH, PairingInterface(bridge.pairing.start))
        bridge.diagnostics.listeners.append(StatusSignal(status.StatusChanged))
        bridge.pairing.refresh()  # keep a code on screen while nothing has paired
        bridge.couchside = CouchsideHook(wm.bus, config.get("couchside_control", False))
        bridge.stremio = StremioHook(wm.bus, config.get("stremio_control", False))
        bridge.flimmer = FlimmerHook(wm.bus, config.get("flimmer_control", False))
        bridge.vacuumtube = VacuumTubeHook(config.get("vacuumtube_control", False))
        hooks = [getattr(bridge, app) for app in ADAPTERS]
        bridge.components = Components(wm.bus)
        components = list(bridge.components.hooks.values())
        for hook in hooks + components:
            hook.recorder = bridge.diagnostics

        system_bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        bridge.display = ExclusiveDisplay(wm.bus)
        bridge.power = PowerManager(
            wm.bus, system_bus, config.get("power", {}), changed=changed, exclusive=bridge.display
        )
        bridge.audio = AudioManager()
        bridge.lights = Lights(config, wm.bus, system_bus, user=getpass.getuser())
        bridge.sendspin = SendspinMonitor()
        bridge.speaker_hold = SpeakerHold()
        bridge.app_volumes = AppVolumes(config.get("reset_app_volumes", True))
        bridge.auto_pause = MusicAutoPause(
            Path(config_path).parent / "sendspin.json", config.get("pause_music_for_video", True)
        )
        mpris = MprisRegistry(wm.bus)
        bridge.sessions = SessionController(bridge, mpris, display=bridge.display)
        bridge.updates = Updates(config_path)
        await bridge.updates.refresh()
        mpris.changed = bridge.sessions.transition
        # Local interfaces for programs on the TV, on the same object as Status.
        InterruptionsInterface(
            bridge.interruption_begin, bridge.interruption_end, bridge.sessions.listing, bridge.owned
        ).export(wm.bus, STATUS_PATH)
        wm.bus.export(STATUS_PATH, ControlInterface(bridge.local))
        wm.bus.export(STATUS_PATH, RequestsInterface(bridge.glance_request))
        for name, hook in bridge.components.hooks.items():
            hook.on_owner_lost = functools.partial(bridge.owner_lost, name)

        mpris.on_change = wake.set
        mpris.follow("vacuumtube", bridge.vacuumtube)
        for hook in hooks + components:
            hook.on_change = wake.set
            if hook in hooks:
                hook.on_change = functools.partial(bridge.sessions.noticed, hook, wake.set)
            await hook.subscribe()

        def display_changed():
            bridge.later(bridge.notify())
            wake.set()  # the speaker hold follows the app in front

        await bridge.display.subscribe()
        bridge.display.on_change = display_changed
        await asyncio.gather(
            bridge.power.initialize(), bridge.audio.refresh(), mpris.initialize(), bridge.lights.refresh()
        )

        async def observe():
            slow_at = lights_at = 0
            while True:
                now = loop.time()
                slow = now >= slow_at
                wake.clear()  # anything announced from here on triggers another pass
                previous = significant(bridge.snapshot())
                jobs = [bridge.sessions.observe(full=slow)]
                if slow or bridge.couchside.stale:
                    jobs.append(bridge.couchside.refresh())
                jobs += [hook.refresh() for hook in components if slow or hook.stale]
                if slow:
                    # Display, logind and PipeWire state need subprocesses; keep them off the fast path.
                    slow_at = now + SLOW_POLL
                    # Apps installed or removed while the bridge runs.
                    jobs += [
                        bridge.power.refresh(),
                        bridge.audio.refresh(),
                        bridge.refresh_installed(),
                        bridge.sendspin.refresh(),
                        bridge.updates.refresh(),
                    ]
                    if bridge.updates.due():
                        bridge.later(bridge.updates.background_check())
                if now >= lights_at:
                    lights_at = now + LIGHTS_POLL
                    jobs.append(bridge.lights.refresh())
                results = await asyncio.gather(*jobs, return_exceptions=True)
                for failure in (r for r in results if isinstance(r, Exception)):
                    LOG.warning(
                        "State refresh failed: %s (%s)",
                        type(failure).__name__,
                        getattr(failure, "code", "unexpected"),
                    )
                try:
                    # Every pass, so at least every FAST_POLL: often enough to renew the hold in time.
                    if await bridge.check_speaker_hold():
                        wake.set()  # read the paused music and tell clients at once
                except Exception as exc:  # never let the hold stop state updates
                    LOG.warning("Speaker hold failed: %s", type(exc).__name__)
                try:
                    if await bridge.check_auto_pause():
                        wake.set()  # read the paused state at once
                except Exception as exc:  # never let the pause stop state updates
                    LOG.warning("Music auto-pause failed: %s", type(exc).__name__)
                try:
                    # The first pass is the start; Assist's state is read every pass, streams every 10 s.
                    await bridge.check_app_volumes()
                except Exception as exc:  # never let volumes stop state updates
                    LOG.warning("Application volumes failed: %s", type(exc).__name__)
                # An interruption also changes between passes: it expires, or a slow read ends.
                if (
                    previous != significant(bridge.snapshot())
                    or bridge.announced != bridge.sessions.listing()
                ):
                    await bridge.notify()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(wake.wait(), FAST_POLL)
                await asyncio.sleep(0.05)  # coalesce bursts of notifications

        await asyncio.gather(*(hook.refresh() for hook in hooks + components))
        hook_poll = asyncio.create_task(observe())
        runner = web.AppRunner(application(bridge))
        await runner.setup()
        # The same application over TLS, beside plaintext for older clients. Without it (turned
        # off, no certificate, port taken) the bridge still serves plaintext. TLS starts first, so
        # nothing answers on plaintext before /health and the snapshot can say where TLS is.
        secure = tls_port(config)
        if secure is not None and (found := await tls_identity(Path(config_path).parent)):
            try:
                await web.TCPSite(
                    runner, config.get("host", "127.0.0.1"), secure, ssl_context=found.context
                ).start()
            except OSError as exc:
                LOG.warning("TLS port %d is unavailable, serving plaintext only: %s", secure, exc.strerror)
            else:
                bridge.tls = {"port": secure, "fingerprint": found.fingerprint}
                LOG.info("Serving TLS on port %d", secure)
        site = web.TCPSite(runner, config.get("host", "127.0.0.1"), config.get("port", 8765))
        await site.start()
        await advertise(
            system_bus,
            config,
            socket.gethostname(),
            bridge.diagnostics,
            tls_port=bridge.tls["port"] if bridge.tls else None,
        )
        if mqtt_options:
            mqtt_link = asyncio.create_task(MqttLink(bridge, mqtt_options).run())
        lost = asyncio.create_task(wm.lost.wait())
        disconnected = asyncio.create_task(wm.bus.wait_for_disconnect())
        shutdown = asyncio.create_task(stopping.wait())
        try:
            done, _ = await asyncio.wait((lost, disconnected, shutdown), return_when=asyncio.FIRST_COMPLETED)
            if shutdown not in done:
                raise RuntimeError("KWin or session bus disappeared; restart required")
        finally:
            for task in (lost, disconnected, shutdown):
                task.cancel()
            await asyncio.gather(lost, disconnected, shutdown, return_exceptions=True)
    finally:
        for task in (hook_poll, mqtt_link):
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        if bridge.speaker_hold:
            bridge.speaker_hold.release()  # the speaker comes back with the bridge gone
        if runner:
            for client in list(bridge.clients):
                await client.close(code=1001, message=b"Bridge stopping")
            await runner.cleanup()
        if notification:
            notification.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await notification
        if bridge.lights:
            await bridge.lights.close()
        if system_bus:
            system_bus.disconnect()
        await wm.close()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["update"]:
        # `bigscreen-bridge update [--check]`: for a person at a shell on the TV.
        raise SystemExit(update_cli(argv[1:]))
    parser = argparse.ArgumentParser(
        epilog="bigscreen-bridge update [--check]: install the newest release now (see --help there)"
    )
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    diagnostics = Recorder()
    diagnostics.install()
    try:
        asyncio.run(serve(args.config, diagnostics))
    except KeyboardInterrupt:
        pass
    finally:
        diagnostics.uninstall()
