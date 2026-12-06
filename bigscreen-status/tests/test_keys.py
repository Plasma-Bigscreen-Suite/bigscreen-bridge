"""Bridge Status: every key pressed against a stand-in bridge, in a container with Plasma.

Builds the `plasma` stage of tests/integration/tv and the test image in bigscreen-status/tests,
then runs bigscreen-status/tests/run.sh in it (Qt Quick Test, offscreen, a private session bus
per file). Needs Docker. Part of the bridge's integration level in CI.
"""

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
)


def docker(*args, timeout=1500):
    result = subprocess.run(
        ["docker", *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout, check=False
    )
    assert result.returncode == 0, f"docker {args[0]} failed:\n{result.stdout}{result.stderr}"
    return result.stdout


def test_every_bridge_status_key_works_against_a_stand_in_bridge():
    docker("build", "-q", "--target", "plasma", "-t", "bigscreen-plasma", "tests/integration/tv")
    docker("build", "-q", "-t", "bigscreen-status-test", "bigscreen-status/tests")
    output = docker("run", "--rm", "-v", f"{ROOT / 'bigscreen-status'}:/status:ro", "bigscreen-status-test")
    for name in FILES:
        assert f"ok   {name}" in output, output
    assert "FAIL" not in output, output
