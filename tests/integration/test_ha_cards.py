"""Cards, looked-up media and references, end to end: the integration's actions, the real bridge, a
stand-in Glance on a private session bus and a stand-in VacuumTube behind its socket."""

import asyncio
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from bigscreen_bridge import component_commands
from bigscreen_bridge.adapters import APPS
from bigscreen_bridge.components import Components
from bigscreen_bridge.sessions import SessionController
from bigscreen_bridge.vacuumtube import VacuumTubeHook
from component_peers import CARDS, bus, peers, private_bus, state_of, until  # noqa: F401  (fixtures)
from homeassistant.helpers import translation

cards = pytest.importorskip(
    "custom_components.bigscreen_bridge.cards", reason="this integration checkout has no cards"
)

from custom_components.bigscreen_bridge import services  # noqa: E402
from custom_components.bigscreen_bridge.client import BridgeClientError  # noqa: E402
from custom_components.bigscreen_bridge.const import DOMAIN  # noqa: E402

REF = "Ab3_-" + "x" * 17
WIDE = "\U0001f3ac"  # one character, two UTF-16 units, four bytes
FILM, SECOND = "M7lc1UVf-VE", "-_abcdefghi"


@pytest.fixture
async def tv(coordinator, bridge, bus, peers, monkeypatch):  # noqa: F811
    """The integration with its actions, set up for the bridge, which sees a Glance that shows cards."""
    hass, entry = coordinator.hass, coordinator.entry
    entry.title, entry.entry_id, entry.runtime_data = "Living room TV", "entry-1", coordinator
    entry.async_create_background_task = lambda hass, work, name: hass.async_create_background_task(
        work, name
    )
    hass.config_entries = SimpleNamespace(async_entries=lambda domain=None, **_: [entry])
    services.async_register(hass)

    async def english(hass, language, category, integrations):
        """The integration's own texts; Home Assistant's loader needs a config directory for them."""
        texts = json.loads((Path(cards.__file__).parent / "translations/en.json").read_text())[category]
        return translation.recursive_flatten(f"component.{DOMAIN}.{category}.", texts)

    monkeypatch.setattr(services, "async_get_translations", english)
    b, _ = bridge
    b.components = Components(bus)
    for hook in b.components.hooks.values():
        await hook.subscribe()
    glance = await peers("glance", state_of("glance", **CARDS))
    glance.replies["show"] = {"overlay_id": "ov-1"}
    await until(lambda: b.components.hooks["glance"].owner is not None)
    await announce(coordinator, b, glance)
    return SimpleNamespace(hass=hass, coordinator=coordinator, bridge=b, glance=glance)


async def announce(coordinator, b, glance, **changes):
    """Glance changes its state; the bridge reads it and Home Assistant hears of it."""
    glance.state.update(changes)
    await b.components.hooks["glance"].refresh()
    await b.notify()
    await until(lambda: (coordinator.data.get("components") or {}).get("glance") == glance.state)


async def ask(tv, action, **data):
    return await tv.hass.services.async_call(DOMAIN, action, data, blocking=True, return_response=True)


CARD = {
    "text": {"items": [{"text": "It is 29,032 feet high."}]},
    "key_value": {"items": [{"label": "Codec", "value": "Unknown", "unit": "bit"}]},
    "list": {
        "items": [{"label": "Älien", "detail": "1979", "ref": REF}],
        "actions": [{"label": "Play", "ref": REF}],
        "expires": 60,
        "page_size": 6,
    },
    "poster_grid": {
        "items": [{"label": WIDE, "detail": "1979", "image": "https://i.example:8443/a%20b.jpg?c=d#e"}]
    },
    "chart": {"items": [{"label": "Mon", "value": 3.0}, {"label": "Tue", "value": -2.5}], "unit": "°C"},
    "comparison": {"items": [{"label": "Year", "values": ["1979", ""]}], "columns": ["Alien", "Aliens"]},
    "steps": {"items": [{"text": "Boil the water.", "detail": "One litre"}], "summary": 'With "salt"'},
}


