"""The pairing code alphabet and how typed codes are normalised."""

from bigscreen_bridge.pairing import ALPHABET, normalize


def test_codes_are_readable_and_typing_is_forgiving():
    assert not set("0O1IlU") & set(ALPHABET)
    assert normalize("7kq4-mxd2") == normalize(" 7KQ4 MXD2 ") == "7KQ4MXD2"
    for bad in ("7KQ4-MXD", "7KQ4-MXD0", "OOOOOOOO", None, 12345678, "x" * 40):
        assert normalize(bad) is None
