import asyncio
from types import SimpleNamespace

import pytest
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.mpris import MprisRegistry
from bigscreen_bridge.sessions import SessionController


class Hook:
    def __init__(self, state="playing"):
        self.state = {
            "ready": True,
            "media": {"state": state, "content_id": "one"},
            "capabilities": ["play", "pause", "stop"],
        }
        self.calls = []

    async def refresh(self):
        pass

    async def control(self, request_id, command):
        await self.refresh()  # as the real one, which reads before it sends
        self.found = (self.state["media"]["state"], *[asyncio.get_running_loop().time()] * 2)
        self.calls.append(command)
        self.state["media"]["state"] = {"play": "playing", "pause": "paused", "stop": "idle"}[command]


class Registry:
    overflow = False

    def __init__(self, players=None):
        self.players = players or {}
        self.calls = []

    async def refresh(self):
        pass

    async def look(self, key):
        return self.players[key]["state"]

    async def control(self, key, command):
        self.calls.append((key, command))
        self.found = (self.players[key]["state"], *[asyncio.get_running_loop().time()] * 2)
        self.players[key]["state"] = {"play": "playing", "pause": "paused", "stop": "idle"}[command]
        return {"changed": True, "completion_confirmed": True}


def controller(hooks=None, players=None):
    bridge = SimpleNamespace(lock=asyncio.Lock(), **(hooks or {}))
    bridge.snapshot = lambda: {"active_app": "vacuumtube"}
    return SessionController(bridge, Registry(players))


@pytest.mark.asyncio
async def test_repeated_pause_preserves_receipts_and_never_toggles_manual_pause():
    youtube, flimmer = Hook(), Hook("paused")
    sessions = controller({"vacuumtube": youtube, "flimmer": flimmer})
    first = await sessions.execute("pause_all")
    assert first["completion_confirmed"]
    assert first["paused_by_bridge"] == ["app:vacuumtube"]
    await sessions.execute("pause_all")
    assert youtube.calls == ["pause"]
    await sessions.execute("resume_previously_paused")
    assert youtube.calls == ["pause", "play"]
    assert flimmer.calls == []
    assert sessions.receipts == {}


@pytest.mark.asyncio
async def test_native_hook_deduplicates_mpris_and_sendspin_is_not_group_controlled():
    youtube = Hook()
    players = {
        "mpris::1": {"id": "mpris::1", "app": "vacuumtube", "state": "playing", "available": True},
        "mpris::2": {
            "id": "mpris::2",
            "app": "couchside",
            "state": "playing",
            "available": True,
            "role": "music_assistant",
        },
    }
    sessions = controller({"vacuumtube": youtube}, players)
    result = await sessions.execute("pause_all")
    assert result["status"] == "failed"
    assert result["players"][1]["error"]["code"] == "music_assistant_required"
    assert youtube.calls == ["pause"]
    assert sessions.mpris.calls == []


@pytest.mark.asyncio
async def test_changed_content_disappearance_and_manual_command_revoke_pause_ownership():
    hook = Hook()
    sessions = controller({"vacuumtube": hook})
    await sessions.execute("pause_all")
    hook.state["media"]["content_id"] = "two"
    await sessions.execute("resume_previously_paused")
    assert hook.calls == ["pause"]
    hook.state["media"]["state"] = "playing"
    await sessions.execute("pause_all")
    sessions.invalidate_app("vacuumtube")
    await sessions.execute("resume_previously_paused")
    assert hook.calls == ["pause", "pause"]
    hook.state["media"]["state"] = "playing"
    await sessions.execute("pause_all")
    hook.state = None
    await sessions.execute("resume_previously_paused")
    assert not sessions.receipts


@pytest.mark.asyncio
async def test_observed_manual_transition_revokes_even_when_final_state_paused():
    hook = Hook()
    sessions = controller({"vacuumtube": hook})
    await sessions.execute("pause_all")
    sessions.transition("app:vacuumtube", "paused", "playing")
    sessions.transition("app:vacuumtube", "playing", "paused")
    await sessions.execute("resume_previously_paused")
    assert hook.calls == ["pause"]


@pytest.mark.asyncio
async def test_low_level_sendspin_mpris_guard():
    registry = MprisRegistry(None)
    registry.players["music"] = {"role": "music_assistant"}
    with pytest.raises(BridgeError, match="Music Assistant"):
        await registry.control("music", "pause")


@pytest.mark.asyncio
async def test_inventory_overflow_prevents_safe_power_confirmation():
    sessions = controller()
    sessions.mpris.overflow = True
    result = await sessions.execute("pause_all")
    assert not result["completion_confirmed"]
    assert not result["inventory_complete"]


async def test_an_mpris_player_without_a_native_hook_is_controlled_over_mpris():
    players = {"mpris::3": {"id": "mpris::3", "app": None, "state": "playing", "available": True}}
    sessions = controller(players=players)
    result = await sessions.execute("pause_all")
    assert sessions.mpris.calls == [("mpris::3", "pause")]
    assert result["status"] == "completed" and result["paused_by_bridge"] == ["mpris::3"]


async def test_a_player_already_in_the_wanted_state_is_left_alone():
    hook = Hook("paused")
    sessions = controller({"vacuumtube": hook})
    await sessions.refresh()
    result = await sessions._control(sessions.players["app:vacuumtube"], "pause")
    assert result == {"changed": False, "completion_confirmed": True, "state": "paused"}
    assert hook.calls == []


async def test_a_player_without_the_capability_is_reported_not_commanded():
    hook = Hook()
    hook.state["capabilities"] = ["stop"]
    sessions = controller({"vacuumtube": hook})
    result = await sessions.execute("pause_active")
    assert result["status"] == "failed" and hook.calls == []
    assert result["players"][0]["error"]["code"] == "unsupported"


async def test_an_app_that_never_confirms_fails_the_command(monkeypatch):
    from bigscreen_bridge import sessions as sessions_module

    hook = Hook()

    async def ignore(request_id, command):
        hook.calls.append(command)  # accepted, but the state never changes

    hook.control = ignore
    real_sleep = asyncio.sleep
    monkeypatch.setattr(sessions_module.asyncio, "sleep", lambda _: real_sleep(0))
    sessions = controller({"vacuumtube": hook})
    result = await sessions.execute("pause_all")
    assert hook.calls == ["pause"] and result["status"] == "failed"
    assert result["players"][0]["error"]["code"] == "state_not_confirmed"
    assert sessions.receipts == {}


async def test_unknown_global_command():
    with pytest.raises(BridgeError) as raised:
        await controller().execute("pause_everything")
    assert raised.value.code == "unsupported"


async def test_active_commands_without_an_active_app_touch_nothing():
    hook = Hook()
    sessions = controller({"vacuumtube": hook})
    sessions.bridge.snapshot = lambda: {"active_app": None}
    result = await sessions.execute("pause_active")
    assert result["players"] == [] and hook.calls == []
