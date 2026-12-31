"""Glance's `card` content at the trust boundary: every layout, every bound, and which Glance may get one."""

import copy
import json

import pytest
from bigscreen_bridge import component_commands
from bigscreen_bridge.adapters import BridgeError
from bigscreen_bridge.component_commands import CARD_LIMIT, validate, validate_request
from bigscreen_bridge.components import FEATURES
from component_peers import CARDS, state_of

REF = "Ab3_-" + "x" * 17
GLANCE = state_of("glance", **CARDS)
ITEMS = {
    "text": {"text": "The kitchen light is on."},
    "key_value": {"label": "Codec", "value": "Unknown"},
    "list": {"label": "Alien"},
    "poster_grid": {"label": "Alien"},
    "chart": {"label": "Mon", "value": 3},
    "comparison": {"label": "Year", "values": ["1979", ""]},
    "steps": {"text": "Boil the water."},
}
FULL_ITEMS = {
    "text": {"text": "t" * 600},
    "key_value": {"label": "l" * 64, "value": "v" * 120, "unit": "u" * 16},
    "list": {"label": "l" * 120, "detail": "d" * 160, "ref": REF},
    "poster_grid": {"label": "l", "detail": "d" * 80, "image": "https://i.example/a.jpg", "ref": REF},
    "chart": {"label": "l" * 32, "value": -2.5},
    "comparison": {"label": "l" * 64, "values": ["v" * 64, "v"]},
    "steps": {"text": "t" * 400, "detail": "d" * 160},
}
COLUMNS = ["Alien", "Aliens"]


def card(layout="list", items=None, **changes):
    value = {
        "type": "card",
        "schema": 1,
        "layout": layout,
        "title": "Results",
        "items": [copy.deepcopy(ITEMS[layout])] if items is None else items,
        **({"columns": COLUMNS} if layout == "comparison" else {}),
        **changes,
    }
    return {key: item for key, item in value.items() if item is not None}


def run(content, state=GLANCE, **options):
    return validate(
        "glance_show", {"id": "r1", "command": "glance_show", "content": content, **options}, state
    )


def code(call, *args):
    with pytest.raises(BridgeError) as caught:
        call(*args)
    return caught.value.code


@pytest.mark.parametrize("layout", ITEMS)
def test_every_layout_minimal_card_passes(layout):
    content = card(layout)
    assert run(content, duration=20, key="couchloom") == {
        "content": card(layout),
        "duration": 20,
        "key": "couchloom",
    }


@pytest.mark.parametrize("layout", ITEMS)
def test_every_layout_full_card_passes(layout):
    content = card(
        layout,
        [FULL_ITEMS[layout]] * 2,
        title="t" * 200,
        summary="s" * 500,
        state="ready",
        page_size=8,
        expires=3600,
        actions=[{"label": "a" * 40, "ref": REF}] * 4,
        unit="°C" if layout == "chart" else None,
    )
    assert run(content)["content"] is content


@pytest.mark.parametrize(
    "content",
    [
        card(subtitle="x"),
        card(items=[{"label": "Alien", "url": "https://x.example/"}]),
        card(expires=60, actions=[{"label": "Play", "ref": REF, "icon": "play"}]),
        # Keys of another layout are unknown to this one.
        card(items=[{"label": "Alien", "image": "https://i.example/a.jpg"}]),
        card(columns=COLUMNS),
        card(unit="W"),
        card("comparison", unit="W"),
    ],
)
def test_unknown_key_is_refused(content):
    assert code(run, content) == "invalid_request"


def item(layout, **changes):
    return card(layout, [{**ITEMS[layout], **changes}], expires=60)


def nested(depth):
    value = []
    for _ in range(depth):
        value = [value]
    return value


