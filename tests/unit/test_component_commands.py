"""The trust boundary in front of Glance, Ambient and Assist: pure checks, no bus."""

import copy

import pytest
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.component_commands import COMMANDS, refused_origin, validate, validate_request
from component_peers import state_of

STATES = {name: state_of(name) for name in ("glance", "ambient", "assist", "cast")}
URL = "https://ha.example:8123/api/camera_proxy_stream/camera.front_door?authSig=x"
SOURCES = [
    {"kind": "hls", "url": "https://ha.example:8123/api/hls/t/master_playlist.m3u8"},
    {"kind": "mjpeg", "url": URL},
    {"kind": "snapshot", "url": "http://ha.example/api/camera_proxy/camera.front_door"},
]
CAMERA = {"entity": "camera.front_door", "title": "Front door", "sources": SOURCES, "snapshot_interval": 5}
SHOW_OPTIONS = {
    "presentation": "interactive",
    "position": "bottom_left",
    "width": 0.5,
    "aspect": "4:3",
    "margin": 24,
    "radius": 12.5,
    "opacity": 0.9,
    "duration": 3600,
    "priority": 100,
    "muted": False,
    "pause_media": True,
    "expandable": False,
    "animation": "slide",
    "key": "door.bell-1",
}


def show(content, **options):
    return {"content": content, **options}


def sensor(**item):
    return show({"type": "sensor", "title": "x", "items": [item]})


def camera(**changes):
    return {**copy.deepcopy(CAMERA), **changes}


def run(command, arguments, state=None):
    component = COMMANDS[command][0]
    request = {"id": "r1", "command": command, **arguments}
    return validate(command, request, state or STATES[component])


def code(call, *args):
    with pytest.raises(BridgeError) as caught:
        call(*args)
    return caught.value.code


def test_every_bridge_command_maps_to_its_component():
    assert COMMANDS == {
        "glance_show": ("glance", "show"),
        "glance_open": ("glance", "open"),
        "glance_expand": ("glance", "expand"),
        "glance_minimize": ("glance", "minimize"),
        "glance_dismiss": ("glance", "dismiss"),
        "glance_toggle": ("glance", "toggle"),
        "ambient_start": ("ambient", "start"),
        "ambient_stop": ("ambient", "stop"),
        "ambient_next": ("ambient", "next"),
        "ambient_configure": ("ambient", "configure"),
        "assist_activate": ("assist", "activate"),
        "assist_toggle": ("assist", "toggle"),
        "assist_finish": ("assist", "finish"),
        "assist_cancel": ("assist", "cancel"),
        "assist_set_wake_word": ("assist", "set_wake_word"),
        "assist_set_muted": ("assist", "set_muted"),
        "cast_send": ("cast", "send"),
        "cast_enqueue": ("cast", "enqueue"),
        "cast_stop": ("cast", "stop"),
        "cast_control": ("cast", "control"),
    }


