"""Cameras resolved to sources the television can play, and requests made on the television."""

import base64
import json
import logging
import sys
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from component_peers import until
from custom_components.bigscreen_bridge import camera_sources
from custom_components.bigscreen_bridge.camera_sources import camera_objects, fill_sources, lifetime
from custom_components.bigscreen_bridge.config_flow import ConfigFlow, OptionsFlow
from homeassistant.exceptions import HomeAssistantError

TV_URL = "http://ha.example:8123"
HLS = "/api/hls/stream-token/master_playlist.m3u8"
CONTENT_USER = "content-user-refresh-token"


@pytest.fixture
def cameras(coordinator, monkeypatch):
    """Two cameras, one with a stream; signing as the content user; a television address."""
    hass = coordinator.hass
    hass.data["http.auth"] = CONTENT_USER
    hass.config.internal_url = TV_URL + "/"
    hass.states.async_set("camera.front_door", "streaming")
    hass.states.async_set("camera.garage", "idle")
    requested = []

    async def request_stream(hass_, entity_id, fmt):
        requested.append((entity_id, fmt))
        if entity_id != "camera.front_door":
            raise HomeAssistantError("Camera does not support stream")
        return HLS

    # The camera component needs numpy, which the test environment does not have; the stand-in has
    # the signature of homeassistant.components.camera.async_request_stream in 2026.11.
    monkeypatch.setitem(
        sys.modules, "homeassistant.components.camera", SimpleNamespace(async_request_stream=request_stream)
    )
    return coordinator, requested


def claims(url):
    token = parse_qs(urlsplit(url).query)["authSig"][0]
    payload = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


async def sources(coordinator, entity="camera.front_door", duration=30):
    arguments = {"content": {"type": "camera", "entity": entity}, "duration": duration}
    filled, used = await fill_sources(coordinator.hass, coordinator.entry, "glance_show", arguments)
    assert used == {entity}
    return filled["content"]["sources"]


async def test_sources_are_ordered_hls_mjpeg_snapshot(cameras):
    coordinator, requested = cameras
    found = await sources(coordinator)
    assert [source["kind"] for source in found] == ["hls", "mjpeg", "snapshot"]
    assert all(source["url"].startswith(TV_URL + "/api/") for source in found)
    assert found[0]["url"] == TV_URL + HLS  # its token is in the path; it is not signed
    assert urlsplit(found[1]["url"]).path == "/api/camera_proxy_stream/camera.front_door"
    assert urlsplit(found[2]["url"]).path == "/api/camera_proxy/camera.front_door"
    assert all("authSig" in source["url"] for source in found[1:])
    assert requested == [("camera.front_door", "hls")]


async def test_a_camera_without_a_stream_has_two_sources(cameras):
    coordinator, _ = cameras
    assert [source["kind"] for source in await sources(coordinator, "camera.garage")] == ["mjpeg", "snapshot"]


async def test_a_stream_that_does_not_start_in_time_is_left_out(cameras, monkeypatch):
    coordinator, _ = cameras

    async def slow(hass, entity_id, fmt):
        raise TimeoutError

    monkeypatch.setattr(sys.modules["homeassistant.components.camera"], "async_request_stream", slow)
    assert [source["kind"] for source in await sources(coordinator)] == ["mjpeg", "snapshot"]


@pytest.mark.parametrize("duration,seconds", [(30, 90), (0, 3600), (3600, 3600), (None, 3600), (12.5, 72.5)])
async def test_the_signature_expires_with_the_overlay(cameras, duration, seconds):
    coordinator, _ = cameras
    signed = claims((await sources(coordinator, duration=duration))[1]["url"])
    assert signed["exp"] - signed["iat"] == int(seconds)
    assert lifetime(duration) == timedelta(seconds=seconds)
    assert lifetime(True) == timedelta(seconds=3600)


async def test_the_signature_is_the_content_users(cameras):
    coordinator, _ = cameras
    for source in (await sources(coordinator))[1:]:
        assert claims(source["url"])["iss"] == CONTENT_USER


