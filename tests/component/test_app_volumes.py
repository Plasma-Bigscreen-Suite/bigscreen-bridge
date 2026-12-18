"""Application volumes back at 100%: at start, when Assist goes back to idle and for a new stream,
never while Assist is busy, against a stand-in for pactl that keeps volumes and mute like PipeWire."""

import asyncio
import json
import logging
import os
import signal
from types import SimpleNamespace

import aiohttp
import pytest
from bigscreen_bridge import server
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.app_volumes import FULL, RETRY_SECONDS, AppVolumes
from test_diagnostics import AUTH
from test_service_edges import lifecycle, until_healthy  # noqa: F401  (the fixture)

LOW = 13107  # 20%
LOGGER = "bigscreen_bridge.app_volumes"


class PipeWire:
    """`pactl` with sink inputs: lists them as JSON and sets their volume, nothing else."""

    def __init__(self, **streams):
        # index -> [name, per-channel values, muted]
        self.streams = {}
        for key, (name, value, *muted) in streams.items():
            self.streams[int(key.removeprefix("s"))] = [name, [value, value], bool(muted and muted[0])]
        self.calls, self.fail = [], set()

    def add(self, index, name, value, muted=False):
        self.streams[index] = [name, [value, value], muted]

    def level(self, index):
        return self.streams[index][1][0]

    def sets(self):
        return [call[1] for call in self.calls if call[0] == "set-sink-input-volume"]

    async def __call__(self, *argv, env=None):
        assert argv[0] == "pactl"
        self.calls.append(argv[1:])
        if argv[1] == "--format=json":
            assert argv[2:] == ("list", "sink-inputs")
            if "list" in self.fail:
                raise BridgeError("system_error", "System operation failed")
            if "garbage" in self.fail:
                return "Connection failure: Connection refused"
            return json.dumps(
                [
                    {
                        "index": index,
                        "mute": muted,
                        "corked": False,
                        "volume": {
                            channel: {"value": value, "value_percent": f"{round(value * 100 / FULL)}%"}
                            for channel, value in zip(("front-left", "front-right"), values, strict=True)
                        },
                        "properties": {"application.name": name},
                    }
                    for index, (name, values, muted) in self.streams.items()
                ]
            )
        assert argv[1] == "set-sink-input-volume" and argv[3] == "100%", argv
        if "set" in self.fail or int(argv[2]) not in self.streams:
            raise BridgeError("system_error", "System operation failed")
        self.streams[int(argv[2])][1] = [FULL, FULL]  # the volume only: mute is its own
        return ""


class Clock:
    def __init__(self):
        self.now = 500.0

    def __call__(self):
        return self.now


def listing(pipewire):
    """The bridge's own stream listing (AudioManager's), as far as this module reads it."""
    return [{"index": index} for index in pipewire.streams]


@pytest.fixture
def clock():
    return Clock()


def volumes(pipewire, clock, enabled=True):
    return AppVolumes(enabled, runner=pipewire, pactl="pactl", clock=clock)


async def test_at_start_every_stream_below_100_goes_to_100_once(clock, caplog):
    pipewire = PipeWire(s3=("VacuumTube", LOW), s4=("Stremio TV", 32768), s5=("Flimmer", FULL))
    reset = volumes(pipewire, clock)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert await reset.check(None, listing(pipewire)) == ["VacuumTube", "Stremio TV"]
    assert pipewire.sets() == ["3", "4"]  # Flimmer was already at 100%: no command for it
    assert [pipewire.level(i) for i in (3, 4, 5)] == [FULL, FULL, FULL]
    assert caplog.messages == ["Set 2 application streams to 100%: Stremio TV, VacuumTube"]
    pipewire.calls.clear()
    assert await reset.check(None, listing(pipewire)) == []
    assert pipewire.calls == []  # nothing due: pactl is not even asked