@pytest.mark.parametrize("layout", CARD)
async def test_show_card_from_home_assistant(tv, layout):
    card = {"layout": layout, "title": "Couchloom", **CARD[layout]}
    assert await ask(tv, "show_card", card=card, position="center") == {
        "status": "shown",
        "code": None,
        "overlay_id": "ov-1",
        "items": len(card["items"]),
        "pages": 1 if layout != "text" else len(card["items"]),
    }
    (request,) = tv.glance.requests
    assert request.pop("id")
    assert request == {
        "command": "show",
        "content": {"type": "card", "schema": 1, **card},
        "presentation": "passive",
        "position": "center",
        "duration": 30,
        "key": "couchloom",
    }


async def test_get_context_reports_interruptions(tv):
    b = tv.bridge

    async def nothing():
        pass

    b.sessions = SessionController(b, SimpleNamespace(players={}, overflow=False, refresh=nothing))
    await b.notify()
    await until(lambda: tv.coordinator.data.get("interruptions") == [])
    assert (await ask(tv, "get_context"))["audio"]["interruptions"] == []
    begun = await b.interruption_begin("assist", "assist_speech", resume=False)
    await until(lambda: tv.coordinator.data["interruptions"])
    answer = await ask(tv, "get_context")
    assert answer["status"] == "ok" and answer["tv"] == "Living room TV"
    assert answer["audio"]["interruptions"] == [
        {
            "id": begun["interruption_id"],
            "owner": "assist",
            "reason": "assist_speech",
            "players": [],
            "resume": False,
        }
    ]
    await b.interruption_end(begun["interruption_id"])
    await until(lambda: tv.coordinator.data["interruptions"] == [])


class VacuumTube:
    """VacuumTube behind its real socket: a search lists two videos, and a video plays."""

    def __init__(self):
        self.opened = []
        self.query = None
        self.media = {"state": "idle"}

    def answer(self, request):
        if request["command"] == "get_state":
            return {
                "protocol": 1,
                "ready": True,
                "content_types": ["video", "playlist", "search"],
                "capabilities": ["pause", *(["search_results"] if self.query else [])],
                "media": self.media,
            }
        if request["command"] == "list_results":
            rows = ((FILM, "First thoughts"), (SECOND, "Second thoughts"))
            videos = [{"video_id": video, "title": title, "channel": "A Channel"} for video, title in rows]
            return {"query": self.query, "results": videos}
        assert request["command"] == "open"
        kind, value = request["content_type"], request["content_id"]
        self.opened.append((kind, value))
        if kind == "search":
            self.query = value
        else:
            self.media = {"state": "playing", "video_id": value, "title": "Second thoughts"}
        return {"delivery": f"{kind}_selected"}

    async def serve(self, reader, writer):
        request = json.loads(await reader.readline())
        response = {"id": request["id"], "ok": True, "result": self.answer(request)}
        writer.write(json.dumps(response).encode() + b"\n")
        await writer.drain()
        writer.close()


@pytest.fixture
async def youtube(tv):
    """VacuumTube, on screen, with its state known to Home Assistant."""
    b, app = tv.bridge, VacuumTube()
    with tempfile.TemporaryDirectory(prefix="vt-", dir="/tmp") as directory:
        path = Path(directory) / "vacuumtube.sock"
        server = await asyncio.start_unix_server(app.serve, path=path)
        path.chmod(0o600)
        b.vacuumtube = VacuumTubeHook(socket_path=path)
        b.wm.windows = [{"id": "youtube", "desktop": APPS[3].flatpak, "active": True}]
        await b.vacuumtube.refresh()
        await b.notify()

        def known():
            entry = next(a for a in tv.coordinator.data["apps"] if a["id"] == "vacuumtube")
            return "youtube_search" in entry.get("content_types", [])

        await until(known)
        yield app
        server.close()
        await server.wait_closed()


async def test_youtube_lookup_and_play_reference(tv, youtube):
    found = await ask(tv, "lookup_media", kind="youtube", query="thoughts")
    assert (found["status"], found["code"], found["selectable"]) == ("selection_required", None, True)
    assert [(row["position"], row["title"], row["channel"]) for row in found["results"]] == [
        (1, "First thoughts", "A Channel"),
        (2, "Second thoughts", "A Channel"),
    ]
    assert FILM not in json.dumps(found) and SECOND not in json.dumps(found)  # references only
    assert youtube.opened == [("search", "thoughts")]
    ref = found["results"][1]["ref"]
    played = await ask(tv, "play_reference", ref=ref)
    assert played == {"status": "playing", "code": None, "title": "Second thoughts", "kind": "youtube"}
    assert youtube.opened == [("search", "thoughts"), ("video", SECOND)]
    again = await ask(tv, "play_reference", ref=ref)
    assert (again["status"], again["code"], again["clarify"]) == ("error", "used", True)
    assert len(youtube.opened) == 2


