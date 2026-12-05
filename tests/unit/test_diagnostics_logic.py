"""Time format and close reasons of the bridge's diagnostics."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from bigscreen_bridge.diagnostics import Recorder, close_reason, utc


def test_time_format_is_utc_milliseconds_with_z():
    moment = datetime(2026, 11, 17, 18, 42, 0, 123456, tzinfo=timezone(timedelta(hours=2)))
    assert utc(moment) == "2026-11-17T16:42:00.123Z"
    assert Recorder().now().endswith("Z") and len(Recorder().now()) == len("2026-11-17T16:42:00.123Z")


def test_close_reason_mapping():
    def ws(code=None, exc=None):
        return SimpleNamespace(close_code=code, exception=lambda: exc)

    assert close_reason(ws(1006, TimeoutError("No PONG"))) == "heartbeat_timeout"
    assert close_reason(ws(1000)) == close_reason(ws(1001)) == "normal"
    assert close_reason(ws(1006, ConnectionResetError())) == "connection_lost"
    assert close_reason(ws(None), unexpected=True) == "unexpected_message"