VALID = [
    ("glance_show", show({"type": "camera", **CAMERA}, **SHOW_OPTIONS)),
    ("glance_show", show({"type": "camera", "entity": "camera.a", "sources": SOURCES[2:]})),
    ("glance_show", show({"type": "image", "url": "https://images.example/a.jpg", "title": "A"})),
    ("glance_show", show({"type": "video", "url": "http://media.example:8080/clip.mp4"})),
    (
        "glance_show",
        show({"type": "notification", "title": "Washer", "message": "m" * 500, "icon": "appliance-wash"}),
    ),
    ("glance_show", show({"type": "notification", "title": "t" * 200})),
    (
        "glance_show",
        show(
            {
                "type": "sensor",
                "title": "Climate",
                "items": [
                    {"label": "Inside", "value": 21.5, "unit": "°C"},
                    {"label": "Door", "value": "open"},
                    *({"label": f"n{i}", "value": i} for i in range(6)),
                ],
            }
        ),
    ),
    ("glance_show", show({"type": "experience", "experience": "tv-controls"})),
    ("glance_show", show({"type": "experience", "experience": "camera", "params": camera()})),
    ("glance_show", show({"type": "notification", "title": "Low"}, width=0.1, opacity=0.2, priority=0)),
    ("glance_open", {"experience": "camera", "params": camera(), "presentation": "fullscreen"}),
    ("glance_open", {"experience": "cameras", "params": {"cameras": [camera(), camera()]}}),
    ("glance_open", {"experience": "cameras", "params": {"cameras": [camera()] * 6}, "pause_media": True}),
    ("glance_open", {"experience": "tv-controls", "presentation": "interactive"}),
    ("glance_open", {"experience": "tv-controls", "params": {}}),
    ("glance_open", {"experience": "image", "params": {"url": "https://i.example/x.png", "title": "X"}}),
    ("glance_open", {"experience": "video", "params": {"url": "https://v.example/x.mp4"}}),
    ("glance_open", {"experience": "dashboard", "params": {"url": "http://ha.example:8123/lovelace/0"}}),
    ("glance_expand", {"overlay_id": "ov:1"}),
    ("glance_expand", {}),
    ("glance_minimize", {"overlay_id": "a" * 128}),
    ("glance_dismiss", {"overlay_id": "ov-1", "all": True}),
    ("glance_toggle", {}),
    ("ambient_start", {"reason": "doorbell_off"}),
    ("ambient_start", {}),
    ("ambient_stop", {}),
    ("ambient_next", {}),
    (
        "ambient_configure",
        {
            "enabled": True,
            "source": "immich",
            "collection": "album:1",
            "style": "crossfade",
            "interval": 3600,
            "show_clock": False,
            "show_date": True,
            "show_music": False,
            "idle_timeout": 30,
            "albums": [f"a{i}" for i in range(50)],
            "people": ["p1"],
            "people_match": "all",
            "favorites": True,
            "tags": [],
            "taken_after": "2020-01-31",
            "taken_before": "2024-02-29",
            "media": "both",
            "motion": "reduced",
            "cache_limit_mb": 64,
            "paused_video_timeout": 0,
            "expose_photo_details": False,
            "overscan": 10,
            "burn_in_protection": "strong",
            "clock_position": "bottom_left",
            "text_color": "dim",
            "relocate_minutes": 60,
            "min_resolution": "4k",
        },
    ),
    ("ambient_configure", {}),
    ("ambient_configure", {"taken_after": None, "taken_before": None}),  # no limit
    ("ambient_configure", {"relocate_minutes": 1, "overscan": 0}),
    *(("ambient_configure", {"burn_in_protection": level}) for level in ("off", "standard", "strong")),
    *(
        ("ambient_configure", {"clock_position": place})
        for place in (
            "moving",
            "top_left",
            "top",
            "top_right",
            "right",
            "bottom_right",
            "bottom",
            "bottom_left",
            "left",
        )
    ),
    *(("ambient_configure", {"text_color": color}) for color in ("white", "shifting", "dim")),
    *(("ambient_configure", {"min_resolution": size}) for size in ("any", "hd", "4k", "screen")),
    *(
        ("ambient_configure", {"style": style})
        for style in ("kenburns", "pan", "crossfade", "still", "panorama")
    ),
    *(("ambient_configure", {"picture_shape": shape}) for shape in ("any", "panorama")),
    *(("ambient_configure", {"scenery": scenery}) for scenery in ("photos", "motion")),
    ("assist_activate", {"source": "home_assistant"}),
    ("assist_activate", {}),
    ("assist_activate", {"source": "home_assistant", "mode": "hold"}),
    ("assist_activate", {"mode": "listen"}),
    ("assist_toggle", {}),
    ("assist_toggle", {"source": "home_assistant"}),
    ("assist_finish", {}),
    ("assist_cancel", {}),
    ("assist_set_wake_word", {"enabled": True, "mode": "home_assistant"}),
    ("assist_set_wake_word", {"enabled": False, "mode": "off"}),
    ("assist_set_muted", {"muted": True}),
    ("cast_send", {"url": "https://www.youtube.com/watch?v=x&t=734"}),
    ("cast_send", {"url": "https://youtu.be/x", "action": "play_now", "start_time": 734}),
    ("cast_send", {"url": "http://media.example/a.mp4", "action": "ask", "start_time": 0.5}),
    ("cast_enqueue", {"url": "https://music.youtube.com/watch?v=x"}),
    ("cast_stop", {}),
    ("cast_control", {"action": "pause"}),
]


@pytest.mark.parametrize("command,arguments", VALID)
def test_valid_requests_pass_unchanged(command, arguments):
    given = copy.deepcopy(arguments)
    assert run(command, arguments) == given
    assert arguments == given


