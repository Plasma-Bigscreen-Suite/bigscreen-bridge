"""The guard in tests/conftest.py: tests reach no real home, bus, display or application."""

import asyncio
import os
import subprocess
from pathlib import Path

import pytest
import sandbox


def stand_in(directory, name="flatpak"):
    script = Path(directory) / name
    script.write_text('#!/bin/sh\necho stand-in "$@"\n')
    script.chmod(0o755)
    return script


def test_home_xdg_and_buses_are_throwaway():
    for name in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR"):
        assert Path(os.environ[name]).is_relative_to(sandbox.SANDBOX), name
    assert Path.home().is_relative_to(sandbox.SANDBOX)
    assert str(sandbox.SANDBOX) in os.environ["DBUS_SESSION_BUS_ADDRESS"]
    assert str(sandbox.SANDBOX) in os.environ["DBUS_SYSTEM_BUS_ADDRESS"]
    assert "WAYLAND_DISPLAY" not in os.environ and "DISPLAY" not in os.environ


def test_a_stand_in_in_a_temporary_directory_runs(tmp_path):
    stand_in(tmp_path)
    env = {**os.environ, "PATH": str(tmp_path)}
    result = subprocess.run(["flatpak", "ps"], env=env, capture_output=True, text=True, check=True)
    assert result.stdout == "stand-in ps\n"


def test_a_real_launcher_is_refused_and_named(tmp_path, monkeypatch):
    script = stand_in(tmp_path)
    monkeypatch.setattr(sandbox, "_is_stand_in", lambda path: False)  # as if it were the real one
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(PermissionError, match="may not run the real"):
        subprocess.run(["flatpak", "run", "org.example.App"], check=False)

    async def through_asyncio():
        await asyncio.create_subprocess_exec(str(script), "ps")

    with pytest.raises(PermissionError):
        asyncio.run(through_asyncio())
    assert ["flatpak run org.example.App", f"{script} ps"] == sandbox.STARTED
    sandbox.STARTED.clear()  # this test meant to try


def test_other_programs_and_missing_launchers_are_left_alone(tmp_path, monkeypatch):
    assert subprocess.run(["/bin/sh", "-c", "exit 0"], check=False).returncode == 0
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    with pytest.raises(FileNotFoundError):
        subprocess.run(["systemctl", "--user", "status"], check=False)
    assert sandbox.STARTED == []


def test_a_variable_left_out_of_the_sandbox_is_named_and_put_back(monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert sandbox.moved() == ["XDG_RUNTIME_DIR", "WAYLAND_DISPLAY"]
    sandbox.restore()
    assert sandbox.moved() == []
