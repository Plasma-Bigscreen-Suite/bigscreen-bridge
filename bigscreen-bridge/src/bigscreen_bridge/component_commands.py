"""Validation of the commands the bridge forwards to Glance, Ambient, Assist and Couchloom Cast.

The bridge is the trust boundary for network input: a command is checked here against the
shared contract and the component's own `capabilities` and `experiences` before one `Execute`
is sent. Nothing is guessed, coerced or defaulted; what passes is forwarded exactly as given.
Bounds are the contract's (section 1 for strings, sections 2 to 4 for each command).
"""

import datetime
import ipaddress
import re
import sys
from urllib.parse import urlsplit

from .adapters import BridgeError

COMMANDS = {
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

ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
ICON = re.compile(r"[A-Za-z0-9_.-]{1,128}")
KEY = re.compile(r"[a-z0-9_.-]{1,64}")
REASON = re.compile(r"[a-z_]{1,32}")
ENTITY = re.compile(r"camera\.[a-z0-9_]{1,255}")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
SOURCE_LIMIT = 8  # camera sources; Home Assistant sends three at most
CARD_LIMIT = 12000  # bytes of a card as `card_size` counts them; Glance reads at most 16 KiB a request
CARD_VALUE = 1e308  # the largest magnitude in a chart
CARD_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")  # Unicode category Cc
LAYOUT = re.compile(r"[a-z0-9_]{1,64}")
REF = re.compile(r"[A-Za-z0-9_-]{22}")
# A card's image: the characters a URL may have, then its host (a name or `[IPv6]`) and port. Written
# out here, as in Glance, because URL libraries differ in what they let pass.
URL_CHARACTERS = re.compile(r"(?:[!#$&'()*+,\-./0-9:;=?@A-Z\[\]_a-z~]|%[0-9A-Fa-f]{2})+")
IMAGE = re.compile(r"[Hh][Tt][Tt][Pp][Ss]?://(?:\[([^\]%/?#]+)\]|([^\[\]:@/?#]+))(?::([0-9]*))?(?:[/?#].*)?")
LABEL = r"(?!-)[A-Za-z0-9_-]{1,63}(?<!-)"
HOST = re.compile(rf"(?=.{{1,253}}\Z){LABEL}(?:\.{LABEL})*\.?")
# An origin as Glance reports it: lower-case scheme and host, the port always written out.
ORIGIN = re.compile(r"https?://(?:[a-z0-9.-]{1,253}|\[[0-9a-f:.]{2,45}\]):[0-9]{1,5}")


def invalid(message):
    return BridgeError("invalid_request", message)


def fields(value, required, optional, what="request"):
    """Check an object: no unknown keys, no missing keys, each value by its checker."""
    if not isinstance(value, dict):
        raise invalid(f"The {what} must be an object")
    if value.keys() - required.keys() - optional.keys():
        raise invalid(f"Unknown {what} argument")
    if required.keys() - value.keys():
        raise invalid(f"Missing {what} argument")
    for key, check in {**required, **optional}.items():
        if key in value:
            check(value[key])


def text(low, high, control=CONTROL):
    def check(value):
        if not isinstance(value, str) or not low <= len(value) <= high or control.search(value):
            raise invalid("Invalid text")

    return check


def matching(pattern):
    def check(value):
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise invalid("Invalid name or id")

    return check


def number(low, high, integer=False):
    def check(value):
        # `type` rather than isinstance: a boolean is never a number. NaN and infinity fail the range.
        if type(value) not in ((int,) if integer else (int, float)) or not low <= value <= high:
            raise invalid("Number out of range")

    return check


def flag(value):
    if type(value) is not bool:
        raise invalid("Expected true or false")


def choice(*options):
    def check(value):
        if not isinstance(value, str) or value not in options:
            raise invalid("Unknown option")

    return check


def listing(check, low, high):
    def check_list(value):
        if not isinstance(value, list) or not low <= len(value) <= high:
            raise invalid("Invalid list length")
        for item in value:
            check(item)

    return check_list


def url(value):
    text(1, 2048)(value)
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018  (raises for a malformed port)
    except ValueError as exc:
        raise invalid("Invalid URL") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        raise invalid("Only http(s) URLs with a host and without credentials")


def date(value):
    if value is None:  # no limit
        return
    matching(DATE)(value)
    try:
        datetime.date.fromisoformat(value)
    except ValueError as exc:
        raise invalid("Invalid date") from exc


def anything(value):
    """Checked later, with more context."""


MISSING = object()  # an argument that was not given, unlike one given as null


TITLE = text(1, 200)
IDENT = matching(ID)
SOURCE = {"kind": choice("hls", "mjpeg", "snapshot"), "url": url}


def camera(value, television=False):
    """A camera object; from the television it names an entity and must not carry sources."""
    required = {"entity": matching(ENTITY)}
    if not television:
        required["sources"] = listing(lambda s: fields(s, SOURCE, {}, "source"), 1, SOURCE_LIMIT)
    fields(value, required, {"title": TITLE, "snapshot_interval": number(1, 60)}, "camera")


def _url_params(value, television, optional=None):
    fields(value, {"url": url}, optional or {}, "params")


EXPERIENCES = {
    "camera": lambda params, television: camera(params, television),
    "cameras": lambda params, television: fields(
        params, {"cameras": listing(lambda c: camera(c, television), 2, 6)}, {}, "params"
    ),
    "tv-controls": lambda params, television: fields(params, {}, {}, "params"),
    "image": lambda params, television: _url_params(params, television, {"title": TITLE}),
    "video": lambda params, television: _url_params(params, television, {"title": TITLE}),
    "dashboard": _url_params,
}
CAMERA_EXPERIENCES = ("camera", "cameras")


def experience(name, params, state, television=False):
    IDENT(name)
    listed = state.get("experiences")
    listed = listed if isinstance(listed, list) else []
    if name not in [entry.get("id") for entry in listed if isinstance(entry, dict)]:
        raise BridgeError("not_found", "Glance does not offer this experience")
    if name not in EXPERIENCES:
        raise BridgeError("unsupported", "The bridge cannot check this experience")
    if television and name not in CAMERA_EXPERIENCES:
        raise invalid("Only cameras can be requested from the television")
    EXPERIENCES[name]({} if params is MISSING and name == "tv-controls" else params, television)


def _finite(value):
    number(-sys.float_info.max, sys.float_info.max)(value)


def card_text(low, high):
    return text(low, high, CARD_CONTROL)


def is_whole(value):
    """A number without a fraction: `1` and `1.0` are the same in JSON. A boolean is never a number."""
    return type(value) is int or (type(value) is float and value.is_integer())


def card_whole(low, high):
    def check(value):
        if not is_whole(value) or not low <= value <= high:
            raise invalid("Number out of range")

    return check


def _picture(value):
    card_text(1, 1024)(value)
    parts = IMAGE.fullmatch(value) if URL_CHARACTERS.fullmatch(value) else None
    if not parts:
        raise invalid("Invalid image URL")
    address, host, port = parts.groups()
    if port and not 1 <= int(port) <= 65535:
        raise invalid("Invalid image port")
    try:
        if address:
            ipaddress.IPv6Address(address)
        elif host.removesuffix(".").rpartition(".")[2].isdecimal():  # numbers at the end: no name
            ipaddress.IPv4Address(host)
        elif not HOST.fullmatch(host):
            raise invalid("Invalid image host")
    except ValueError as exc:
        raise invalid("Invalid image host") from exc


# A card's layout -> its items' (required, optional) keys, and the most items it takes.
CARD_ITEMS = {
    "text": ({"text": card_text(1, 600)}, {}, 24),
    "key_value": ({"label": card_text(1, 64), "value": card_text(1, 120)}, {"unit": card_text(1, 16)}, 24),
    "list": ({"label": card_text(1, 120)}, {"detail": card_text(1, 160), "ref": matching(REF)}, 24),
    "poster_grid": (
        {"label": card_text(1, 120)},
        {"detail": card_text(1, 80), "image": _picture, "ref": matching(REF)},
        12,
    ),
    "chart": ({"label": card_text(1, 32), "value": number(-CARD_VALUE, CARD_VALUE)}, {}, 24),
    "comparison": ({"label": card_text(1, 64), "values": listing(card_text(0, 64), 2, 4)}, {}, 12),
    "steps": ({"text": card_text(1, 400)}, {"detail": card_text(1, 160)}, 24),
}
CARD_ACTION = {"label": card_text(1, 40), "ref": matching(REF)}


def card_size(value):
    """The bytes of a card as compact UTF-8 JSON, the same in every language.

    A number counts by its value, not by its spelling, which a JSON parser does not keep: the digits
    of a whole number below 2**53, 24 bytes for any other. Of text only `"` and `\\` count as escaped.
    A loop, so that no depth of nesting is too much.
    """
    size, rest = 0, [value]
    while rest:
        part = rest.pop()
        if isinstance(part, str):
            size += len(part.encode()) + part.count('"') + part.count("\\") + 2
        elif isinstance(part, dict):
            size += 2 + max(0, 2 * len(part) - 1)  # braces, colons and commas
            rest += [*part.keys(), *part.values()]
        elif isinstance(part, list):
            size += 2 + max(0, len(part) - 1)
            rest += part
        elif part is None or isinstance(part, bool):
            size += 5 if part is False else 4
        else:
            size += len(str(int(part))) if is_whole(part) and abs(part) < 2**53 else 24
    return size


def card(value, state):
    """A card of schema 1, for a Glance that lists its layout.

    Glance judges a card in the same order: the schema, the layout, the size, then the rest. A
    later schema or layout may have keys, bounds and a size that are unknown here.
    """
    schema, layout = value.get("schema"), value.get("layout")
    if not is_whole(schema):
        raise invalid("The card schema must be a whole number")
    if schema != 1:
        raise BridgeError("unsupported", "The bridge cannot check this card schema")
    matching(LAYOUT)(layout)
    features = state.get("features")
    if not isinstance(features, list) or "cards" not in features:
        raise BridgeError("unsupported", "This Glance does not show cards")
    offered, layouts = state.get("card_schema"), state.get("card_layouts")
    if not is_whole(offered) or offered != 1 or not isinstance(layouts, list) or layout not in layouts:
        raise BridgeError("unsupported", "This Glance does not show this card")
    if layout not in CARD_ITEMS:
        raise BridgeError("unsupported", "The bridge cannot check this card layout")
    try:
        size = card_size(value)
    except UnicodeEncodeError as exc:  # half a surrogate pair
        raise invalid("Invalid card") from exc
    if size > CARD_LIMIT:
        raise invalid(f"A card is at most {CARD_LIMIT} bytes")
    item_required, item_optional, most = CARD_ITEMS[layout]
    # Any other state than `ready` shows the summary in place of the items.
    ready = value.get("state", "ready") == "ready"
    items = listing(
        lambda item: fields(item, item_required, item_optional, "card item"),
        *((1, most) if ready else (0, 0)),
    )
    required = {"type": anything, "schema": anything, "layout": anything, "title": card_text(1, 200)}
    optional = {
        "summary": card_text(1, 500),
        "state": choice("ready", "empty", "offline", "error"),
        "items": items,
        "page_size": card_whole(1, 8),
        "expires": card_whole(5, 3600),
        "actions": listing(lambda action: fields(action, CARD_ACTION, {}, "card action"), 0, 4),
    }
    if layout == "comparison":
        required["columns"] = listing(card_text(1, 64), 2, 4)
    if layout == "chart":
        optional["unit"] = card_text(1, 16)
    needed = "items" if ready else "summary"
    required[needed] = optional.pop(needed)
    fields(value, required, optional, "card")
    rows = value.get("items", [])
    if layout == "comparison" and any(len(row["values"]) != len(value["columns"]) for row in rows):
        raise invalid("A compared row needs one value per column")
    if "expires" not in value and (value.get("actions") or any("ref" in row for row in rows)):
        raise invalid("A card with a ref needs expires")


def content(value, state, television=False):
    kind = value.get("type") if isinstance(value, dict) else None
    if television and kind != "camera":
        raise invalid("Only cameras can be requested from the television")
    if kind == "camera":
        rest = {key: item for key, item in value.items() if key != "type"}
        return camera(rest, television)
    if kind == "card":
        return card(value, state)
    kinds = {
        "image": ({"url": url}, {"title": TITLE}),
        "video": ({"url": url}, {"title": TITLE}),
        "notification": ({"title": TITLE}, {"message": text(1, 500), "icon": matching(ICON)}),
        "sensor": (
            {
                "title": TITLE,
                "items": listing(
                    lambda item: fields(
                        item,
                        {"label": text(1, 64), "value": _sensor_value},
                        {"unit": text(1, 16)},
                        "sensor item",
                    ),
                    1,
                    8,
                ),
            },
            {},
        ),
        "experience": ({"experience": anything}, {"params": anything}),
    }
    if not isinstance(kind, str) or kind not in kinds:
        raise invalid("Unknown content type")
    required, optional = kinds[kind]
    fields(value, {"type": anything, **required}, optional, "content")
    if kind == "experience":
        experience(value["experience"], value.get("params", MISSING), state)


def _sensor_value(value):
    if isinstance(value, str):
        text(1, 64)(value)
    else:
        _finite(value)


PRESENTATION = choice("passive", "interactive", "fullscreen")
SHOW_OPTIONS = {
    "presentation": PRESENTATION,
    "position": choice("top_right", "top_left", "bottom_right", "bottom_left", "center"),
    "width": number(0.10, 1.0),
    "aspect": choice("16:9", "4:3", "1:1", "auto"),
    "margin": number(0, 400),
    "radius": number(0, 64),
    "opacity": number(0.2, 1.0),
    "duration": number(0, 3600),
    "priority": number(0, 100, integer=True),
    "muted": flag,
    "pause_media": flag,
    "expandable": flag,
    "animation": choice("fade", "slide", "none"),
    "key": matching(KEY),
}


def _show(arguments, state, television):
    fields(arguments, {"content": anything}, SHOW_OPTIONS)
    content(arguments["content"], state, television)


def _open(arguments, state, television):
    fields(
        arguments,
        {"experience": anything},
        {"params": anything, "presentation": PRESENTATION, "pause_media": flag},
    )
    experience(arguments["experience"], arguments.get("params", MISSING), state, television)


def _only(**optional):
    return lambda arguments, state, television: fields(arguments, {}, optional)


IDS = listing(IDENT, 0, 50)
# Ambient's `configure` keys with Ambient's own value sets and ranges (its src/core/settings.cpp).
# A key Ambient adds later is one more line here.
CONFIGURE = {
    "enabled": flag,
    "source": choice("scenic", "immich"),
    "collection": IDENT,
    "style": choice("kenburns", "pan", "crossfade", "still", "panorama"),
    "min_resolution": choice("any", "hd", "4k", "screen"),
    "picture_shape": choice("any", "panorama"),
    "scenery": choice("photos", "motion"),
    "interval": number(5, 3600, integer=True),
    "show_clock": flag,
    "show_date": flag,
    "show_music": flag,
    "idle_timeout": number(30, 86400, integer=True),
    "albums": IDS,
    "people": listing(IDENT, 0, 20),
    "people_match": choice("any", "all"),
    "favorites": flag,
    "tags": listing(IDENT, 0, 20),
    "taken_after": date,
    "taken_before": date,
    "media": choice("photos", "videos", "both"),
    "motion": choice("full", "reduced", "none"),
    "cache_limit_mb": number(64, 65536, integer=True),
    "paused_video_timeout": number(0, 86400, integer=True),
    "expose_photo_details": flag,
    "overscan": number(0, 10, integer=True),
    "burn_in_protection": choice("off", "standard", "strong"),
    "clock_position": choice(
        "moving", "top_left", "top", "top_right", "right", "bottom_right", "bottom", "bottom_left", "left"
    ),
    "text_color": choice("white", "shifting", "dim"),
    "relocate_minutes": number(1, 60, integer=True),
}


SOURCE_OF_TURN = choice("remote", "wake_word", "home_assistant", "cli")


def _activate(arguments, state, television):
    fields(arguments, {}, {"source": SOURCE_OF_TURN, "mode": choice("listen", "hold")})
    # `prepare` is left out on purpose: it opens the microphone ahead of a remote's button press.
    if "mode" in arguments and "finish" not in state["capabilities"]:
        # An Assist from before push-to-talk would refuse the argument; a held turn needs `finish`.
        raise BridgeError("unsupported", "This Assist cannot hold a turn open")


def _set_wake_word(arguments, state, television):
    fields(arguments, {"enabled": flag}, {"mode": choice("local", "home_assistant", "off")})
    if arguments["enabled"] and arguments.get("mode") == "off":
        raise invalid("A wake word cannot be enabled with mode off")


OVERLAY_KEY = matching(KEY)
BY_KEY = ("expand", "minimize", "dismiss")  # Glance commands that take `key` for the overlay on screen

# By (component, command): Glance and Assist both have a `toggle`.
VALIDATORS = {
    ("glance", "show"): _show,
    ("glance", "open"): _open,
    ("glance", "expand"): _only(overlay_id=IDENT, key=OVERLAY_KEY),
    ("glance", "minimize"): _only(overlay_id=IDENT, key=OVERLAY_KEY),
    ("glance", "dismiss"): _only(overlay_id=IDENT, all=flag, key=OVERLAY_KEY),
    ("glance", "toggle"): _only(),
    ("ambient", "start"): _only(reason=matching(REASON)),
    ("ambient", "stop"): _only(),
    ("ambient", "next"): _only(),
    ("ambient", "configure"): lambda arguments, state, television: fields(arguments, {}, CONFIGURE),
    ("assist", "activate"): _activate,
    ("assist", "toggle"): _only(source=SOURCE_OF_TURN),
    ("assist", "finish"): _only(),
    ("assist", "cancel"): _only(),
    ("assist", "set_wake_word"): _set_wake_word,
    ("assist", "set_muted"): lambda arguments, state, television: fields(arguments, {"muted": flag}, {}),
    # Couchloom Cast checks the owner's permissions for Home Assistant itself; these are the bounds.
    ("cast", "send"): lambda arguments, state, television: fields(
        arguments, {"url": url}, {"action": choice("play_now", "ask"), "start_time": number(0, 172800)}
    ),
    ("cast", "enqueue"): lambda arguments, state, television: fields(arguments, {"url": url}, {}),
    ("cast", "stop"): _only(),
    ("cast", "control"): lambda arguments, state, television: fields(
        arguments, {"action": choice("play", "pause", "next", "previous")}, {}
    ),
}


def _by_key(arguments, state):
    """`key` names an overlay instead of `overlay_id`.

    A Glance with the `key_targets` feature takes `key` itself. An older one takes an
    `overlay_id` only, so the bridge looks the key up in its `active` overlay and forwards that
    overlay's id; `not_found` when no overlay with that key is on screen.
    """
    if "key" not in arguments:
        return arguments
    if arguments.keys() & {"overlay_id", "all"}:
        raise invalid("Give key, overlay_id or all, not more than one")
    features = state.get("features")
    if isinstance(features, list) and "key_targets" in features:
        return arguments  # this Glance takes `key` itself, and also dismisses a queued overlay by it
    active = state.get("active")
    active = active if isinstance(active, dict) else {}
    overlay_id = active.get("overlay_id")
    # Glance's own id is checked like one from a client before it is sent back to Glance.
    if (
        active.get("key") != arguments["key"]
        or not isinstance(overlay_id, str)
        or not ID.fullmatch(overlay_id)
    ):
        raise BridgeError("not_found", "No overlay with this key is on screen")
    return {"overlay_id": overlay_id}


def _capable(target, state):
    capabilities = state.get("capabilities")
    if not isinstance(capabilities, list) or target not in capabilities:
        raise BridgeError("unsupported", "The component does not offer this command")


def validate(command, request, state):
    """The arguments to forward for bridge `command` (request without `id` and `command`)."""
    component, target = COMMANDS[command]
    _capable(target, state)
    arguments = {key: value for key, value in request.items() if key not in ("id", "command")}
    VALIDATORS[component, target](arguments, state, False)
    return _by_key(arguments, state) if component == "glance" and target in BY_KEY else arguments


def validate_request(payload, state):
    """A request made on the television for Home Assistant to resolve, checked.

    `show` and `open` ask for a camera; `select` hands back the `ref` of a card's item or action.
    """
    fields(
        payload,
        {"request_id": text(1, 128), "command": choice("show", "open", "select"), "arguments": anything},
        {},
    )
    if payload["command"] == "select":
        # Glance sends it rather than takes it, so it is one of its features, not its capabilities.
        features = state.get("features")
        if not isinstance(features, list) or "card_select" not in features:
            raise BridgeError("unsupported", "This Glance does not offer selections")
        fields(payload["arguments"], {"overlay_id": IDENT, "ref": matching(REF)}, {})
        return payload
    _capable(payload["command"], state)
    VALIDATORS["glance", payload["command"]](payload["arguments"], state, True)
    return payload


def refused_origin(error):
    """The `origin` of an `untrusted` error from Glance, or None when it has none or it is malformed.

    Glance names the origin of a camera source it refused, so Home Assistant can tell the person
    which address to allow on the television. Nothing else from the component's error is passed on.
    """
    origin = error.get("origin") if isinstance(error, dict) and error.get("code") == "untrusted" else None
    return origin if isinstance(origin, str) and ORIGIN.fullmatch(origin) else None
