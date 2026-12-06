"""The TV installer: scripts/install-tv.sh and install.sh, through tests/test_install.sh.

The shell test runs them against a throwaway HOME with stub systemctl, venv and pip, and a fake
release served from file:// URLs; nothing is installed on the machine and nothing is fetched.
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_the_installer_installs_updates_and_refuses_a_bad_release():
    # The shell test runs `python3` from PATH: make that the interpreter running these tests,
    # which has the bridge's dependencies.
    path = os.pathsep.join([str(Path(sys.executable).parent), os.environ["PATH"]])
    result = subprocess.run(
        ["sh", "tests/test_install.sh"],
        cwd=ROOT,
        env={**os.environ, "PATH": path},
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "install-tv.sh: all checks passed" in result.stdout, output
    assert "install.sh: all checks passed" in result.stdout, output
    assert "FAIL" not in output