BOUNDS = {
    "no title": card(title=None),
    "title 0": card(title=""),
    "title 201": card(title="t" * 201),
    "title with a control character": card(title="a\nb"),
    "summary 0": card(summary=""),
    "summary 501": card(summary="s" * 501),
    "no schema": card(schema=None),
    "no layout": card(layout="list") | {"layout": None},
    "layout not text": card() | {"layout": ["list"]},
    "layout empty": card() | {"layout": ""},
    "layout with a capital": card() | {"layout": "List"},
    "layout with a hyphen": card() | {"layout": "key-value"},
    "layout with a line end": card() | {"layout": "list\n"},
    "layout 65": card() | {"layout": "l" * 65},
    "unknown state": card(state="loading"),
    "no items": {key: value for key, value in card().items() if key != "items"},
    "empty items": card(items=[]),
    "items not a list": card(items={"label": "Alien"}),
    "item not an object": card(items=["Alien"]),
    "25 items": card(items=[ITEMS["list"]] * 25),
    "13 posters": card("poster_grid", [ITEMS["poster_grid"]] * 13),
    "13 compared rows": card("comparison", [ITEMS["comparison"]] * 13),
    "page_size 0": card(page_size=0),
    "page_size 9": card(page_size=9),
    "page_size 1.5": card(page_size=1.5),
    "page_size 9.0": card(page_size=9.0),
    "page_size true": card(page_size=True),
    "page_size text": card(page_size="6"),
    "expires 4": card(expires=4),
    "expires 3601": card(expires=3601),
    "expires 60.5": card(expires=60.5),
    "expires true": card(expires=True),
    "expires infinity": card(expires=float("inf")),
    "expires above any number": card(expires=10**400),
    "5 actions": card(expires=60, actions=[{"label": "Play", "ref": REF}] * 5),
    "action label 0": card(expires=60, actions=[{"label": "", "ref": REF}]),
    "action label 41": card(expires=60, actions=[{"label": "a" * 41, "ref": REF}]),
    "action without ref": card(expires=60, actions=[{"label": "Play"}]),
    "text 0": item("text", text=""),
    "text 601": item("text", text="t" * 601),
    "key_value label 65": item("key_value", label="l" * 65),
    "key_value value 0": item("key_value", value=""),
    "key_value value 121": item("key_value", value="v" * 121),
    "key_value value a number": item("key_value", value=5),
    "key_value unit 17": item("key_value", unit="u" * 17),
    "list label 121": item("list", label="l" * 121),
    "list detail 161": item("list", detail="d" * 161),
    "ref 21": item("list", ref="r" * 21),
    "ref 23": item("list", ref="r" * 23),
    "ref with another character": item("list", ref="r" * 21 + "."),
    "ref not text": item("list", ref=7),
    "steps text 401": item("steps", text="t" * 401),
    "steps detail 161": item("steps", detail="d" * 161),
    "poster label 121": item("poster_grid", label="l" * 121),
    "poster detail 81": item("poster_grid", detail="d" * 81),
    "poster image 1025": item("poster_grid", image="https://i.example/" + "a" * 1007),
    "poster image scheme": item("poster_grid", image="file:///etc/passwd"),
    "poster image credentials": item("poster_grid", image="https://u:p@i.example/a.jpg"),
    "chart label 33": item("chart", label="l" * 33),
    "chart value true": item("chart", value=True),
    "chart value text": item("chart", value="3"),
    "chart value NaN": item("chart", value=float("nan")),
    "chart value infinity": item("chart", value=float("inf")),
    "chart value below any number": item("chart", value=-(10**400)),
    "chart value above any number": item("chart", value=10**400),
    "chart value too long to write": item("chart", value=10**5000),
    "chart value above the bound": item("chart", value=1.1e308),
    "chart value below the bound": item("chart", value=-1.1e308),
    "chart unit 17": card("chart", unit="u" * 17),
    "no columns": card("comparison", columns=None),
    "1 column": card("comparison", [{"label": "Year", "values": ["1979"]}], columns=["Alien"]),
    "5 columns": card("comparison", [{"label": "Year", "values": ["x"] * 5}], columns=["c"] * 5),
    "column 0": card("comparison", columns=["Alien", ""]),
    "column 65": card("comparison", columns=["Alien", "c" * 65]),
    "row shorter than columns": item("comparison", values=["1979"]),
    "row longer than columns": item("comparison", values=["1979", "1986", "1992"]),
    "row value 65": item("comparison", values=["1979", "v" * 65]),
    "half a character": card(title="\ud83d"),
    "half a character in an item": item("list", label="\udc00"),
    "nested too deeply": card(items=nested(100000)),
}