async def test_nothing_below_100_logs_nothing(clock, caplog):
    pipewire = PipeWire(s1=("VacuumTube", FULL))
    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert await volumes(pipewire, clock).check("idle", listing(pipewire)) == []
    assert pipewire.sets() == [] and caplog.messages == []


async def test_one_stream_is_logged_in_the_singular(clock, caplog):
    pipewire = PipeWire(s1=("VacuumTube", LOW))
    with caplog.at_level(logging.INFO, logger=LOGGER):
        await volumes(pipewire, clock).check("idle", listing(pipewire))
    assert caplog.messages == ["Set 1 application stream to 100%: VacuumTube"]


async def test_a_muted_stream_gets_its_volume_and_keeps_its_mute(clock):
    pipewire = PipeWire(s7=("Stremio TV", LOW, True))
    await volumes(pipewire, clock).check(None, listing(pipewire))
    assert pipewire.streams[7] == ["Stremio TV", [FULL, FULL], True]
    assert not any("mute" in " ".join(call) for call in pipewire.calls)


async def test_a_stream_above_100_comes_down_to_100(clock):
    pipewire = PipeWire(s2=("VacuumTube", 98304))
    await volumes(pipewire, clock).check(None, listing(pipewire))
    assert pipewire.level(2) == FULL


async def test_a_volume_changed_by_hand_stays_until_the_next_trigger(clock):
    pipewire = PipeWire(s1=("VacuumTube", LOW))
    reset = volumes(pipewire, clock)
    await reset.check(None, listing(pipewire))
    pipewire.streams[1][1] = [LOW, LOW]  # turned down by hand in pavucontrol
    for _ in range(3):
        assert await reset.check("idle", listing(pipewire)) == []
    assert pipewire.level(1) == LOW


async def test_a_new_stream_is_set_and_the_others_are_left_alone(clock, caplog):
    pipewire = PipeWire(s1=("VacuumTube", LOW))
    reset = volumes(pipewire, clock)
    await reset.check(None, listing(pipewire))
    pipewire.streams[1][1] = [LOW, LOW]  # by hand
    pipewire.add(2, "Stremio TV", LOW)  # restored at a remembered low level
    pipewire.calls.clear()
    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert await reset.check(None, listing(pipewire)) == ["Stremio TV"]
    assert pipewire.sets() == ["2"] and pipewire.level(1) == LOW
    assert caplog.messages == ["Set 1 application stream to 100%: Stremio TV"]
    pipewire.add(3, "Flimmer", FULL)
    pipewire.calls.clear()
    assert await reset.check(None, listing(pipewire)) == []
    assert pipewire.sets() == []  # new, but already at 100%


async def test_a_new_stream_that_already_went_away_is_no_error(clock, caplog):
    pipewire = PipeWire(s1=("VacuumTube", FULL))
    reset = volumes(pipewire, clock)
    await reset.check(None, listing(pipewire))
    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert await reset.check(None, [*listing(pipewire), {"index": 9}]) == []
    assert caplog.messages == []


@pytest.mark.parametrize("busy", ["wake", "listening", "processing", "responding", "executing", "error"])
async def test_nothing_is_touched_while_assist_is_busy_then_everything_when_it_is_idle(clock, busy):
    pipewire = PipeWire(s1=("VacuumTube", LOW))
    reset = volumes(pipewire, clock)
    assert await reset.check(busy, listing(pipewire)) == []  # at start, but Assist is ducking
    pipewire.add(2, "Stremio TV", LOW)  # opened during the turn
    assert await reset.check(busy, listing(pipewire)) == []
    assert pipewire.calls == []
    assert sorted(await reset.check("idle", listing(pipewire))) == ["Stremio TV", "VacuumTube"]
    assert pipewire.level(1) == pipewire.level(2) == FULL


