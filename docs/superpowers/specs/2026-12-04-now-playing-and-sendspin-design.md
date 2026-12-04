# Now playing and Sendspin status in Home Assistant

Status: approved 2026-12-04.

## Intent

The user wants Home Assistant to answer "is the TV playing something, in which app,
and what is it" (song, artist, album, genre, artwork), without depending on Music
Assistant. They also want Sendspin's own health visible, including whether Music
Assistant has a connection open to Sendspin's port, plus its recent log.

Today Home Assistant shows a song only while Couchside is the focused window and only
through the Music Assistant entity. With Couchside closed, Sendspin keeps playing but
the TV player shows idle or off. The bridge already sees Sendspin's MPRIS player and
PipeWire stream, but keeps only the title and never sends a Sendspin summary.

## Goals

- The bridge records Sendspin's state whether or not the Couchside UI runs.
- The snapshot says what is playing on the TV and in which app.
- The main TV media player shows what is actually playing, not only the focused app.
- Diagnostic entities show Sendspin's health, its Music Assistant connection and the
  last thing it logged.

## Non-goals and anti-goals

- No second music player entity, no music transport controls through the bridge.
  Sendspin stays read-only; Music Assistant still owns playback.
- No reading of Music Assistant's API or credentials.
- No invented metadata: genre and artwork are reported only when Sendspin sends them.
- Older integrations must keep working against the new bridge, and the new
  integration against older bridges (new keys are optional everywhere).

## Approaches

1. **Chosen: the main TV player follows what is playing, plus sensors.** Covers the
   dashboard card and automations.
2. Sensors only: less change, but the player card would still not show the song.
3. A separate Couchside player: ruled out by the integration's rule against a second
   music player.

## Design

### Bridge

**Sendspin MPRIS metadata.** For the Sendspin player only (`role: music_assistant`),
`media_state` also keeps `artist`, `album`, `album_artist` and `genre` (text, trimmed)
and `image_url` when `mpris:artUrl` is `http`/`https`. Other MPRIS players keep the
current title-only rule, because their URLs can hold private paths or credentials.

**New `sendspin.py` monitor**, refreshed on the slow poll (no subprocesses):

- Port: `sendspin_port` from Couchside's settings
  (`~/.var/app/io.github.shreyasajj.Couchside/config/couchside/settings.json`),
  default 8937. Only that key is read.
- `/proc/net/tcp` and `/proc/net/tcp6`: a LISTEN socket on the port means the Sendspin
  server is up; ESTABLISHED sockets on it mean Music Assistant is connected. The
  peer address is kept.
- Sendspin log (`~/.var/app/io.github.shreyasajj.Couchside/.local/state/couchside/sendspin.log`),
  last 64 KiB: the same patterns Couchside uses (daemon started, pairing code,
  pairing failed) and the last 20 lines.
- Logs at INFO when the server starts/stops listening and when Music Assistant
  connects or disconnects.

**Snapshot additions** (pushed like any other change):

- `sendspin`: `status` (`not_running`, `waiting_for_server`, `connected`,
  `pairing_required`, `pairing_failed`), `listening`, `port`,
  `music_assistant_connected`, `server_address`, `pairing_code` (only while
  required), `last_log` (one line), `player` (the Sendspin MPRIS state and media, or
  null), `stream_active` (from PipeWire, or null).
- `now_playing`: `{app, state, title, artist, album, album_artist, genre, image_url,
  position, duration}` or null. Choice: the focused app if it is playing; else
  any playing app (native hooks, Sendspin, other identified MPRIS players); else the
  focused app if paused; else null.
- The couchside app entry is unchanged, so the status screen and older clients see
  what they do today.

**Diagnostics** (`diagnostics` command, Download diagnostics): a `sendspin` section
with the snapshot fields plus the last 20 log lines, scrubbed like other text.

**Protocol doc**: `docs/protocol.md` documents `sendspin` and `now_playing`.

### Home Assistant integration

- **Main TV player**: its target becomes `now_playing.app` when set, otherwise the
  focused app. For Couchside it keeps using the Music Assistant entity when Home
  Assistant has one; otherwise it shows state, title, artist, album, artwork,
  position and duration from `now_playing`, with no transport controls.
- **Sensors** on the TV device:
  - *Playing app* (enum sensor: Couchside, Stremio TV, Flimmer, VacuumTube, other,
    none).
  - *Now playing* (title as state; attributes app, state, artist, album, album
    artist, genre, image).
- **Diagnostic entities** (created only when the bridge reports `sendspin`):
  - *Sendspin* (enum sensor with the five statuses; attributes port, server address,
    pairing code, last log line).
  - *Sendspin Music Assistant connection* (connectivity binary sensor).
  - *Sendspin audio stream* (running binary sensor).
- Strings go in `strings.json` and `translations/en.json`.

### Tests

Bridge unit tests for the `/proc/net/tcp` parser, the log parser, the status choice and
the `now_playing` choice; integration tests through the existing HA harness for the
main player fallback and the new entities, including an older bridge without the keys.

## Left to the builder

- Exact attribute names in HA beyond those above.
- Whether `server_address` is IPv4 only or also IPv6 text.

## Release notes

The HA README describes only what has run against a real bridge, so README and
version bump wait until the user has tried it on the TV.

## Addendum: pause music for video (approved 2026-12-04)

**Intent.** When any app other than Couchside starts playing on this TV while Sendspin
plays music, the music pauses and stays paused. Music and video should not play over
each other.

**Approaches.** (1, chosen) the bridge calls MPRIS `Pause` on Sendspin, which sends a
group pause to Music Assistant, so Music Assistant stays the owner and it works without
Home Assistant or the Couchside UI; (2) the integration pauses the Music Assistant
entity, which needs HA and the MA integration running; (3) a user-written HA
automation.

**Design.**
- Edge-triggered: the bridge pauses only when a non-Couchside player *starts* playing
  (by app, or MPRIS player ID when the app is unknown) while Sendspin is playing. Music
  resumed by hand during a video is left alone; nothing resumes music automatically. The
  state seen at start-up is recorded, not acted on.
- On by default (`pause_music_for_video` in `config.json`); the
  `set_music_auto_pause` command (`enabled: bool`) changes it and stores it in
  `sendspin.json` next to the config (0600). HA shows it as a **Pause music for video**
  switch. `snapshot.sendspin.auto_pause` reports it; diagnostics keep the last
  automatic pause (time, app, outcome). The bridge logs each one.
- Only this pause may command Sendspin; every other path still refuses it.

**Corrections from the real TV (192.168.30.153).** Sendspin's MPRIS player has
CanControl/CanPause/CanPlay true and publishes only title, artist, album and length (no
genre or artwork). It reports `Stopped` rather than `Paused`, so a stopped Sendspin with
a track loaded is reported as `paused`. The log's real lines are used: `Starting
Sendspin daemon: <client id>` gives the Music Assistant player ID (so HA finds the
Music Assistant entity with the Couchside UI closed), `Admitted server '<name>'` ends a
pending pairing code and names the server. Couchside's `sendspin.status` file
(`state`, `exit_code`) is passed on as the supervisor state.