async def test_a_result_chosen_on_the_card_with_the_remote_plays_once(tv, youtube):
    found = await ask(tv, "lookup_media", kind="youtube", query="thoughts")
    shown = await ask(tv, "show_card", builtin="media_results", result_set=found["result_set"])
    assert (shown["status"], shown["items"]) == ("shown", 2)
    (request,) = tv.glance.requests
    assert request["presentation"] == "interactive"
    refs = [item["ref"] for item in request["content"]["items"]]
    assert refs == [row["ref"] for row in found["results"]]
    selection = {"overlay_id": shown["overlay_id"], "ref": refs[1]}
    for request_id in ("s-1", "s-1", "s-2"):  # a repeated request, and the same reference again
        payload = {"request_id": request_id, "command": "select", "arguments": selection}
        reply = json.loads(await tv.bridge.glance_request(json.dumps(payload)))
        assert reply == {"id": request_id, "ok": True, "result": {"delivered": True}}
    await until(lambda: len(youtube.opened) > 1)
    assert (await ask(tv, "play_reference", ref=refs[1]))["code"] == "used"
    assert youtube.opened == [("search", "thoughts"), ("video", SECOND)]


def content_of(card):
    return {"type": "card", "schema": 1, **card}


def largest_card():
    """A list card of exactly the most bytes, as the integration counts them."""
    items = [{"label": 'l"\\' + "l" * 117, "detail": "d" * 160} for _ in range(24)]
    card = {"layout": "list", "title": "Results", "summary": "s", "page_size": 6, "items": items}
    for item in items:
        # A wide character in place of a plain one is three bytes more.
        wide = min(160, (cards.LIMIT - cards.card_size(content_of(card))) // 3)
        item["detail"] = WIDE * wide + "d" * (160 - wide)
    card["summary"] += "s" * (cards.LIMIT - cards.card_size(content_of(card)))
    assert cards.card_size(content_of(card)) == cards.LIMIT == component_commands.CARD_LIMIT
    return card


async def refused(tv, content):
    """The code the bridge itself answers with, whatever the integration would have said."""
    with pytest.raises(BridgeClientError) as caught:
        await tv.coordinator.client.command("glance_show", content=content)
    return caught.value.code


async def test_a_card_at_the_byte_limit_is_judged_the_same(tv):
    card = largest_card()
    assert (await ask(tv, "show_card", card=card))["status"] == "shown"
    assert tv.glance.requests[0]["content"] == content_of(card)
    # As another client may spell the same numbers; the bridge does not count the spelling.
    spelled = content_of({**card, "schema": 1.0, "page_size": 6.0})
    await tv.coordinator.client.command("glance_show", content=spelled)
    assert len(tv.glance.requests) == 2
    over = {**card, "summary": card["summary"] + "s"}
    assert (await ask(tv, "show_card", card=over))["code"] == "card_too_large"
    assert await refused(tv, content_of(over)) == "invalid_request"
    assert len(tv.glance.requests) == 2


@pytest.mark.parametrize("value", [3, 3.0, -0.0, -2.5, 2**53 - 1, 2**53, 1e22, 1e308])
def test_both_measure_a_card_alike(value):
    for layout, card in CARD.items():
        content = content_of({"layout": layout, "title": 'A "b" \\ ü', **card, "number": value})
        assert cards.card_size(content) == component_commands.card_size(content)


async def test_a_glance_without_the_feature_gets_no_card_from_either(tv):
    await announce(tv.coordinator, tv.bridge, tv.glance, features=["overlay_events", "card_select"])
    card = {"layout": "text", "title": "Everest", **CARD["text"]}
    answer = await ask(tv, "show_card", card=card)
    assert (answer["status"], answer["code"]) == ("unavailable", "cards_unsupported")
    assert await refused(tv, content_of(card)) == "unsupported"
    assert tv.glance.requests == []