@pytest.mark.parametrize("content", BOUNDS.values(), ids=BOUNDS.keys())
def test_bounds(content):
    assert code(run, content) == "invalid_request"


def passes(content):
    try:
        run(content)
    except BridgeError as exc:
        assert exc.code == "invalid_request"
        return False
    return True


@pytest.mark.parametrize(
    "layout,key,low,high",
    [
        ("text", "text", 1, 600),
        ("key_value", "label", 1, 64),
        ("key_value", "value", 1, 120),
        ("key_value", "unit", 1, 16),
        ("list", "label", 1, 120),
        ("list", "detail", 1, 160),
        ("poster_grid", "label", 1, 120),
        ("poster_grid", "detail", 1, 80),
        ("chart", "label", 1, 32),
        ("comparison", "label", 1, 64),
        ("steps", "text", 1, 400),
        ("steps", "detail", 1, 160),
    ],
)
def test_item_text_lengths(layout, key, low, high):
    lengths = [low - 1, low, high, high + 1]
    assert [passes(item(layout, **{key: "x" * n})) for n in lengths] == [False, True, True, False]


def test_card_text_lengths():
    def edges(low, high, make):
        assert [passes(make("x" * n)) for n in (low - 1, low, high, high + 1)] == [False, True, True, False]

    edges(1, 200, lambda text: card(title=text))
    edges(1, 500, lambda text: card(summary=text))
    edges(1, 16, lambda text: card("chart", unit=text))
    edges(1, 64, lambda text: card("comparison", columns=["Alien", text]))
    edges(1, 40, lambda text: card(expires=60, actions=[{"label": text, "ref": REF}]))
    address = "https://i.example/"
    assert passes(item("poster_grid", image=address + "a" * (1024 - len(address))))


@pytest.mark.parametrize("layout", ITEMS)
def test_list_lengths(layout):
    most = 12 if layout in ("poster_grid", "comparison") else 24
    assert [passes(card(layout, [ITEMS[layout]] * n)) for n in (0, 1, most, most + 1)] == [
        False,
        True,
        True,
        False,
    ]
    actions = [{"label": "a", "ref": REF}]
    assert [passes(card(layout, expires=60, actions=actions * n)) for n in (0, 4, 5)] == [True, True, False]


def test_columns_are_two_to_four():
    def compared(count):
        # Without rows, so that the columns alone decide.
        return card("comparison", [], columns=["c"] * count, state="empty", summary="Nothing to compare.")

    def rows(count):
        return card("comparison", [{"label": "Year", "values": ["x"] * count}], columns=["c"] * count)

    for make in (compared, rows):
        assert [passes(make(count)) for count in (1, 2, 4, 5)] == [False, True, True, False]


@pytest.mark.parametrize(
    "content",
    [
        card(items=[ITEMS["list"], {"label": "Aliens", "ref": REF}]),
        card("poster_grid", [{"label": "Aliens", "ref": REF}]),
        card("text", actions=[{"label": "Play", "ref": REF}]),
    ],
)
def test_refs_require_expires(content):
    assert code(run, content) == "invalid_request"
    assert run({**content, "expires": 5})


@pytest.mark.parametrize("state", ["empty", "offline", "error"])
@pytest.mark.parametrize("layout", ITEMS)
def test_not_ready_state_needs_summary_and_no_items(layout, state):
    waiting = card(layout, [], state=state, summary="Nothing was found.")
    assert run(waiting)
    assert run({key: value for key, value in waiting.items() if key != "items"})
    assert code(run, card(layout, [], state=state)) == "invalid_request"
    assert code(run, card(layout, state=state, summary="Nothing was found.")) == "invalid_request"


