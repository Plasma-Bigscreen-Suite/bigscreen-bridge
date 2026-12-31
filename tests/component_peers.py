"""A private session bus and stand-ins for Glance, Ambient, Assist and Couchloom Cast on it.

The bus is a `dbus-daemon` of its own with no service activation, so a test can never reach,
or start, anything on the session bus of the machine it runs on.
"""

import asyncio
import copy
import json
import subprocess

import pytest
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, method, signal

CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:tmpdir=/tmp</listen>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""

STATES = {
    "glance": {
        "state": "idle",
        "capabilities": ["show", "open", "expand", "minimize", "dismiss", "toggle", "get_state"],
        "active": None,
        "queued": 0,
        "experience": None,
        "experiences": [
            {"id": "camera", "presentations": ["interactive", "fullscreen"], "params": ["camera"]},
            {"id": "cameras", "presentations": ["fullscreen"], "params": ["cameras"]},
            {"id": "tv-controls", "presentations": ["interactive"], "params": []},
            {"id": "image", "presentations": ["passive", "fullscreen"], "params": ["url"]},
            {"id": "video", "presentations": ["passive", "fullscreen"], "params": ["url"]},
            {"id": "dashboard", "presentations": ["fullscreen"], "params": ["url"]},
        ],
        "interruption": False,
    },
    "ambient": {
        "state": "idle",
        "capabilities": ["start", "stop", "next", "configure", "get_state"],
        "enabled": True,
        "source": "scenic",
        "collection": "earth",
        "collections": [{"id": "earth", "name": "Earth"}, {"id": "cities", "name": "Cities"}],
        "style": "kenburns",
        "interval": 30,
        "show_clock": True,
        "show_date": True,
        "show_music": True,
        "idle_timeout": 600,
        # Ambient 0.5.0: burn-in protection and picture quality, beyond the contract's keys.
        "burn_in_protection": "standard",
        "clock_position": "moving",
        "text_color": "shifting",
        "relocate_minutes": 5,
        "min_resolution": "any",
        "picture_shape": "any",
        # The Ambient release with motion scenery.
        "scenery": "photos",
        "footage": {"available": False, "scene": None, "offline": []},
        "pictures": {
            "total": 120,
            "eligible": 96,
            "too_small": 20,
            "unknown_size": 4,
            "not_panorama": 0,
            "showing_all": False,
        },
        "immich": {
            "configured": False,
            "connected": False,
            "albums": [],
            "people": [],
            "people_match": "any",
            "favorites": False,
        },
        "current": None,
    },
    "assist": {
        "state": "idle",
        # Assist 0.5.1: `toggle`, `prepare` and `finish` (push-to-talk), and `mode` in the state.
        "capabilities": [
            "activate",
            "prepare",
            "toggle",
            "cancel",
            "finish",
            "get_state",
            "set_muted",
            "set_wake_word",
        ],
        "wake_word": {"enabled": True, "mode": "local", "phrases": ["hey bigscreen"]},
        "microphone": {"available": True, "muted": False},
        "home_assistant": {"configured": True, "connected": True},
        "pipeline": None,
        "conversation": False,
        "partial_transcription": False,
        "last_outcome": None,
        "mode": None,
    },
    # Couchloom Cast's redacted view for Home Assistant (couchloom-cast integrations/redact.py).
    "cast": {
        "state": "playing",
        "capabilities": ["get_state", "send", "enqueue", "stop", "control"],
        "enabled": True,
        "now_playing": {
            "private": False,
            "status": "playing",
            "media_type": "youtube_video",
            "player": "vacuumtube",
            "live": False,
            "duration": 2707.0,
            "sender_role": "device",
            "title": "Alpine Light",
            "source": "YouTube",
        },
        "queue_length": 3,
        "queue_paused": False,
        "controls": ["pause", "stop"],
        "volume_mode": "step",
        "cec": {"connected": True, "tv_power": "on", "active_source": True},
        "pending_requests": 0,
    },
}