async def test_the_television_url_option_wins_and_trailing_slashes_are_removed(cameras):
    coordinator, _ = cameras
    coordinator.entry.options = {"television_url": "https://tv-reach.example:8443//"}
    assert all(s["url"].startswith("https://tv-reach.example:8443/api/") for s in await sources(coordinator))


async def test_without_any_url_the_action_fails_with_a_translated_error(cameras):
    coordinator, _ = cameras
    coordinator.hass.config.internal_url = None
    with pytest.raises(HomeAssistantError) as caught:
        await sources(coordinator)
    assert caught.value.translation_key == "no_television_url"
    assert caught.value.translation_domain == "bigscreen_bridge"


async def test_an_unknown_camera_is_a_translated_error(cameras):
    coordinator, _ = cameras
    with pytest.raises(HomeAssistantError) as caught:
        await sources(coordinator, "camera.attic")
    assert caught.value.translation_key == "camera_not_found"
    assert caught.value.translation_placeholders == {"entity_id": "camera.attic"}


async def test_fill_sources_handles_content_experience_and_grid(cameras):
    coordinator, _ = cameras
    hass, entry = coordinator.hass, coordinator.entry
    given = {"experience": "camera", "params": {"entity": "camera.front_door", "title": "Door"}}
    filled, used = await fill_sources(hass, entry, "glance_open", given)
    assert used == {"camera.front_door"} and len(filled["params"]["sources"]) == 3
    assert "sources" not in given["params"]  # the caller's arguments are not changed
    grid = {"cameras": [{"entity": e} for e in ("camera.front_door", "camera.garage", "camera.garage")]}
    filled, used = await fill_sources(hass, entry, "glance_open", {"experience": "cameras", "params": grid})
    assert used == {"camera.front_door", "camera.garage"}
    assert [len(item["sources"]) for item in filled["params"]["cameras"]] == [3, 2, 2]
    params = {"entity": "camera.garage"}
    nested = {"content": {"type": "experience", "experience": "camera", "params": params}}
    filled, used = await fill_sources(hass, entry, "glance_show", nested)
    assert used == {"camera.garage"} and filled["content"]["params"]["sources"]
    note = {"content": {"type": "notification", "title": "Washer"}}
    assert await fill_sources(hass, entry, "glance_show", note) == (note, set())
    given_sources = [{"kind": "hls", "url": "x"}]
    ready = {"content": {"type": "camera", "entity": "camera.garage", "sources": given_sources}}
    assert await fill_sources(hass, entry, "glance_show", ready) == (ready, set())
    assert await fill_sources(hass, entry, "glance_dismiss", {}) == ({}, set())
    assert camera_objects("glance_open", {"experience": "cameras", "params": ["camera.a"]}) == []
    assert camera_objects("glance_open", {"experience": "tv-controls"}) == []
    assert camera_objects("glance_show", {"content": "camera.a"}) == []


def glance_request(command="show", entity="camera.front_door", **arguments):
    if command == "show":
        arguments = {"content": {"type": "camera", "entity": entity}, **arguments}
    else:
        arguments = {"experience": "camera", "params": {"entity": entity}, **arguments}
    return {
        "type": "event",
        "event": "glance_request",
        "at": 1.0,
        "data": {"request_id": "req-1", "command": command, "arguments": arguments},
    }


def record(b):
    sent = []

    async def execute(request):
        sent.append(request)
        return {"overlay_id": None}

    b.execute = execute
    return sent


async def test_a_request_from_the_television_is_answered_with_a_command(cameras, bridge):
    coordinator, _ = cameras
    b, _ = bridge
    sent = record(b)
    coordinator.sent_cameras.add("camera.front_door")
    await b.broadcast(glance_request(duration=0))
    await until(lambda: sent)
    assert sent[0]["command"] == "glance_show" and sent[0]["duration"] == 0
    assert [s["kind"] for s in sent[0]["content"]["sources"]] == ["hls", "mjpeg", "snapshot"]
    await b.broadcast(glance_request("open"))
    await until(lambda: len(sent) == 2)
    assert sent[1]["command"] == "glance_open" and len(sent[1]["params"]["sources"]) == 3