def test_card_over_12000_bytes_is_refused():
    wide = "\U0001f3ac"  # one character, four bytes
    content = card(items=[{"label": wide * 120, "detail": wide * 160}] * 24)
    assert code(run, content) == "invalid_request"
    # The limit itself: bytes of compact UTF-8, so neither escapes nor spaces count.
    content = card(items=[{"label": wide * 120, "detail": wide * 160}] * 10)

    def size():
        return len(json.dumps(content, separators=(",", ":"), ensure_ascii=False).encode())

    content["summary"] = "s"
    content["summary"] = "s" * min(500, 1 + CARD_LIMIT - size())
    while size() < CARD_LIMIT:
        left = CARD_LIMIT - size() - len('{"label":""},')
        content["items"].append({"label": "l" * min(120, left)})
    assert size() == CARD_LIMIT == 12000
    assert run(content)
    # The spelling of a whole number does not count, in either direction.
    spelled = {**content, "schema": 1.0}
    assert run(spelled)["content"] is spelled
    content["title"] += "x"
    assert code(run, content) == "invalid_request"
    assert code(run, {**content, "schema": 1.0}) == "invalid_request"


def test_every_whole_number_of_a_card_at_the_limit_counts_its_digits():
    numbers = {"schema": 1.0, "page_size": 6.0, "expires": 60.0}
    content = card(items=[{"label": "l" * 120, "detail": "d" * 160}] * 24, summary="s", **numbers)
    plain = {**content, "schema": 1, "page_size": 6, "expires": 60}
    wide = "\U0001f3ac"
    for index in range(24):
        left = CARD_LIMIT - len(json.dumps(plain, separators=(",", ":"), ensure_ascii=False).encode())
        # A wide character in place of a plain one is three bytes more.
        more = min(160, left // 3)
        plain["items"][index] = {"label": "l" * 120, "detail": wide * more + "d" * (160 - more)}
    plain["summary"] += "s" * (left - 3 * more)
    assert len(json.dumps(plain, separators=(",", ":"), ensure_ascii=False).encode()) == CARD_LIMIT
    content = {**plain, **numbers}
    assert run(content)["content"] is content
    content["summary"] += "s"
    assert code(run, content) == "invalid_request"


@pytest.mark.parametrize(
    "value,size",
    [
        (3, 1),
        (3.0, 1),
        (-3.0, 2),
        (0, 1),
        (-0.0, 1),
        (120.0, 3),
        (2**53 - 1, 16),
        (1.0 - 2**53, 17),
        (2**53, 24),
        (-(2.0**53), 24),
        (1e22, 24),
        (10**22, 24),
        (10**5000, 24),
        (0.5, 24),
        (-2.5, 24),
        (1e-7, 24),
        (float("nan"), 24),
        (float("inf"), 24),
        (True, 4),
        (False, 5),
        (None, 4),
        ("", 2),
        ("\xfc\U0001f3ac", 8),
        ('a"b\\c/', 10),
        ([], 2),
        ({}, 2),
        ([1, [2.0], {}], 10),
        ({"a": 1, "\xfc": [True]}, 19),
    ],
    ids=lambda value: None if type(value) is not int or value < 2**64 else "huge",
)
def test_card_measure(value, size):
    assert component_commands.card_size(value) == size


def test_card_measure_is_compact_json_for_ordinary_cards():
    for layout, full in FULL_ITEMS.items():
        content = card(layout, [{**full, "value": 7}] if layout == "chart" else [full], expires=60)
        text = json.dumps(content, separators=(",", ":"), ensure_ascii=False)
        assert component_commands.card_size(content) == len(text.encode())


@pytest.mark.parametrize("schema", [2, 0, -1, 2.0, 10**5000], ids=["2", "0", "-1", "2.0", "huge"])
def test_another_whole_schema_is_unsupported(schema):
    assert code(run, card(schema=schema)) == "unsupported"
    # A later schema may also have keys, layouts and a size this bridge does not know.
    assert code(run, card(schema=schema, mood="calm") | {"layout": "timeline"}) == "unsupported"
    assert code(run, card(schema=schema) | {"layout": "No layout"}) == "unsupported"
    assert code(run, card(schema=schema, summary="s" * CARD_LIMIT)) == "unsupported"


@pytest.mark.parametrize("schema", ["1", "", True, False, 1.5, float("nan"), float("inf"), None, [], [1], {}])
def test_schema_that_is_not_a_whole_number_is_invalid(schema):
    content = card() | {"schema": schema}
    assert code(run, content) == "invalid_request"
    assert code(run, content | {"layout": "timeline"}) == "invalid_request"
    assert code(run, content, state_of("glance")) == "invalid_request"


def test_missing_schema_is_judged_before_the_layout():
    assert code(run, card(schema=None) | {"layout": "timeline"}) == "invalid_request"


@pytest.mark.parametrize("layout", ["table", "t", "9_", "l" * 64])
def test_unknown_layout_is_unsupported(layout):
    assert code(run, card() | {"layout": layout}) == "unsupported"
    # The rest of such a card, its size included, cannot be judged.
    assert code(run, card(mood="calm", summary="s" * CARD_LIMIT) | {"layout": layout}) == "unsupported"
    # Even from a Glance that has it: the bridge could not check the card.
    newer = state_of("glance", **{**CARDS, "card_layouts": [*CARDS["card_layouts"], layout]})
    assert code(run, card() | {"layout": layout}, newer) == "unsupported"


def test_missing_layout_is_invalid():
    content = card()
    del content["layout"]
    assert code(run, content) == "invalid_request"


def test_whole_numbers_may_be_written_with_a_fraction_of_zero():
    content = card(schema=1.0, page_size=6.0, expires=60.0)
    assert run(content)["content"] is content
    assert run(card(), state_of("glance", **{**CARDS, "card_schema": 1.0}))


@pytest.mark.parametrize("value", [1e308, -1e308, 10**308, 0, -0.0, 5e-324])
def test_chart_values_up_to_the_bound_pass(value):
    assert run(item("chart", value=value))


CARD_TEXTS = {
    "title": lambda text: card(title=text),
    "summary": lambda text: card(summary=text),
    "unit": lambda text: card("chart", unit=text),
    "column": lambda text: card("comparison", columns=["Alien", text]),
    "action label": lambda text: card(expires=60, actions=[{"label": text, "ref": REF}]),
    "text": lambda text: item("text", text=text),
    "key_value label": lambda text: item("key_value", label=text),
    "key_value value": lambda text: item("key_value", value=text),
    "key_value unit": lambda text: item("key_value", unit=text),
    "list label": lambda text: item("list", label=text),
    "list detail": lambda text: item("list", detail=text),
    "poster label": lambda text: item("poster_grid", label=text),
    "poster detail": lambda text: item("poster_grid", detail=text),
    "poster image": lambda text: item("poster_grid", image="https://i.example/" + text),
    "chart label": lambda text: item("chart", label=text),
    "comparison label": lambda text: item("comparison", label=text),
    "comparison value": lambda text: item("comparison", values=["1979", text]),
    "steps text": lambda text: item("steps", text=text),
    "steps detail": lambda text: item("steps", detail=text),
}


@pytest.mark.parametrize("make", [make for name, make in CARD_TEXTS.items() if name != "poster image"])
def test_card_text_counts_characters_not_utf16_or_bytes(make):
    wide = "\U0001f3ac"  # two UTF-16 units, four bytes
    plain = [passes(make("x" * n)) for n in range(1, 602)]
    assert [passes(make(wide * n)) for n in range(1, 602)] == plain
    assert True in plain and False in plain


@pytest.mark.parametrize("make", CARD_TEXTS.values(), ids=CARD_TEXTS.keys())
def test_no_control_character_in_any_card_text(make):
    for character in map(chr, [*range(0x20), *range(0x7F, 0xA0), 0xD800, 0xDFFF]):
        assert not passes(make(f"a{character}b")), hex(ord(character))
    if make is not CARD_TEXTS["poster image"]:  # an address is ASCII only
        for character in "~\xa0\xad\u2028\U0001f3ac":
            assert passes(make(f"a{character}b")), hex(ord(character))


@pytest.mark.parametrize(
    "image",
    [
        "HTTPS://I.example/a.jpg",
        "http://tv/a.jpg",
        "https://i_1.example./a.jpg",
        "https://192.168.1.2:8123/a.jpg?token=x@y#z",
        "https://i.example:1/a.jpg",
        "https://i.example:65535/a.jpg",
        "https://i.example:/a.jpg",
        "https://[fd00::1]:8123/a.jpg",
        "https://xn--mnchen-3ya.example/a.jpg",
        "https://i.example",
        "https://i.example?a=[b]",
        "https://i.example#a@b",
        "https://i.example/%C3%bc%20.jpg",
        "https://1.example.2a/a.jpg",
        "https://" + "l" * 63 + ".example/a.jpg",
    ],
)
def test_well_formed_images_pass(image):
    # Whether the origin is trusted is Glance's to say; an untrusted one leaves a text tile.
    assert run(item("poster_grid", image=image))


@pytest.mark.parametrize(
    "image",
    [
        "",
        7,
        "i.example/a.jpg",
        " https://i.example/a.jpg",
        "ftp://i.example/a.jpg",
        "https:i.example/a.jpg",
        "https:///a.jpg",
        "https://:8123/a.jpg",
        "https://:@i.example/a.jpg",
        "https://@i.example/a.jpg",
        "https://i.example:0/a.jpg",
        "https://i.example:65536/a.jpg",
        "https://i.example:+80/a.jpg",
        "https://i.example:-1/a.jpg",
        "https://i.example:port/a.jpg",
        "https://i.example:80:80/a.jpg",
        "https://user@i.example/a.jpg",
        "https://user:pass@i.example/a.jpg",
        "https://i example/a.jpg",
        "https://i\xa0example/a.jpg",
        "https://i..example/a.jpg",
        "https://.example/a.jpg",
        "https://./a.jpg",
        "https://-i.example/a.jpg",
        "https://i-.example/a.jpg",
        "https://192.168.1.999/a.jpg",
        "https://192.168.1/a.jpg",
        "https://1.2.3.4./a.jpg",
        "https://" + "l.ab" * 64 + "/a.jpg",
        "https://m\xfcnchen.example/a.jpg",
        "https://i.example/\xfc.jpg",
        "https://i.example/a%",
        "https://i.example/a%2",
        "https://i.example/a%zz.jpg",
        "https://i<b>.example/a.jpg",
        "https://i.example\\b/a.jpg",
        "https://i%41.example/a.jpg",
        "https://" + "l" * 64 + ".example/a.jpg",
        "https://[fd00::1/a.jpg",
        "https://[fd00::g]/a.jpg",
        "https://[fd00::1]x/a.jpg",
        "https://[192.168.1.2]/a.jpg",
        "https://[]/a.jpg",
        "https://[fe80::1%25eth0]/a.jpg",
        "https://[fe80::1%251]:8123/a.jpg",
        "https://[fe80::1%20]/a.jpg",
        "https://i[1].example/a.jpg",
    ],
)
def test_malformed_images_are_refused(image):
    assert code(run, item("poster_grid", image=image)) == "invalid_request"


def test_image_port_of_any_length_is_judged():
    def answer(port):
        return passes(item("poster_grid", image=f"https://i.example:{port}/a.jpg"))

    assert [answer(port) for port in ("080", "0" * 900 + "65535")] == [True, True]
    # Python's `int` refuses more than 4300 digits with an error of its own.
    refused = ("100000", "0100000", "0" * 900, "9" * 900, "9" * 5000, "0" * 5000 + "80")
    assert [answer(port) for port in refused] == [False] * len(refused)


@pytest.mark.parametrize(
    "content",
    [
        card() | {"\ud83d": "x"},
        card(items=[{"label": "Alien", "\ud83d": "x"}]),
        card(expires=60, actions=[{"label": "Play", "ref": REF, "\udc00": "x"}]),
    ],
    ids=["card", "item", "action"],
)
def test_unknown_key_with_half_a_character_gets_a_reply_that_can_be_sent(content):
    with pytest.raises(BridgeError) as caught:
        run(content)
    assert caught.value.code == "invalid_request"
    assert str(caught.value).encode() == b"Invalid card"


def test_image_host_name_length_counts_a_final_dot():
    name = ".".join(["l" * 63] * 3 + ["l" * 61])
    assert len(name) == 253
    hosts = (name, name[1:] + ".", name + ".", name + "l")
    assert [passes(item("poster_grid", image=f"https://{host}/a.jpg")) for host in hosts] == [
        True,
        True,
        False,
        False,
    ]


@pytest.mark.parametrize("part", ["/", "?", "#"])
def test_image_characters(part):
    taken = [
        chr(n) for n in range(0x100) if passes(item("poster_grid", image=f"https://i.example{part}{chr(n)}"))
    ]
    assert taken == [chr(n) for n in range(0x21, 0x7F) if chr(n) not in '"%<>\\^`{|}']


def test_card_needs_a_glance_that_lists_it():
    assert code(run, card(), state_of("glance")) == "unsupported"
    for changes in (
        {"card_schema": 2},
        {"card_schema": True},
        {"card_layouts": None},
        {"card_layouts": "list"},
        {"card_layouts": ["text", "chart"]},
        {"features": ["overlay_events", "card_select"]},
        {"features": None},
        {"features": "cards"},
    ):
        assert code(run, card(), state_of("glance", **{**CARDS, **changes})) == "unsupported", changes
    assert run(card("chart"), state_of("glance", **{**CARDS, "card_layouts": ["text", "chart"]}))


def test_television_cannot_request_a_card():
    request = {"request_id": "q1", "command": "show", "arguments": {"content": card()}}
    assert code(validate_request, request, GLANCE) == "invalid_request"


def select(**arguments):
    arguments = {"overlay_id": "ov-1", "ref": REF, **arguments}
    return {"request_id": "q1", "command": "select", "arguments": arguments}


def test_select_needs_a_glance_with_card_select():
    assert validate_request(select(), GLANCE) == select()
    # Not a command Glance lists in `capabilities`: it sends this one.
    assert "select" not in GLANCE["capabilities"]
    for state in (
        state_of("glance"),
        state_of("glance", features=None),
        state_of("glance", features="card_select"),
        state_of("glance", features=["cards"]),
        state_of("glance", capabilities=["select"]),
    ):
        assert code(validate_request, select(), state) == "unsupported"


@pytest.mark.parametrize(
    "request_",
    [
        select(ref="r" * 21),
        select(ref="r" * 23),
        select(ref="r" * 21 + "/"),
        select(ref=None),
        select(overlay_id=""),
        select(overlay_id="o" * 129),
        select(overlay_id=1),
        select(label="Alien"),
        select() | {"overlay_id": "ov-1"},
        select() | {"arguments": [REF]},
        select() | {"arguments": {"ref": REF}},
        select() | {"arguments": {"overlay_id": "ov-1"}},
        select() | {"request_id": ""},
    ],
)
def test_select_with_a_bad_ref_or_extra_key_is_refused(request_):
    assert code(validate_request, request_, GLANCE) == "invalid_request"


def test_features_list_cards():
    assert "cards" in FEATURES and sorted(FEATURES) == FEATURES
