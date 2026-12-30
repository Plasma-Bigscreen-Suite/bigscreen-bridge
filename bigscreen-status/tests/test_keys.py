"""Bridge Status: every key pressed against a stand-in bridge, in a container with Plasma.

Builds the `plasma` stage of tests/integration/tv and the test image in bigscreen-status/tests,
then runs bigscreen-status/tests/run.sh in it (Qt Quick Test, offscreen, a private session bus
per file; KDE Bigscreen UI built at the suite's pin, and hidden for the missing-module test), and
the whole screen against the real bridge's interfaces (bridge_service.py, the bridge's source
mounted, its runtime from requirements-tv.txt). Needs Docker. Part of the bridge's integration
level in CI. TV_DOCKERFILE and STATUS_DOCKERFILE name other Dockerfiles for the two images.
"""

import os
import subprocess
from pathlib import Path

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


def image():
    base = os.environ.get("TV_DOCKERFILE", "tests/integration/tv/Dockerfile")
    docker("build", "-q", "-f", base, "--target", "plasma", "-t", "bigscreen-plasma", "tests/integration/tv")
    # The repository is a second build context: the image installs the TV's runtime lock.
    tests = "bigscreen-status/tests"
    file = os.environ.get("STATUS_DOCKERFILE", f"{tests}/Dockerfile")
    docker("build", "-q", "-f", file, "--build-context", "repo=.", "-t", "bigscreen-status-test", tests)


def docker(*args, timeout=1500):
    result = subprocess.run(
        ["docker", *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout, check=False
    )
    assert result.returncode == 0, f"docker {args[0]} failed:\n{result.stdout}{result.stderr}"
    return result.stdout


def test_every_bridge_status_key_works_against_a_stand_in_bridge():
    image()
    output = docker(
        "run", "--rm",
        "-v", f"{ROOT / 'bigscreen-status'}:/status:ro",
        "-v", f"{ROOT / 'bigscreen-bridge/src'}:/bridge-src:ro",
        "bigscreen-status-test",
    )  # fmt: skip
    for name in FILES:
        assert f"ok   {name}" in output, output
    assert "ok   self-test with the library exits 0" in output, output
    assert "ok   self-test without the library exits 1" in output, output
    assert "ok   --shot draws the screen at 1920x1080" in output, output
    assert "FAIL" not in output, output
