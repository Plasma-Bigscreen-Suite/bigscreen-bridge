# Now playing and Sendspin status Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The bridge records Sendspin's health and what is playing on the TV; Home Assistant shows both.

**Architecture:** A new `sendspin.py` monitor reads `/proc/net/tcp*`, Couchside's settings and the Sendspin log on the slow poll. A new `now_playing.py` picks what is playing from the snapshot. `Bridge.snapshot()` adds `sendspin` and `now_playing`; the integration reads them in the main player and new sensors.

**Tech Stack:** Python 3.12+ (bridge), Home Assistant custom integration, pytest.

**Spec:** `docs/superpowers/specs/2026-12-04-now-playing-and-sendspin-design.md`

## Global Constraints

- New snapshot keys are optional: an integration without them and a bridge without them keep working.
- Sendspin stays read-only; no transport control is added for it.
- Only `sendspin_port` is read from Couchside's settings.
- Text from the log goes through `Recorder.scrub` before it leaves the bridge.
- Ruff (`ruff check`, `ruff format --check`) passes in both repositories.
- Run tests with `PYTHONPATH=bigscreen-bridge/src .venv/bin/python -m pytest` (the venv's editable install points at an old path).

## Review Focus

- Log file missing, truncated or not UTF-8: status is computed from sockets alone, no exception.
- `/proc/net/tcp6` absent (IPv6 disabled): IPv4 table alone is used.
- Settings file missing or `sendspin_port` not an int in 1–65535: port 8937.
- A playing title longer than 255 characters: the Now playing sensor state is truncated.
- Position advancing while playing must not push a new snapshot every poll (`significant()` steadies `now_playing`).

---

### Task 1: Sendspin MPRIS metadata

**Files:** Modify `bigscreen-bridge/src/bigscreen_bridge/mpris.py`; Test `tests/test_sendspin.py`

**Produces:** `media_state(props, rich=False) -> dict`; with `rich=True` adds `artist`, `album`, `album_artist`, `genre` (MPRIS lists joined with ", ", each ≤ 512 chars) and `image_url` (only `http://`/`https://`, ≤ 2048). `_read` passes `rich=(identity == "Sendspin")`.

- [ ] Tests: `test_sendspin_media_keeps_music_metadata` (lists joined, `file://` art dropped), `test_other_players_stay_title_only`.
- [ ] Implement, run, pass.

### Task 2: Sendspin monitor

**Files:** Create `bigscreen-bridge/src/bigscreen_bridge/sendspin.py`; Test `tests/test_sendspin.py`

**Produces:**
- `parse_sockets(text: str, port: int) -> tuple[bool, list[str]]` — (listening, peer addresses of ESTABLISHED sockets), for `/proc/net/tcp` and `tcp6` formats.
- `parse_log(text: str) -> dict` — `{"pairing": None|"required"|"failed", "pairing_code", "pairing_error", "lines": last 20, "last_line"}`; events after the last "Starting Sendspin daemon" only (patterns from Couchside's `sendspin/pairing.py`).
- `class SendspinMonitor(root: Path, proc: Path = Path("/proc"), player=lambda: None)`; `async refresh() -> dict`; `.state` with `status, listening, port, music_assistant_connected, server_address, pairing_code, last_log, available`; `.lines`.
- Status: not listening → `not_running`; pairing failed → `pairing_failed`; code pending → `pairing_required`; connected → `connected`; else `waiting_for_server`. A code stops counting as pending once the Sendspin player (from `player()`) has been seen playing or paused after it appeared.
- Logs INFO on listening/connected transitions.

- [ ] Tests: socket parser (v4 + v6, listen vs established, other ports ignored), log parser (stale code before restart ignored, failure clears code), monitor with tmp files (missing files, bad port, each status, code resolved by playback).
- [ ] Implement, run, pass.

### Task 3: Snapshot, now playing, diagnostics, wiring

**Files:** Create `bigscreen-bridge/src/bigscreen_bridge/now_playing.py`; Modify `server.py`, `diagnostics.py`, `docs/protocol.md`; Test `tests/test_sendspin.py`

**Produces:**
- `choose(snapshot: dict) -> dict | None` — `{app, state, title, artist, album, album_artist, genre, image_url, position, duration}`; candidates are apps with `media` (native) and MPRIS sessions (skip `app:` ids); focused playing > any playing (buffering counts) > focused paused > None.
- `snapshot["sendspin"]` (monitor state + `player` + `stream_active`) when `bridge.sendspin` is set; `snapshot["now_playing"]` always.
- `significant()` steadies `now_playing` and `sendspin.player.media`.
- Diagnostics `sendspin` section with scrubbed `lines`.
- `serve()` creates the monitor and refreshes it on the slow poll.

- [ ] Tests: choose() ordering cases; snapshot has `now_playing` None on an idle bridge; `sendspin` present with a fake monitor; diagnostics lines scrubbed.
- [ ] Implement, run full suite, pass.

### Task 4: Home Assistant

**Files:** Modify `media_player.py`, `sensor.py`, `binary_sensor.py` in `../ha-bigscreen-bridge/custom_components/bigscreen_bridge`; Test `tests/test_homeassistant.py`

- Main player `_target`: `now_playing.app` when it is a known app, else focused app. Couchside without a Music Assistant entity uses `now_playing` as its media (state, title, artist, album, image, position, duration; content type music), no controls.
- Sensors: `playing_app` ("Playing app": app name, "Other player", or "Nothing playing"; None on older bridge), `now_playing` ("Now playing": title ≤ 255, attributes). Diagnostic, only when `sendspin` is reported: `sendspin` enum sensor, `sendspin_connection` (connectivity), `sendspin_stream` (running).

- [ ] Tests: main player shows Sendspin song while Stremio is focused and Couchside closed; MA entity still preferred; sensors values; no Sendspin entities on a bridge without the key.
- [ ] Implement, run full suite + ruff in both repos, pass.
