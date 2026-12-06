"""Generate tests/update_states.json: the snapshot's `update` object in every state the Update card
shows, for the stand-in bridge of the key tests (tests/fake_status.py).

Nothing here is invented: each state is the real `update_control.describe()` of an updater record
as `update.py` writes it. tests/component/test_status_update_states.py fails if the file drifts.

Run from the repository root:
    .venv/bin/python bigscreen-status/tools/make_update_states.py
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bigscreen-bridge" / "src"))

from bigscreen_bridge.update_control import describe  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "tests" / "update_states.json"
NOW = 1_794_933_720.0  # 2026-11-17T16:42:00Z, the fixtures' clock (tools/make_fixtures.py)
URL = "https://github.com/Plasma-Bigscreen-Suite/bigscreen-bridge/releases/tag/v0.5.1"
STABLE = {"channel": "stable", "auto": True}
CHECKED = {"checked_at": NOW - 180, "check_error": None}


def last(outcome, message, version="0.5.1"):
    return {"last": {"outcome": outcome, "version": version, "from": "0.5.0", "message": message, "at": NOW - 900}}


# name: (updater record, unit active, seconds since the bridge asked systemd to start it)
RECORDS = {
    "never_checked": ({}, False, None),
    "up_to_date": ({**CHECKED, "latest": "0.5.0", "release_url": URL.replace("0.5.1", "0.5.0")}, False, None),
    "available": ({**CHECKED, "latest": "0.5.1", "release_url": URL}, False, None),
    "starting": ({**CHECKED, "latest": "0.5.1", "release_url": URL}, False, 2),
    "checking": ({**CHECKED, "latest": "0.5.1", "release_url": URL, "phase": "checking"}, True, None),
    "waiting": (
        {**CHECKED, "latest": "0.5.1", "release_url": URL, "phase": "waiting", "target": "0.5.1"},
        True,
        None,
    ),
    "installing": (
        {**CHECKED, "latest": "0.5.1", "release_url": URL, "phase": "installing", "target": "0.5.1"},
        True,
        None,
    ),
    "updated": (
        {**CHECKED, "latest": "0.5.0", "release_url": URL, **last("updated", "Updated 0.4.1 -> 0.5.0", "0.5.0")},
        False,
        None,
    ),
    "rolled_back": (
        {
            **CHECKED,
            "latest": "0.5.1",
            "release_url": URL,
            **last(
                "rolled_back",
                "Update to 0.5.1 failed (the bridge did not become healthy); rolled back to 0.5.0",
            ),
        },
        False,
        None,
    ),
    "failed": (
        {
            **CHECKED,
            "latest": "0.5.1",
            "release_url": URL,
            **last("failed", "Update to 0.5.1 failed (Checksum mismatch for bigscreen-bridge-0.5.1.tar.gz); nothing was changed"),
        },
        False,
        None,
    ),
    "check_failed": (
        {"checked_at": NOW - 60, "check_error": "GitHub unreachable (URLError)"},
        False,
        None,
    ),
}


def states():
    found = {}
    for name, (record, active, asked) in RECORDS.items():
        found[name] = describe(record, "0.5.0", STABLE, active, None if asked is None else NOW - asked, NOW)
    return found


def main():
    OUT.write_text(json.dumps(states(), indent=2) + "\n")
    print(f"wrote {len(RECORDS)} update states to {OUT}")


if __name__ == "__main__":
    main()
