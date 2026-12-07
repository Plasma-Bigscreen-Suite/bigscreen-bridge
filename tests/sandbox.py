"""Imported first by tests/conftest.py: the machine the tests run on is never touched.

The tests run on desktops and on the television itself. Before anything of the bridge is
imported (some of its defaults are read at import), home, the XDG directories and both buses
point into a throwaway directory, and there is no display: a default path or bus a test forgot
to replace reaches nothing real. Programs that start applications, change the session or the
system, or reach the real bus may run only as stand-in scripts in a temporary directory; anything
else is refused before it starts, and tests/conftest.py fails the test that tried.
"""

import atexit
import inspect
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

SANDBOX = Path(tempfile.mkdtemp(prefix="bigscreen-bridge-tests-"))
atexit.register(shutil.rmtree, SANDBOX, True)
HOMES = ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR")
for _name in HOMES:
    (SANDBOX / _name.lower()).mkdir(mode=0o700)
    os.environ[_name] = str(SANDBOX / _name.lower())
os.environ["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={SANDBOX}/no-session-bus"
os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = f"unix:path={SANDBOX}/no-system-bus"
for _name in ("WAYLAND_DISPLAY", "DISPLAY"):
    os.environ.pop(_name, None)

REAL_PROGRAMS = frozenset(
    {
        "flatpak", "systemctl", "systemd-run", "loginctl", "gtk-launch", "xdg-open", "kde-open",
        "kde-open5", "kioclient", "kioclient5", "kioclient6", "kstart", "kstart5", "kstart6",
        "dbus-send", "busctl", "gdbus", "qdbus", "qdbus6", "dbus-update-activation-environment",
        "kscreen-doctor", "wpctl", "pactl", "kwriteconfig5", "kwriteconfig6", "notify-send",
    }
)  # fmt: skip
STARTED = []  # what a test tried to run; checked after each test
_execute_child = subprocess.Popen._execute_child
_SIGNATURE = inspect.signature(_execute_child)


SANDBOXED = {
    name: os.environ[name] for name in (*HOMES, "DBUS_SESSION_BUS_ADDRESS", "DBUS_SYSTEM_BUS_ADDRESS")
}


def restore():
    """Point everything back into the sandbox after a test that did not."""
    os.environ.update(SANDBOXED)
    for name in ("WAYLAND_DISPLAY", "DISPLAY"):
        os.environ.pop(name, None)


def moved():
    """The sandboxed variables a test changed and did not put back (monkeypatch puts them back)."""
    return sorted(
        name
        for name in (*HOMES, "DBUS_SESSION_BUS_ADDRESS", "DBUS_SYSTEM_BUS_ADDRESS")
        if str(SANDBOX) not in os.environ.get(name, "")
    ) + sorted(name for name in ("WAYLAND_DISPLAY", "DISPLAY") if name in os.environ)


def _is_stand_in(path):
    real = os.path.realpath(path)
    return any(real.startswith(os.path.realpath(base) + os.sep) for base in (tempfile.gettempdir(), SANDBOX))


def _guarded_execute_child(self, *args, **kwargs):
    bound = _SIGNATURE.bind(self, *args, **kwargs).arguments
    argv = bound["args"]
    argv = [argv] if isinstance(argv, (str, bytes, os.PathLike)) else list(argv)
    program = os.fsdecode(bound.get("executable") or argv[0])
    if os.path.basename(program) in REAL_PROGRAMS:
        env = bound.get("env")
        found = shutil.which(program, path=(env or os.environ).get("PATH", os.defpath))
        if found and not _is_stand_in(found):
            STARTED.append(" ".join(os.fsdecode(a) for a in argv))
            raise PermissionError(f"A test may not run the real {found}")
    return _execute_child(self, *args, **kwargs)


subprocess.Popen._execute_child = _guarded_execute_child