# What `get_state` of a Glance that shows cards adds to the state above; an older one has none of it.
CARDS = {
    "card_schema": 1,
    "card_layouts": ["text", "key_value", "list", "poster_grid", "chart", "comparison", "steps"],
    "features": ["overlay_events", "key_targets", "cards", "card_select"],
}


def state_of(component, **changes):
    """A valid `get_state` result of `component`, with `changes` applied."""
    return {
        "protocol": 1,
        "component": component,
        "version": "0.1.0",
        "ready": True,
        **copy.deepcopy(STATES[component]),
        **changes,
    }


@pytest.fixture
def private_bus(tmp_path):
    config = tmp_path / "bus.conf"
    config.write_text(CONFIG)
    daemon = subprocess.Popen(
        ["dbus-daemon", f"--config-file={config}", "--nofork", "--print-address=1"],
        stdout=subprocess.PIPE,
        text=True,
    )
    address = daemon.stdout.readline().strip()
    yield address
    daemon.terminate()
    daemon.wait(5)
    daemon.stdout.close()


async def close(connection):
    """Disconnect and wait until the library has closed the socket."""
    connection.disconnect()
    await asyncio.wait_for(connection.wait_for_disconnect(), 5)


def hang(connection):
    """Stop reading from the bus, as a bridge that hangs does; call the result to go on."""
    loop = asyncio.get_running_loop()
    descriptor = connection._fd
    reader = loop._selector.get_key(descriptor).data[0]
    callback, arguments = reader._callback, reader._args  # removing it forgets them
    loop.remove_reader(descriptor)
    return lambda: loop.add_reader(descriptor, callback, *arguments)


@pytest.fixture
async def bus(private_bus):
    connection = await MessageBus(bus_address=private_bus).connect()
    yield connection
    await close(connection)


async def until(predicate, attempts=500):
    """Wait for `predicate()` to become true; fail the test after about five seconds."""
    for _ in range(attempts):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("The condition was not reached")


class FakeComponent(ServiceInterface):
    """`org.bigscreen.<Name>` with `Execute(s) -> s` and `StateChanged`.

    `get_state` answers `state`; every other request is kept in `requests` and answered from
    `replies` (command -> result object, or `{"error": {...}}`), `{}` by default.
    """

    def __init__(self, component, state=None):
        self.label = component.capitalize()
        super().__init__(f"org.bigscreen.{self.label}")
        self.component = component
        self.state = state_of(component) if state is None else state
        self.requests = []
        self.replies = {}
        self.connection = None
        self.connections = []  # every connection made, closed when the test ends

    @method()
    def Execute(self, request: "s") -> "s":  # noqa: F821
        data = json.loads(request)
        if data["command"] == "get_state":
            return json.dumps({"id": data["id"], "ok": True, "result": self.state})
        self.requests.append(data)
        reply = self.replies.get(data["command"], {})
        if isinstance(reply, dict) and "error" in reply:
            return json.dumps({"id": data["id"], "ok": False, "error": reply["error"]})
        return json.dumps({"id": data["id"], "ok": True, "result": reply})

    @signal()
    def StateChanged(self):
        return None

    def change(self, **changes):
        """Change the state and announce it, as a component does."""
        self.state.update(changes)
        self.StateChanged()

    async def start(self, address):
        self.connection = await MessageBus(bus_address=address).connect()
        self.connections.append(self.connection)
        self.connection.export(f"/org/bigscreen/{self.label}", self)
        await self.connection.request_name(self.name)
        return self

    def stop(self):
        if self.connection:
            self.connection.disconnect()
            self.connection = None


@pytest.fixture
async def peers(private_bus):
    """Start fakes with `await peers("glance")`; all are stopped after the test."""
    started = []

    async def start(component, state=None):
        peer = await FakeComponent(component, state).start(private_bus)
        started.append(peer)
        return peer

    yield start
    for peer in started:
        for connection in peer.connections:
            await close(connection)
