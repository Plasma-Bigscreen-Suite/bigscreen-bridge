"""The integration level: the Home Assistant integration, a separate repository, against the real bridge."""

import os
import sys
from pathlib import Path

import pytest

INTEGRATION = Path(
    os.environ.get("BIGSCREEN_INTEGRATION", Path(__file__).resolve().parents[3] / "ha-bigscreen-bridge")
)
if not (INTEGRATION / "custom_components/bigscreen_bridge/manifest.json").is_file():
    raise pytest.UsageError(f"Check out ha-bigscreen-bridge at {INTEGRATION} or set BIGSCREEN_INTEGRATION")
sys.path.insert(0, str(INTEGRATION))

from ha_helpers import cameras, coordinator  # noqa: E402, F401