INVALID = [
    ("glance_show", show({"type": "notification", "title": "x"}, colour="red")),
    ("glance_show", {"presentation": "passive"}),
    ("glance_show", show({"type": "notification", "title": "x"}, width=0.09)),
    ("glance_show", show({"type": "notification", "title": "x"}, width=1.01)),
    ("glance_show", show({"type": "notification", "title": "x"}, duration=3601)),
    ("glance_show", show({"type": "notification", "title": "x"}, duration=float("nan"))),
    ("glance_show", show({"type": "notification", "title": "x"}, priority=50.5)),
    ("glance_show", show({"type": "notification", "title": "x"}, priority=True)),
    ("glance_show", show({"type": "notification", "title": "x"}, muted=1)),
    ("glance_show", show({"type": "notification", "title": "x"}, key="Door")),
    ("glance_show", show({"type": "notification", "title": "x"}, key="k" * 65)),
    ("glance_show", show({"type": "notification", "title": "x"}, position="middle")),
    ("glance_show", show({"type": "notification", "title": "x"}, position=["center"])),
    ("glance_show", show("camera")),
    ("glance_show", show({"type": "camera", "entity": "camera.a"})),
    ("glance_show", show({"type": "camera", "entity": "camera.a", "sources": []})),
    ("glance_show", show({"type": "camera", "entity": "camera.a", "sources": SOURCES * 3})),
    ("glance_show", show(camera(type="camera", sources=[{"kind": "rtsp", "url": URL}]))),
    ("glance_show", show({"type": "camera", "entity": "camera.a", "sources": [{"kind": "hls"}]})),
    ("glance_show", show(camera(type="camera", sources=[{"kind": "hls", "url": "file:///etc/passwd"}]))),
    ("glance_show", show(camera(type="camera", sources=[{"kind": "hls", "url": "http://user:pw@host/"}]))),
    ("glance_show", show(camera(type="camera", sources=[{"kind": "hls", "url": "http://@host/"}]))),
    ("glance_show", show(camera(type="camera", sources=[{"kind": "hls", "url": "http:///path"}]))),
    ("glance_show", show(camera(type="camera", sources=[{"kind": "hls", "url": "http://h:99999/"}]))),
    ("glance_show", show(camera(type="camera", sources=[{"kind": "hls", "url": "http://h/" + "a" * 2040}]))),
    ("glance_show", show(camera(type="camera", sources=[{"kind": "hls", "url": "http://h/\n"}]))),
    ("glance_show", show(camera(type="camera", entity="light.porch"))),
    ("glance_show", show(camera(type="camera", entity="camera.Front"))),
    ("glance_show", show(camera(type="camera", snapshot_interval=0))),
    ("glance_show", show(camera(type="camera", title=""))),
    ("glance_show", show(camera(type="camera", title="t" * 201))),
    ("glance_show", show({"type": "notification", "title": "x", "message": "m" * 501})),
    ("glance_show", show({"type": "notification", "title": "x", "message": ""})),
    ("glance_show", show({"type": "notification", "title": "t" * 201, "message": "m"})),
    ("glance_show", show({"type": "notification", "title": "x", "message": "line\nbreak"})),
    ("glance_show", show({"type": "notification", "title": "x", "icon": "../icon"})),
    ("glance_show", show({"type": "notification"})),
    ("glance_show", show({"type": "sensor", "title": "x", "items": []})),
    ("glance_show", show({"type": "sensor", "title": "x", "items": [{"label": "a", "value": 1}] * 9})),
    ("glance_show", sensor(label="a", value=True)),
    ("glance_show", sensor(label="a", value=float("inf"))),
    ("glance_show", sensor(label="a", value="v" * 65)),
    ("glance_show", sensor(label="a" * 65, value=1)),
    ("glance_show", sensor(label="a", value=1, unit="")),
    ("glance_show", show({"type": "html", "url": "https://x.example/"})),
    ("glance_show", show({"type": ["camera"]})),
    ("glance_show", show({"type": "image", "url": "https://x.example/", "caption": "c"})),
    ("glance_show", show({"type": "experience", "experience": "camera"})),
    ("glance_open", {"experience": "cameras", "params": {"cameras": [camera()]}}),
    ("glance_open", {"experience": "cameras", "params": {"cameras": [camera()] * 7}}),
    ("glance_open", {"experience": "cameras", "params": camera()}),
    ("glance_open", {"experience": "camera"}),
    ("glance_open", {"experience": "camera", "params": None}),
    ("glance_open", {"experience": "tv-controls", "params": None}),
    ("glance_open", {"experience": "tv-controls", "params": {"x": 1}}),
    ("glance_open", {"experience": "dashboard", "params": {"url": "ftp://x.example/"}}),
    ("glance_open", {"experience": "camera", "params": camera(), "presentation": "huge"}),
    ("glance_open", {"experience": "bad id!"}),
    ("glance_open", {"params": {}}),
    ("glance_expand", {"overlay_id": ""}),
    ("glance_dismiss", {"all": 1}),
    ("glance_toggle", {"overlay_id": "x"}),
    ("ambient_start", {"reason": "Doorbell"}),
    ("ambient_stop", {"reason": "x"}),
    ("ambient_configure", {"interval": 4}),
    ("ambient_configure", {"interval": 30.0}),
    ("ambient_configure", {"idle_timeout": 29}),
    ("ambient_configure", {"albums": [f"a{i}" for i in range(51)]}),
    ("ambient_configure", {"albums": "a1"}),
    ("ambient_configure", {"people": ["p"] * 21}),
    ("ambient_configure", {"taken_after": "yesterday"}),
    ("ambient_configure", {"taken_after": "2023-02-29"}),
    ("ambient_configure", {"people_match": "some"}),
    ("ambient_configure", {"style": "zoom"}),
    ("ambient_configure", {"immich_url": "http://immich.local"}),
    ("ambient_configure", {"overscan": 2.5}),
    ("ambient_configure", {"cache_limit_mb": 64.5}),
    ("ambient_configure", {"paused_video_timeout": 0.5}),
    ("ambient_configure", {"burn_in_protection": "high"}),
    ("ambient_configure", {"burn_in_protection": None}),
    ("ambient_configure", {"clock_position": "center"}),
    ("ambient_configure", {"text_color": "black"}),
    ("ambient_configure", {"relocate_minutes": 0}),
    ("ambient_configure", {"relocate_minutes": 61}),
    ("ambient_configure", {"relocate_minutes": 5.5}),
    ("ambient_configure", {"relocate_minutes": True}),
    ("ambient_configure", {"min_resolution": "8k"}),
    ("ambient_configure", {"picture_shape": "square"}),
    ("ambient_configure", {"picture_shape": None}),
    ("ambient_configure", {"scenery": "video"}),
    ("ambient_configure", {"scenery": "Motion"}),
    ("ambient_configure", {"scenery": None}),
    ("ambient_configure", {"scenery": True}),
    ("ambient_configure", {"scene": "shore-1"}),  # chosen on the television only
    ("ambient_configure", {"music_players": ["mpd"]}),  # settable only on the television
    ("ambient_configure", {"idle_source": "input_only"}),
    ("assist_activate", {"source": "doorbell"}),
    ("assist_activate", {"mode": "press"}),
    ("assist_activate", {"mode": True}),
    ("assist_toggle", {"mode": "hold"}),
    ("assist_toggle", {"source": "doorbell"}),
    ("assist_finish", {"source": "remote"}),
    ("assist_cancel", {"now": True}),
    ("assist_set_wake_word", {"mode": "local"}),
    ("assist_set_wake_word", {"enabled": True, "mode": "off"}),
    ("assist_set_wake_word", {"enabled": "yes"}),
    ("assist_set_muted", {"muted": "yes"}),
    ("assist_set_muted", {}),
    ("cast_send", {}),
    ("cast_send", {"url": "file:///etc/passwd"}),
    ("cast_send", {"url": "https://user:pw@example.com/"}),
    ("cast_send", {"url": "https://youtu.be/x", "action": "queue"}),
    ("cast_send", {"url": "https://youtu.be/x", "start_time": -1}),
    ("cast_send", {"url": "https://youtu.be/x", "start_time": True}),
    ("cast_send", {"url": "https://youtu.be/x", "player": "browser"}),
    ("cast_enqueue", {"url": "https://youtu.be/x", "action": "play_now"}),
    ("cast_stop", {"item_id": "i1"}),
    ("cast_control", {"action": "seek"}),
    ("cast_control", {}),
]