async def test_a_request_for_a_camera_that_was_not_allowed_is_refused(cameras, bridge, caplog):
    coordinator, _ = cameras
    b, _ = bridge
    sent = record(b)
    coordinator.sent_cameras.add("camera.garage")
    with caplog.at_level(logging.DEBUG, "custom_components.bigscreen_bridge"):
        await b.broadcast(glance_request())
        await until(lambda: "Refused a camera request" in caplog.text)
    assert sent == []
    refusals = [r for r in caplog.records if "Refused" in r.getMessage()]
    assert len(refusals) == 1 and refusals[0].levelno == logging.WARNING
    assert "camera.front_door" not in caplog.text


async def test_malformed_requests_are_ignored(cameras, bridge):
    coordinator, _ = cameras
    b, _ = bridge
    sent = record(b)
    coordinator.sent_cameras.add("camera.front_door")
    for data in (
        {"command": "dismiss", "arguments": {}},
        {"command": "show", "arguments": ["camera.front_door"]},
        {"command": "show", "arguments": {"content": {"type": "image", "url": "https://x.example/"}}},
    ):
        await coordinator._glance_request(data)
    assert sent == []


async def test_a_listed_camera_is_allowed_without_having_been_sent(cameras, bridge):
    coordinator, _ = cameras
    b, _ = bridge
    sent = record(b)
    coordinator.entry.options = {"television_cameras": ["camera.garage"]}
    await b.broadcast(glance_request(entity="camera.garage"))
    await until(lambda: sent)
    assert sent[0]["content"]["entity"] == "camera.garage"


async def test_a_request_that_cannot_be_answered_is_logged_by_class(cameras, caplog):
    coordinator, _ = cameras
    coordinator.sent_cameras.add("camera.attic")  # sent once, removed since
    with caplog.at_level(logging.WARNING):
        await coordinator._glance_request(glance_request(entity="camera.attic")["data"])
    assert "Could not answer a camera request from the television: HomeAssistantError" in caplog.text


def options_flow(options):
    entry = SimpleNamespace(options=options)
    flow = OptionsFlow()
    flow.handler = "entry-1"
    flow.hass = SimpleNamespace(config_entries=SimpleNamespace(async_get_known_entry=lambda _: entry))
    flow.async_show_form = Mock(side_effect=lambda **kwargs: kwargs)
    flow.async_create_entry = Mock(side_effect=lambda **kwargs: kwargs)
    return flow


async def test_options_flow_stores_and_validates_the_url():
    assert isinstance(ConfigFlow.async_get_options_flow(SimpleNamespace()), OptionsFlow)
    flow = options_flow({"television_url": "http://old.example:8123", "television_cameras": ["camera.a"]})
    form = await flow.async_step_init()
    assert form["step_id"] == "init" and form["errors"] == {}
    defaults = {str(key): key for key in form["data_schema"].schema}
    assert defaults["television_url"].description == {"suggested_value": "http://old.example:8123"}
    assert defaults["television_cameras"].default() == ["camera.a"]
    for bad in ("http://ha.example:8123/lovelace", "http://user:pw@ha.example", "ftp://ha.example"):
        result = await flow.async_step_init({"television_url": bad})
        assert result["errors"] == {"television_url": "invalid_url"}
    done = await flow.async_step_init(
        {"television_url": " http://ha.example:8123/ ", "television_cameras": ["camera.b"]}
    )
    assert done["data"] == {"television_url": "http://ha.example:8123", "television_cameras": ["camera.b"]}
    assert (await flow.async_step_init({}))["data"] == {"television_cameras": []}


async def test_diagnostics_redact_the_new_options(coordinator):
    from custom_components.bigscreen_bridge.diagnostics import async_get_config_entry_diagnostics

    coordinator.entry.runtime_data = coordinator
    options = {"television_url": "http://ha.example:8123", "television_cameras": ["camera.a"]}
    coordinator.entry.options = options
    report = await async_get_config_entry_diagnostics(coordinator.hass, coordinator.entry)
    assert report["options"] == {"television_url": "**REDACTED**", "television_cameras": "**REDACTED**"}
    assert "ha.example" not in str(report) and "camera.a" not in str(report)


def test_the_module_needs_no_camera_component_to_load():
    assert "homeassistant.components.camera" not in camera_sources.__dict__
