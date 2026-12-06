"""The Update card's key tests use update states that the real bridge produces."""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_the_stand_in_bridge_serves_real_update_states():
    spec = importlib.util.spec_from_file_location(
        "make_update_states", ROOT / "bigscreen-status/tools/make_update_states.py"
    )
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    served = json.loads((ROOT / "bigscreen-status/tests/update_states.json").read_text())
    assert served == tool.states()
    phases = {name: (state["running"], state["phase"]) for name, state in served.items()}
    assert phases["starting"] == (True, "starting") and phases["installing"] == (True, "installing")
    assert served["available"]["available"] is True and served["up_to_date"]["available"] is False
    assert served["never_checked"]["available"] is None
