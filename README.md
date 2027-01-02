# Couchloom Bridge

> **Independent project:** Couchloom Bridge is part of the [Couchloom](https://github.com/Plasma-Bigscreen-Suite), an unofficial, independent project for Linux television setups. It is not affiliated with or endorsed by KDE. Existing repository, release, package, command and service identifiers remain unchanged during the naming transition.

KDE Plasma 6 Bigscreen / Home Assistant integration: an app launcher and window
controller, typed deep links into Couchside, Stremio TV, Flimmer and VacuumTube, and
native Home Assistant media players. Stremio, Flimmer and VacuumTube report playback
and accept player commands; Couchside navigation keeps Music Assistant in charge of
playback.

- [Repository implementation map](docs/implementation-map.md): pinned upstream source audit, exact files, phases and gates.
- [Protocol contract](docs/protocol.md): authenticated WebSocket, request IDs and capability rules.
- [Verification record](docs/verification.md): tested behavior and remaining work.

## Current behavior

The user service monitors Plasma 6 KWin windows over the session bus and publishes
active app changes over an authenticated WebSocket. It matches Flatpak desktop IDs,
focuses existing windows, and uses fresh KWin snapshots and verified application
control endpoints for launch decisions. Unpatched apps are not launched when
a Flatpak process is already present. Patched Couchside can start its UI alongside
its independent Sendspin background process. Launch waits for an actual KWin window;
focus waits for KWin to confirm activation. Unsupported content fails before any
app launch. Requests carry IDs and acknowledgements.

Home Assistant connects through a UI config flow and creates one native
`MediaPlayerEntity` for the device (it follows the active app) plus dedicated Stremio,
Flimmer and YouTube players when those apps are installed. The device player supports
source selection, `play_media` with typed content IDs, and browsing installed apps and
Flimmer channels. It also owns what belongs to the TV rather than to one app: volume
and mute act on the system audio sink, and turn off/on switch the display through
DPMS (not CEC, so the TV's own power state is unknown). App players keep their own
volume where the app has one (VacuumTube). Play, pause, stop and seek are advertised
only while the app reports them. No duplicate Couchside playback entity is created;
Music Assistant remains the music playback controller.

State is pushed, not polled: patched Couchside, Stremio and Flimmer emit a
`StateChanged` signal and MPRIS players emit their own, so the bridge re-reads only
what changed. VacuumTube's socket has no notifications, so the bridge follows the
MPRIS player Chromium already publishes for it: a signal from that player triggers a
socket read, which stays the source of the video ID and acknowledgements. Without that
player (or before Leanback is ready) the socket is read every 2 seconds. Display,
logind and PipeWire state are read every 10 seconds. Clients are
sent a new snapshot only when something other than the playback clock changed.

The bridge also reports Glance (overlays), Ambient (screensaver) and Assist (voice
assistant) when they run, forwards validated commands to them, pauses and resumes
playback around their full-screen surfaces (media interruptions), and sends events
derived from their state to clients. Programs on the TV can use the same interruptions
and a small set of commands over the session bus. See the protocol's
[Components](docs/protocol.md#components-glance-ambient-and-assist) section; this has
been tested against stand-in components, not yet with the components on a TV.
While a Dolby Vision film has the whole display, the bridge gets the desktop back for
interruptions and for another application, and reports the television as on; see
[A film that has the whole display](docs/protocol.md#a-film-that-has-the-whole-display).
How an overlay comes, changes and goes (and why it went) is described in
[An overlay's life](docs/protocol.md#an-overlays-life).

The TV's loudness is set on the TV or receiver and on the default sink, so the bridge keeps
each application's own playback stream at 100%: at start, whenever Assist goes back to idle,
and for each new stream, it sets any stream that is not at 100% to 100% (never while Assist is
listening or answering, and never a stream's mute). A volume changed by hand in between stays
until the next of those moments. `"reset_app_volumes": false` in `config.json` turns this off;
see [Application volumes](docs/protocol.md#application-volumes).

## Install the KDE bridge

Requirements: Plasma 6 graphical user session, Flatpak, Python >=3.12 with venv
and pip, `curl`, network access to install Python dependencies. No root access
required. Run **on the TV as its desktop user**:

```sh
curl -fsSL https://github.com/Plasma-Bigscreen-Suite/bigscreen-bridge/releases/latest/download/install.sh | sh
systemctl --user status bigscreen-bridge
curl http://127.0.0.1:8765/health
```

Options go after `sh -s --`:

| Option | Effect |
| --- | --- |
| `--prerelease` | install the newest release including pre-releases, and keep following them |
| `--stable` | go back to stable releases only |
| `--version 0.3.0` | install that release |
| `--no-auto-update` | install, but turn the nightly update off |

`install.sh` downloads the release, checks it against the release's `SHA256SUMS`,
unpacks it to `~/.local/share/bigscreen-bridge/releases/<version>` and runs its
`scripts/install-tv.sh`. From a checkout, `./scripts/install-tv.sh` does the same
for the working tree. Running either again upgrades in place.

Configuration is private at `~/.config/bigscreen-bridge/config.json`. It contains a
persistent device UUID, generated token, name, bind address, port, monitor path and
update settings. The installer preserves existing config and paired clients and
restarts the user service on upgrades. Each version gets its own venv under
`~/.local/share/bigscreen-bridge/venvs/`; `venv` links to the current one and the
previous one is kept. The service starts with the graphical session. User lingering
alone cannot provide a working KWin session before login.

### Updates

`bigscreen-bridge-update.timer` checks GitHub once a night (03:00, plus up to an
hour of random delay; a missed run happens at the next boot). It installs a newer
release only when nothing is playing: while any app or MPRIS player is playing it
checks again every 10 minutes, for up to 4 hours, then tries the next night. After
the restart it waits up to 60 s for `/health`; if the new version never becomes
healthy it links `venv` back to the previous version and restarts that. Settings in
`config.json`:

```json
"update": {"channel": "stable", "auto": true}
```

`"channel": "prerelease"` also takes pre-releases (only older `rc` releases exist;
every release is now a stable one). `"auto": false` only reports.

To update by hand, three ways lead to the same updater (same release source, checksum check,
health check and rollback):

- **On the TV**: Bridge Status → the **Update** card: "Update now" and "Check now". While
  something plays it asks first.
- **In Home Assistant**: the bridge's `update` entity (Settings → Updates); Install is the
  confirmation, so it goes ahead during playback.
- **At a shell on the TV** (the installer links `bigscreen-bridge` into `~/.local/bin`):

```sh
bigscreen-bridge update --check                    # what an update would do; changes nothing
bigscreen-bridge update                            # update now, even during playback; follows it
journalctl --user -u bigscreen-bridge-update       # what the updater did
```

`bigscreen-bridge update` starts `bigscreen-bridge-update.service` through systemd and follows it;
Ctrl+C stops following, not the update. A manual update installs even with `"auto": false` and
retries a release that failed before. If the nightly run is waiting for playback to stop, a manual
update makes it go ahead within seconds. The long forms still work:

```sh
~/.local/share/bigscreen-bridge/venv/bin/bigscreen-bridge-update --check   # what it would do
~/.local/share/bigscreen-bridge/venv/bin/bigscreen-bridge-update --now     # update now, even during playback
```

### Releases

CI comes from [shreyasajj/ci](https://github.com/shreyasajj/ci). Every push to `main`
that passes CI (`report / CI passed`) is released as the next `vX.Y.Z`, computed from
the commit messages since the last tag (`feat:` minor, `feat!:` major, anything else
patch), with `bigscreen-bridge-X.Y.Z.tar.gz`, `install.sh` and `SHA256SUMS` attached.
The version is stamped into the archive only; `pyproject.toml`'s version is not
bumped by hand. Dependabot updates, security fixes included, merge themselves once
CI passes and so are released the same way.

Lock files: CI installs only `requirements-test.txt` (Python 3.12) and
`requirements-test-ha.txt` (Python 3.14, also used by the integration's CI), compiled
with hashes for Linux from the `.in` files; Dependabot keeps them up to date. After
changing an `.in` file:

```sh
uv pip compile --python-version 3.12 --python-platform x86_64-manylinux_2_28 --generate-hashes \
  --strip-extras -o requirements-test.txt requirements-test.in
uv pip compile --python-version 3.14.2 --python-platform x86_64-manylinux_2_28 --generate-hashes \
  --strip-extras -o requirements-test-ha.txt requirements-test-ha.in
```

The TV installs only `requirements-tv.txt`: the bridge's runtime dependencies (with MQTT)
and setuptools, at the versions `requirements-test.txt` pins, with their hashes.
`scripts/install-tv.sh` installs it with `--require-hashes`, then the bridge with `--no-deps`,
so a fresh install and every automatic update get exactly what CI tested, on Python 3.12 and on
3.15; a download whose hash is not in the lock, or a version this Python cannot load, fails the
install and the previous venv stays in use. The lock ships
inside the release archive. `tests/unit/test_runtime_lock.py` fails when it no longer matches
`pyproject.toml` or `requirements-test.txt`; Dependabot does not regenerate it, so after any
change to those (or to `requirements-tv.in`) run, after the commands above:

```sh
uv pip compile --python-version 3.12 --python-platform x86_64-manylinux_2_28 --generate-hashes \
  --strip-extras -c requirements-test.txt -o requirements-tv.txt requirements-tv.in
```

### Pairing

Open **Bridge Status** from the Bigscreen launcher (the installer adds it). Until a client has paired, its Pairing card
shows a code such as `7KQ4-MXD2`; type it into Home Assistant. The code lasts five
minutes, works once, and is exchanged for that client's own token (stored on the TV
only as a hash in `~/.config/bigscreen-bridge/clients.json`). After that the code
disappears; press OK on the Pairing card for a new one when pairing another client.
The config file's `token` keeps working.

```sh
~/.local/share/bigscreen-bridge/venv/bin/bigscreen-bridge-clients list
~/.local/share/bigscreen-bridge/venv/bin/bigscreen-bridge-clients revoke <id>   # takes effect at once
```

The installer binds port 8765 to LAN interfaces; restrict it to your trusted LAN.
The bridge also serves TLS on port 8766 with its own certificate (`tls.crt` and
`tls.key` in `~/.config/bigscreen-bridge/`), which Home Assistant pins by fingerprint
once its integration supports it; port 8765 stays plaintext for older integrations,
so bearer tokens from those still cross the LAN in clear. Deleting the certificate
files makes the bridge create new ones, and a pinned Home Assistant then asks to pair
again. Change `host` to `127.0.0.1` if using a local proxy.
Browser-origin connections are rejected. Never put the token in a URL or automation.
After changing config: `systemctl --user restart bigscreen-bridge`.

The bridge runs outside Flatpak and does not require broad sandbox overrides. Each
patched app owns exactly one session-bus name (`--own-name=<app>.Control`);
VacuumTube instead gets `xdg-run/bigscreen-bridge` for its private socket.

Run live smoke tests with the private token read locally, never printed:

```sh
~/.local/share/bigscreen-bridge/venv/bin/python scripts/smoke-tv.py
# Also activate each existing target window (may affect app pause-on-blur behavior):
~/.local/share/bigscreen-bridge/venv/bin/python scripts/smoke-tv.py --focus
```

The focus test restores the initial app if it belongs to the four target apps.
If another app initially has focus, the last tested target remains focused.

`scripts/smoke-music-autopause.py` checks that Sendspin's music pauses when another
player starts (switch on) and keeps playing when the switch is off, then restores
both. It needs a track loaded in Sendspin. `--player vlc` uses a silent file in VLC;
the default opens a YouTube video in VacuumTube.

Uninstall the bridge without touching app data:

```sh
systemctl --user disable --now bigscreen-bridge bigscreen-bridge-update.timer
rm ~/.config/systemd/user/bigscreen-bridge.service ~/.config/systemd/user/bigscreen-bridge-update.*
rm ~/.local/share/applications/bigscreen-status.desktop
systemctl --user daemon-reload
```

The config and installation stay in place until explicitly removed. The persistent
KWin monitor is unloaded during normal service shutdown; restarting the bridge also
replaces an old monitor after an unexpected crash.

### LED lights

When LedFx or HyperHDR runs on the TV, the bridge reports it and Home Assistant gets:
- **LedFx:** a light per virtual (on/off, brightness, colour, effect), a playing or
  paused switch, its scenes, and how many devices are online;
- **HyperHDR:** a light per instance, its output, and its grabber.

Both show on the Bridge Status screen's **Lights** card. Everything stays on
localhost; see [docs/protocol.md](docs/protocol.md#led-lights-ledfx-and-hyperhdr)
for the config keys and commands.

## Show a camera on the television

Home Assistant's **Camera on screen** select (or the `bigscreen_bridge.show_overlay`
action with `camera_entity`) sends a camera to Glance through the bridge. The bridge
checks the request and forwards it as one `show`. Glance accepts camera addresses only
from origins it trusts: the first time it refuses Home Assistant's address, the bridge
passes the refused origin back (`error.origin`, see [docs/protocol.md](docs/protocol.md)),
Home Assistant says which address to allow, and the television offers **Allow Home
Assistant at <address>** first in Glance Settings → Sources. The trust is given only on
the television; the bridge never changes Glance's settings. The integration's README has
the steps.

## Install the Home Assistant integration

The integration lives in its own repository,
[ha-bigscreen-bridge](https://github.com/Plasma-Bigscreen-Suite/ha-bigscreen-bridge), checked out
next to this one (`../ha-bigscreen-bridge`). Install it with HACS by adding that
repository as a custom repository of type Integration (HACS needs it to be public),
or copy its `custom_components/bigscreen_bridge` directory into your HA configuration
directory so that `/config/custom_components/bigscreen_bridge/manifest.json` exists.
Restart HA after installing the custom integration. A bridge on the same network
segment is then offered under **Settings → Devices & services → Discovered**; only
the private token from the TV config is asked for. Otherwise use **Add integration →
Bigscreen Bridge** and enter the address, for example `http://tv.local:8765`, and
the token. An expired
or changed token can be updated through HA's reauthentication flow.

Port 8765 is the bridge address, not Home Assistant's port.
The integration has only been run in a temporary Home Assistant started by
`scripts/smoke-homeassistant.py`; it has not been installed in a real HA instance yet.

Each bridge's stored UUID identifies its HA device independently of its IP address.
Configure each TV separately. A changed UUID is treated as another device.

Discovery: the bridge registers `_bigscreen-bridge._tcp` with the TV's Avahi daemon
(device ID, name and protocol only; never the token) unless it listens on loopback
or `"discovery": false` is set in its config. mDNS does not cross VLANs, so Home
Assistant on another subnet needs the manual address or an mDNS reflector. A
discovered TV that changes address is followed automatically.

Media browsing lists Flimmer channels, the Music Assistant library through
Couchside (playlists, albums, artists, tracks) and Stremio's stored library. The
app has to be running. Opening a Couchside item navigates the UI; playback stays
with Music Assistant. YouTube has no browsable library: Leanback offers no local
catalogue to read, so only typed video, playlist and search links work there.

### Optional MQTT transport

The TV installer installs it (aiomqtt is in `requirements-tv.txt`); elsewhere install with
`pip install ".[mqtt]"`. Then add to
`~/.config/bigscreen-bridge/config.json`:

```json
"mqtt": {"host": "broker.local", "port": 1883, "username": "", "password": "",
         "tls": false, "base_topic": "bigscreen", "commands": false}
```

Under `bigscreen/<device_id>/` the bridge publishes retained `availability`
(`online`/`offline`, also its last will) and retained `state` (the WebSocket
snapshot). With `"commands": true` it accepts the same JSON requests on `command`
and answers on `response` with the request ID. Anyone who may publish on the broker
can then control the TV, so leave commands off unless the broker is access-controlled.
This creates no Home Assistant entities and is independent of Stremio TV's own MQTT
link, which is unchanged.

## Examples

Use the entity ID assigned by your HA installation:

```yaml
action: media_player.select_source
target:
  entity_id: media_player.media_ser
data:
  source: Stremio TV
```

```yaml
action: media_player.play_media
target:
  entity_id: media_player.media_ser
data:
  media_content_type: app
  media_content_id: flimmer
```

Valid app IDs: `couchside`, `stremio`, `flimmer`, `vacuumtube`.
See [automation examples](examples/automations.yaml).
Typed deep links for every app are described in the sections below and in the
[contract](docs/protocol.md). Existing Stremio MQTT configuration and messages are
untouched.

## Develop and test

```sh
python3.14 -m venv .venv
.venv/bin/pip install -e '.[test,ha-test]'
.venv/bin/pytest -q
.venv/bin/ruff check bigscreen-bridge tests ../ha-bigscreen-bridge/custom_components
```

The tests are in three levels. `tests/unit` (pure logic) and `tests/component` (one part of
the bridge against stand-ins: a private session bus, loopback servers, stub processes; and
the installer, `tests/test_install.sh`, run by `test_installer.py`) run on the TV's Python
3.12 with `.[test]`: `pytest -q tests/unit tests/component`. `tests/integration` runs the
Home Assistant integration against the real bridge; it needs Python 3.14, `.[test,ha-test]`
and the `ha-bigscreen-bridge` checkout next to this one (or `BIGSCREEN_INTEGRATION` pointing
at another checkout). A bare `pytest` collects all three. The Bridge Status key test,
`pytest bigscreen-status/tests/test_keys.py`, needs Docker and belongs to the integration
level in CI; it builds KDE Bigscreen UI, which the screen needs and the bridge does not, at the
suite's pinned commit inside its container ([bigscreen-status/README.md](bigscreen-status/README.md#tests)).

CI runs every level through the shared `python.yml`: jobs `ci` (unit, component) and
`integration` on Python 3.14 (`scripts/ci-install.sh` installs the lock and checks out the
integration: a same-named branch, else the one in `.github/ha-integration-ref`, else `main`)
and jobs `py312` on the TV's Python 3.12 and `py315` on Python 3.15 (unit, component and
`tests/upgrade`, which installs v0.16.0 and updates it, fetching both from GitHub and PyPI). It requires 100% combined line
coverage of `bigscreen-bridge/src/bigscreen_bridge` over the three levels.

HA contract tests use Home Assistant 2026.11.2, which needs Python 3.14.2 or later
(earlier pins carry security advisories). The `ha-test` extra installs nothing on
older Pythons. Passing these tests does not prove compatibility with a particular HA host.
Ignored `upstream/` checkouts are source audit references only. The application
changes for Couchside and Stremio TV are on those repositories' main branches. For
VacuumTube and Flimmer, whose upstreams are not ours, they live on the
`bigscreen-bridge` branch of the repository listed in
[config/repositories.json](config/repositories.json), and `patches/` is an export of
those branches. Regenerate it with `python3 scripts/export-patches.py` (or verify it
with `--check`) and never edit a patch by hand. Do not mistake source inspection or
simulated protocol tests for live media playback validation.

## Couchside phase 5

Implemented on the `bigscreen-bridge` branch of the Couchside repository and
installed on the TV. Rebuild from a checkout of that branch with:

```sh
./scripts/deploy-couchside.sh /path/to/couchside-checkout
```

The patched app is single-instance and exposes a narrow, UI-only D-Bus endpoint.
The bridge can open Now Playing, search or a resolved track, album, artist or
playlist in that instance. If closed, it can launch the UI even while the separate
Sendspin process remains active. `couchside_control: true` is enabled on this TV
only after installation; do not set it for an unpatched app.

HA typed navigation examples (replace URI with a real MA item from your library):

```yaml
action: media_player.play_media
target:
  entity_id: media_player.media_ser
data:
  media_content_type: couchside_album
  media_content_id: library://album/123
```

Use `couchside_now_playing` with `media_content_id: ""`, or `couchside_search` with
a query. Navigation does not play media. Use the existing Music Assistant entity
for playback; the bridge exposes its local MA player ID without adding another
transport controller. IPTV and YouTube content types remain unsupported.

See [phase 5 verification](docs/verification-phase5.md) for live results and limits.


## Canonical app working copies

Source locations are recorded in [config/repositories.json](config/repositories.json).
VacuumTube is now forked at [shreyasajj/VacuumTube](https://github.com/shreyasajj/VacuumTube)
and cloned to `/Users/shre/Documents/projects/VacuumTube`, with a local
`bigscreen-bridge` branch. Its `docs/bigscreen-bridge.md` contains the application
patch plan and Linux build commands. Fork setup passed the 23 existing Node tests;
the VacuumTube bridge hook and Leanback playback tests remain phase 8 work.


## Stremio phase 6

Implemented in `/Users/shre/Documents/projects/stremio-tv` on its local
`bigscreen-bridge` branch and installed on the TV. Native controls include
play/pause/stop and absolute seek, with title, episode, artwork, position, duration
and observed playback state. The main entity follows the active app; a dedicated
Stremio entity remains useful when another app has focus. Unsupported volume and
next/previous controls are not advertised. Existing Stremio MQTT messages remain
unchanged.

```yaml
action: media_player.play_media
target:
  entity_id: media_player.media_ser_stremio_tv
data:
  media_content_type: stremio_episode
  media_content_id: '{"series_id":"tt0944947","video_id":"tt0944947:1:2"}'
```

Use `stremio_movie` or `stremio_series` with a Stremio ID. `extra: {resume: true}`
requests matching stored progress. Detail navigation does not start a stream;
resume can open the existing stream picker and reports that explicitly. Use the
HA entity IDs assigned by your installation.

The user's canonical source can be rebuilt and installed with
`./scripts/deploy-stremio.sh /Users/shre/Documents/projects/stremio-tv`.
This uses an existing 0.8.1 user Flatpak as the media-library baseline, not sudo.
See [phase 6 validation and limits](docs/verification-phase6.md). The HA archive
still needs installation in the actual HA configuration folder.

Flimmer phase 7 adds a native IPTV player and paginated channel browsing. Build and
install the canonical checkout with `scripts/deploy-flimmer.sh ../plasma-tv`.
The bridge detects a running patched app; keep `flimmer_control: true` in its
private runtime configuration to retain cold-launch capability after app exit.
Use `flimmer_channel` in `play_media` with an ID returned by media browsing.

Run `scripts/smoke-flimmer.py` on the TV to test its actual configured source, or
`scripts/fixture-flimmer.py` for a synthetic local MPEG-TS/XMLTV test with an isolated
profile. The fixture restores the normal Flimmer profile and requires ffmpeg.
See [phase 7 verification](docs/verification-phase7.md) for tested capabilities
and remaining provider, artwork and HA installation limitations.

VacuumTube phase 8 adds a dedicated YouTube player with verified video/playlist/
search navigation, real Leanback metadata, playback, seek and shared app volume/
mute. Install the canonical fork with `sh scripts/deploy-vacuumtube.sh ../VacuumTube`.
Retain `vacuumtube_control: true` in the private bridge configuration for cold
launch; running patched instances are also detected automatically. Use typed
`youtube_video`, `youtube_playlist` or `youtube_search` in `play_media`.

`scripts/smoke-vacuumtube.py` tests the native hook in a separate portable profile;
`scripts/smoke-vacuumtube-bridge.py` exercises authenticated Wayland control and
cold launch into the normal profile. Test playback is stopped afterward.

For actual Home Assistant runtime validation, install the `ha-test` extra and run
`.venv/bin/python scripts/smoke-homeassistant.py`. It creates a private temporary HA
configuration, reads this TV's bridge credentials over SSH without printing them,
and checks configuration flow, native entities, real services, availability/
reconnect and unload. It uses loopback port 18123 and never modifies the user's HA
installation. See [phase 8 verification](docs/verification-phase8.md).

## License

MIT, see [LICENSE](LICENSE).
