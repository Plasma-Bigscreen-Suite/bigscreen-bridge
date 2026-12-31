"""Bridge Status: every key pressed against a stand-in bridge, in a container with Plasma.

Runs bigscreen-status/tests/run.sh in the image of the `status` stage of
tests/integration/tv/Dockerfile (Qt Quick Test, offscreen, a private session bus per file; KDE
Bigscreen UI built at the suite's pin, and hidden for the missing-module test), and the whole screen
against the real bridge's interfaces (bridge_service.py, the bridge's source mounted, its runtime
from requirements-tv.txt). Needs Docker. CI_IMAGE names an image that is built already, as in CI's
integration level, which this is part of; without it the stage is built here.
"""

import os
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FILES = (
    "tst_live.qml",
    "tst_live_back.qml",
    "tst_update.qml",
    "tst_nostatus.qml",
    "tst_absent.qml",
    "tst_fixtures.qml",
    "qml-missing/tst_missing_module.qml",
    "qml-integration/tst_bridge_flow.qml",
)


def image(timed):
    """The name of the tests' image, built here unless the job did."""
    if ready := os.environ.get("CI_IMAGE"):
        return ready
    file, name = "tests/integration/tv/Dockerfile", "bigscreen-status-test"
    timed("the build of the image", "build", "-q", "-f", file, "--target", "status", "-t", name, ".")
    return name


def docker(*args, timeout=1500):
    result = subprocess.run(
        ["docker", *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout, check=False
    )
    assert result.returncode == 0, f"docker {args[0]} failed:\n{result.stdout}{result.stderr}"
    return result.stdout


@pytest.mark.parametrize(
    "version,venv",
    [
        ("3.12", "/opt/bridge"),
        pytest.param(
            "3.15",
            "/opt/bridge-fedora",
            marks=pytest.mark.skipif("neon" in os.environ.get("TV_DOCKERFILE", ""), reason="Fedora's Python"),
        ),
    ],
)
def test_every_bridge_status_key_works_against_a_stand_in_bridge(capfd, version, venv):
    def timed(what, *args):
        """docker(), with its duration in the log, where pytest hides the rest of a passing test."""
        started = time.monotonic()
        output = docker(*args)
        with capfd.disabled():
            print(f"\nBridge Status: {what} took {time.monotonic() - started:.0f} s")
            print("".join(line for line in output.splitlines(True) if line.startswith("ok ")), end="")
        return output

    output = timed(
        "the tests' container",
        "run", "--rm",
        "-v", f"{ROOT / 'bigscreen-status'}:/status:ro",
        "-v", f"{ROOT / 'bigscreen-bridge/src'}:/bridge-src:ro",
        "-e", f"BRIDGE_PYTHON={venv}/bin/python",
        image(timed),
    )  # fmt: skip
    assert f"The bridge's side: Python {version}." in output, output
    for name in FILES:
        assert f"ok   {name}" in output, output
    assert "ok   self-test with the library exits 0" in output, output
    assert "ok   self-test without the library exits 1" in output, output
    assert "ok   --shot draws the screen at 1920x1080" in output, output
    assert "FAIL" not in output, output