async def test_assist_going_back_to_idle_sets_every_stream_again(clock):
    pipewire = PipeWire(s1=("VacuumTube", FULL), s2=("Stremio TV", FULL))
    reset = volumes(pipewire, clock)
    await reset.check("idle", listing(pipewire))
    pipewire.streams[1][1] = [LOW, LOW]  # by hand before the turn: the trigger still applies
    assert await reset.check("listening", listing(pipewire)) == []
    pipewire.streams[2][1] = [LOW, LOW]  # ducked by Assist, and its restore went wrong
    assert await reset.check("responding", listing(pipewire)) == []
    assert pipewire.sets() == []
    assert await reset.check("idle", listing(pipewire)) == ["VacuumTube", "Stremio TV"]
    assert await reset.check("idle", listing(pipewire)) == []  # once per return to idle


async def test_assist_leaving_the_bus_mid_turn_counts_as_idle(clock):
    pipewire = PipeWire(s1=("VacuumTube", FULL))
    reset = volumes(pipewire, clock)
    await reset.check(None, listing(pipewire))
    assert await reset.check("listening", listing(pipewire)) == []
    pipewire.streams[1][1] = [LOW, LOW]
    assert await reset.check(None, listing(pipewire)) == ["VacuumTube"]


async def test_turned_off_it_never_runs_pactl(clock):
    pipewire = PipeWire(s1=("VacuumTube", LOW))
    reset = volumes(pipewire, clock, enabled=False)
    for assist in (None, "listening", "idle"):
        pipewire.add(len(pipewire.streams) + 1, "Stremio TV", LOW)
        assert await reset.check(assist, listing(pipewire)) == []
    assert pipewire.calls == [] and pipewire.level(1) == LOW


async def test_without_pactl_it_logs_once_and_runs_nothing(monkeypatch, clock, caplog):
    monkeypatch.setattr("bigscreen_bridge.app_volumes.shutil.which", lambda name: None)
    calls = []

    async def runner(*argv, env=None):
        calls.append(argv)

    reset = AppVolumes(runner=runner, clock=clock)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        for index in range(3):
            assert await reset.check(None, [{"index": index}]) == []
        assert await reset.check("listening", []) == []
        assert await reset.check("idle", []) == []
    assert calls == []
    assert caplog.messages == ["pactl is not installed: application volumes are left as they are"]
    assert caplog.records[0].levelno == logging.INFO


def test_pactl_is_found_on_the_path(monkeypatch):
    monkeypatch.setattr("bigscreen_bridge.app_volumes.shutil.which", lambda name: f"/usr/bin/{name}")
    assert AppVolumes().pactl == "/usr/bin/pactl"


@pytest.mark.parametrize("failure", ["list", "garbage"])
async def test_a_failing_listing_is_logged_once_and_tried_again_later(clock, caplog, failure):
    pipewire = PipeWire(s1=("VacuumTube", LOW))
    pipewire.fail.add(failure)
    reset = volumes(pipewire, clock)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert await reset.check(None, listing(pipewire)) == []  # PipeWire not up yet at boot
        clock.now += RETRY_SECONDS - 1
        assert await reset.check(None, listing(pipewire)) == []
        assert len(pipewire.calls) == 1  # not before the retry time
        clock.now += 1
        assert await reset.check(None, listing(pipewire)) == []
        assert len(pipewire.calls) == 2
        assert [r.levelno for r in caplog.records] == [logging.WARNING]
        assert caplog.messages[0].startswith("Could not read application volumes")
        pipewire.fail.clear()
        clock.now += RETRY_SECONDS
        assert await reset.check(None, listing(pipewire)) == ["VacuumTube"]
    assert pipewire.level(1) == FULL


async def test_a_failing_listing_waits_while_assist_is_busy(clock):
    pipewire = PipeWire(s1=("VacuumTube", LOW))
    pipewire.fail.add("list")
    reset = volumes(pipewire, clock)
    await reset.check(None, listing(pipewire))
    pipewire.fail.clear()
    clock.now += RETRY_SECONDS
    assert await reset.check("listening", listing(pipewire)) == []
    assert await reset.check("idle", listing(pipewire)) == ["VacuumTube"]


