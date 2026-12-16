"""When the bridge places a new speaker hold: the decision alone, before any file is written."""

import pytest
from bigscreen_bridge.adapters import APPS, VIDEO_APPS
from bigscreen_bridge.speaker_hold import HOLD_SECONDS, REWRITE_SECONDS, SpeakerHold


def test_the_video_apps_are_the_three_players_of_video():
    assert VIDEO_APPS == ("stremio", "flimmer", "vacuumtube")
    assert set(VIDEO_APPS) == {app.id for app in APPS} - {"couchside"}


def test_the_timing_fits_couchside_s_limit():
    # Couchside honours a hold at most 120 s ahead; a rewrite every 20 s keeps 40 s in hand.
    assert REWRITE_SECONDS < HOLD_SECONDS <= 120


@pytest.mark.parametrize(
    ("before", "active", "placing"),
    [
        (None, "stremio", True),
        (None, "flimmer", True),
        (None, "vacuumtube", True),
        (None, "couchside", False),
        (None, None, False),
        ("stremio", "stremio", False),
        ("stremio", "vacuumtube", False),  # still held, only the reason changes
        ("flimmer", None, False),
    ],
)
def test_only_a_video_app_coming_to_the_front_places_a_hold(before, active, placing):
    hold = SpeakerHold(root="/nonexistent")
    hold.reason = before
    assert hold.placing(active) is placing
