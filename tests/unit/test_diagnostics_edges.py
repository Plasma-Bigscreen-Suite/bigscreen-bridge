"""Diagnostics edge cases: missing metadata, hooks without an endpoint, a failing log
handler, silent socket hooks, and the per-client failure-burst bookkeeping."""

import importlib.metadata
import logging
from types import SimpleNamespace

from bigscreen_bridge import diagnostics as diag_module
from bigscreen_bridge.diagnostics import (
    BURST_FAILURES,
    BURST_WINDOW,
    NEVER_SIGNALLED_AFTER,
    Recorder,
    WarningBuffer,
    endpoint,
    package_version,
)


def test_package_version_without_installed_metadata(monkeypatch):
    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(diag_module.importlib.metadata, "version", missing)
    assert package_version() is None
    assert Recorder().service["version"] is None


def test_a_hook_with_neither_bus_name_nor_socket_has_no_endpoint():
    assert endpoint(SimpleNamespace(bus_name="", socket_path=None)) == (None, None)
    assert endpoint(SimpleNamespace()) == (None, None)


def test_the_log_buffer_never_raises_from_emit():
    class Broken:
        def scrub(self, text):
            raise RuntimeError("scrubber broke")

    buffer = WarningBuffer(Broken())
    record = logging.LogRecord("bigscreen_bridge.x", logging.WARNING, __file__, 1, "boom", None, None)
    buffer.emit(record)  # swallowed: a logging handler must not raise
    assert buffer.rows == {}


def test_a_silent_socket_hook_is_logged_once_as_having_no_mpris_player(clock, caplog):
    recorder = Recorder(clock=clock, monotonic=clock.monotonic)
    hook = SimpleNamespace(app="vacuumtube", label="VacuumTube", socket_path="/run/x", pushed=False, state={})
    caplog.set_level(logging.INFO, logger="bigscreen_bridge")
    recorder.hook_read(hook)
    clock.tick(NEVER_SIGNALLED_AFTER)
    recorder.hook_read(hook)
    recorder.hook_read(hook)
    lines = [r.getMessage() for r in caplog.records if "MPRIS" in r.getMessage()]
    assert lines == ["VacuumTube has no MPRIS player to announce changes; polling every 2 s"]
    assert recorder.hooks["vacuumtube"]["_silence_logged"] is True


def test_finishing_a_command_that_was_never_recorded_is_ignored(clock):
    recorder = Recorder(clock=clock, monotonic=clock.monotonic)
    assert recorder.command_finished(None, {"ok": False}) is None
    assert list(recorder.commands) == []


def failed(recorder, client):
    entry = recorder.command_started("r", {"command": "focus"}, "websocket")
    recorder.command_finished(entry, {"ok": False, "error": {"code": "bad"}}, client=client)


def test_failures_without_a_client_are_not_counted_as_a_burst(clock):
    recorder = Recorder(clock=clock, monotonic=clock.monotonic)
    failed(recorder, None)
    assert recorder.commands[-1]["error_code"] == "bad" and not recorder.bursts


def test_burst_tracking_keeps_32_clients_and_forgets_old_failures(clock, caplog):
    recorder = Recorder(clock=clock, monotonic=clock.monotonic)
    for client in range(40):
        failed(recorder, client)
    assert list(recorder.bursts) == list(range(8, 40))  # the oldest clients were dropped

    caplog.set_level(logging.WARNING, logger="bigscreen_bridge")
    for _ in range(BURST_FAILURES - 1):
        failed(recorder, "slow")
    clock.tick(BURST_WINDOW + 1)
    failed(recorder, "slow")  # the earlier failures fell out of the window
    assert len(recorder.bursts["slow"][0]) == 1
    assert not [r for r in caplog.records if "failed commands" in r.getMessage()]