async def test_a_failing_set_skips_that_stream_logs_once_and_does_not_retry(clock, caplog):
    pipewire = PipeWire(s1=("VacuumTube", LOW), s2=("Stremio TV", LOW))
    pipewire.fail.add("set")
    reset = volumes(pipewire, clock)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert await reset.check(None, listing(pipewire)) == []
        assert pipewire.sets() == ["1", "2"]
        assert caplog.messages == ["Could not set an application volume: System operation failed"]
        pipewire.calls.clear()
        assert await reset.check(None, listing(pipewire)) == []
        assert pipewire.calls == []  # a stream that refuses is not chased
        pipewire.fail.clear()
        pipewire.add(3, "Flimmer", LOW)
        assert await reset.check(None, listing(pipewire)) == ["Flimmer"]
        pipewire.fail.add("set")
        pipewire.add(4, "Kodi", LOW)
        assert await reset.check(None, listing(pipewire)) == []
    # A new run of failures after a success is logged again.
    assert caplog.messages[-1] == "Could not set an application volume: System operation failed"
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 2


async def test_an_os_error_from_pactl_is_a_failure_like_any_other(clock, caplog):
    async def runner(*argv, env=None):
        raise FileNotFoundError(2, "No such file or directory")

    reset = AppVolumes(runner=runner, pactl="pactl", clock=clock)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        assert await reset.check(None, []) == []
    assert caplog.messages == ["Could not read application volumes: No such file or directory"]


# -- the bridge ------------------------------------------------------------------------------


async def test_without_the_module_the_bridge_does_nothing(bridge):
    b, _ = bridge
    assert await b.check_app_volumes() == []


async def test_the_bridge_passes_assist_s_state_and_its_stream_listing(bridge, clock):
    b, _ = bridge
    pipewire = PipeWire(s1=("VacuumTube", LOW))
    b.app_volumes = volumes(pipewire, clock)
    states = {"assist": "listening"}
    b.components = SimpleNamespace(state=lambda name: states.get(name), snapshot=dict)
    b.audio = SimpleNamespace(state={"streams": listing(pipewire)})
    assert await b.check_app_volumes() == []
    states["assist"] = "idle"
    assert await b.check_app_volumes() == ["VacuumTube"]


async def test_the_bridge_without_components_or_audio_counts_assist_as_idle(bridge, clock):
    b, _ = bridge
    pipewire = PipeWire(s1=("VacuumTube", LOW))
    b.app_volumes = volumes(pipewire, clock)
    assert await b.check_app_volumes() == ["VacuumTube"]


# -- the service -----------------------------------------------------------------------------


async def until(condition):
    for _ in range(500):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never happened")


@pytest.mark.parametrize("setting", [None, True, False])
async def test_the_service_sets_volumes_at_start_unless_turned_off(lifecycle, monkeypatch, setting):  # noqa: F811
    pipewire, made = PipeWire(s1=("VacuumTube", LOW)), []

    def app_volumes(enabled):
        made.append(volumes(pipewire, Clock(), enabled))
        return made[-1]

    monkeypatch.setattr(server, "AppVolumes", app_volumes)
    if setting is not None:
        config = json.loads(lifecycle.config.read_text())
        config["reset_app_volumes"] = setting
        lifecycle.config.write_text(json.dumps(config))
    task = asyncio.create_task(server.serve(lifecycle.config))
    await until_healthy(lifecycle.port)
    if setting is False:
        async with aiohttp.ClientSession(headers=AUTH) as session:
            ws = await session.ws_connect(f"http://127.0.0.1:{lifecycle.port}/ws")
            await ws.receive_json()  # the loop has run at least once by now
            await ws.close()
        await asyncio.sleep(0.1)
    else:
        await until(lambda: pipewire.level(1) == FULL)
    os.kill(os.getpid(), signal.SIGTERM)
    await asyncio.wait_for(task, 5)
    assert [reset.enabled for reset in made] == [setting is not False]
    assert pipewire.level(1) == (LOW if setting is False else FULL)