@pytest.mark.parametrize("command,arguments", INVALID)
def test_invalid_requests_are_refused(command, arguments):
    assert code(run, command, arguments) == "invalid_request"


def test_prepare_is_not_a_bridge_command():
    """It opens the microphone ahead of a remote's button press; nothing on the network needs it."""
    assert not any(target == "prepare" for _, target in COMMANDS.values())


def test_an_assist_from_before_push_to_talk_gets_no_mode_and_no_toggle():
    older = state_of("assist", capabilities=["activate", "cancel", "set_wake_word", "set_muted", "get_state"])
    assert run("assist_activate", {"source": "home_assistant"}, older) == {"source": "home_assistant"}
    assert code(run, "assist_activate", {"mode": "hold"}, older) == "unsupported"
    assert code(run, "assist_activate", {"mode": "listen"}, older) == "unsupported"
    assert code(run, "assist_toggle", {}, older) == "unsupported"
    assert code(run, "assist_finish", {}, older) == "unsupported"


def test_a_command_the_component_does_not_list_is_unsupported():
    glance = state_of("glance", capabilities=["dismiss", "get_state"])
    assert code(run, "glance_show", show({"type": "notification", "title": "x"}), glance) == "unsupported"
    assert code(run, "glance_show", {}, state_of("glance", capabilities=None)) == "unsupported"
    assert run("glance_dismiss", {}, glance) == {}


def test_an_unknown_experience_is_not_found():
    assert code(run, "glance_open", {"experience": "weather"}) == "not_found"
    broken = state_of("glance", experiences="camera")
    assert code(run, "glance_open", {"experience": "camera", "params": camera()}, broken) == "not_found"
    odd = state_of("glance", experiences=["camera", {"id": "image"}])
    assert code(run, "glance_open", {"experience": "camera", "params": camera()}, odd) == "not_found"


def test_an_experience_without_a_validator_is_unsupported():
    glance = state_of("glance")
    glance["experiences"].append({"id": "weather", "presentations": ["fullscreen"], "params": []})
    assert code(run, "glance_open", {"experience": "weather"}, glance) == "unsupported"
    nested = show({"type": "experience", "experience": "weather"})
    assert code(run, "glance_show", nested, glance) == "unsupported"


def request(**changes):
    data = {
        "request_id": "req-1",
        "command": "show",
        "arguments": {"content": {"type": "camera", "entity": "camera.front_door"}, "duration": 0},
    }
    data.update(changes)
    return data


def test_requests_from_the_television_carry_an_entity_and_no_sources():
    glance = STATES["glance"]
    assert validate_request(request(), glance) == request()
    camera_only = {"entity": "camera.front_door", "title": "Door"}
    opened = request(command="open", arguments={"experience": "camera", "params": camera_only})
    assert validate_request(opened, glance) == opened
    grid = {"cameras": [{"entity": "camera.a"}, {"entity": "camera.b"}]}
    opened = request(command="open", arguments={"experience": "cameras", "params": grid})
    assert validate_request(opened, glance) == opened
    refused = [
        request(arguments={"content": {"type": "camera", "entity": "camera.a", "sources": SOURCES}}),
        request(arguments={"content": {"type": "image", "url": "https://x.example/a.png"}}),
        request(arguments={"content": {"type": "experience", "experience": "camera"}}),
        request(command="open", arguments={"experience": "camera", "params": camera()}),
        request(command="open", arguments={"experience": "tv-controls"}),
        request(command="dismiss", arguments={}),
        request(request_id="r" * 129),
        request(request_id=""),
        request(arguments=["camera.a"]),
        request(origin="glance"),
        ["not", "an", "object"],
    ]
    missing = request()
    del missing["request_id"]
    for data in [*refused, missing]:
        assert code(validate_request, data, glance) == "invalid_request", data
    no_open = state_of("glance", capabilities=["show"])
    assert code(validate_request, request(command="open", arguments={}), no_open) == "unsupported"


@pytest.mark.parametrize(
    "error,origin",
    [
        ({"code": "untrusted", "origin": "http://ha.lan:8123"}, "http://ha.lan:8123"),
        ({"code": "untrusted", "origin": "https://192.0.2.10:443"}, "https://192.0.2.10:443"),
        ({"code": "untrusted", "origin": "http://[fd00::1]:8123"}, "http://[fd00::1]:8123"),
        ({"code": "untrusted", "origin": "http://HA.lan:8123"}, None),  # Glance writes it lower case
        ({"code": "untrusted", "origin": "http://ha.lan"}, None),  # and always with the port
        ({"code": "untrusted", "origin": "http://ha.lan:8123/path"}, None),
        ({"code": "untrusted", "origin": "http://user@ha.lan:8123"}, None),
        ({"code": "untrusted", "origin": "ftp://ha.lan:21"}, None),
        ({"code": "untrusted", "origin": "http://" + "a" * 254 + ":80"}, None),
        ({"code": "untrusted", "origin": 8123}, None),
        ({"code": "untrusted"}, None),
        ({"code": "locked", "origin": "http://ha.lan:8123"}, None),
        ("untrusted", None),
    ],
)
def test_only_a_wellformed_refused_origin_is_kept(error, origin):
    assert refused_origin(error) == origin


def test_a_cast_command_home_assistant_is_not_allowed_is_unsupported():
    # Couchloom Cast lists only what the owner allows Home Assistant (here: no control).
    assert code(run, "cast_control", {"action": "pause"}, state_of("cast", capabilities=["get_state"])) == (
        "unsupported"
    )
