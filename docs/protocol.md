# Bigscreen Bridge protocol v1

Authenticated local WebSocket at `/ws`, default port 8765. Clients send an HTTP
`Authorization: Bearer <token>` header; tokens are never accepted in query strings.
No browser Origin is permitted. The same API is served with a pinned certificate on
the TLS port (see Pinned TLS); the plaintext port is for older clients.
`/health` exposes only service health and the TLS port, without identities or windows.

On connect the bridge sends `{ "type": "state", "protocol": 1, "device_id": "...",
"name": "...", "active_app": null, "apps": [...] }`. The device UUID is persisted
independently of hostname/IP. State updates replace the whole snapshot. Window
captions are not exposed. Apps declare `id`, `name`, `installed`, `running`,
`capabilities`, and `state`; UI focus is not evidence of media playback.

Requests: `{ "id": "unique UUID", "command": "focus", "app": "stremio" }`.
Commands initially supported: `get_state`, `browse`, `focus`.
`browse` returns installed application entries, each playable with typed media
content type `app` and ID equal to the app's fixed identifier.
Response: `{ "type": "result", "id": "same ID", "ok": true, "result": {...} }`
or `ok:false, error:{code,message}`. IDs must be nonempty strings <=128 chars;
within a WebSocket session a bounded response cache makes retries idempotent.
Do not retry a command with a new ID after a disconnect unless it is safe to repeat.
Only one request executes at a time per connection; mutation lock serializes
focus/launch across all clients.

Errors include invalid_request, unsupported, unknown_app, not_installed,
window_manager_unavailable, launch_failed, readiness_timeout, focus_failed.
Unsupported content or command is rejected before any launch or focus. Focus
without content preserves media state; focus with content requires a negotiated
adapter hook. Bridge startup waits for an authoritative KWin snapshot before
lifecycle decisions. Launch uses a fixed Flatpak ID, never a client command;
a requested app must acquire a matching window within the readiness deadline.
An acknowledgement confirms window activation was requested and KWin then
reported that window active, not that media began playing.

Initially planned adapter content types (Couchside is now implemented below): couchside track/album/artist/
playlist/search/now_playing; stremio movie and series episode (Stremio video ID);
flimmer channel (source-qualified persistent ID); vacuumtube youtube_video,
youtube_playlist, search. Each adapter must validate IDs, check readiness,
return explicit errors and declare only verified capabilities. Additional
commands: play/pause/stop/seek/volume/next/previous only when supported. Position
includes UTC observation timestamp; duration uses seconds, volume 0..1.
Couchside declares MA ownership and does not create another playback controller.
Optional MQTT (`mqtt.py`) mirrors this API: retained `availability` and `state`
under `<base_topic>/<device_id>/`, and, only with `"commands": true`, the same JSON
requests on `command` answered on `response`. Existing Stremio messages remain
unchanged. No MQTT Discovery media player is introduced.

Discovery: `_bigscreen-bridge._tcp` via Avahi with TXT `device_id`, `name`,
`protocol=1`, and `tls_port` while the TLS listener is up (see Pinned TLS). The token
is never announced, and nothing announced is proof of identity.

## Pinned TLS

The same routes (`/health`, `/pair`, `/ws`) are also served over TLS on `tls_port`
(config.json; default `port + 1`, so 8766; `"tls": false` turns it off). The plaintext
port stays for older clients. The certificate is self-signed, made by the bridge with
`openssl` at start-up and kept beside the config (`tls.crt`, and `tls.key` with mode
0600), so updates keep it. A missing or unusable pair is replaced at start-up (a journal
warning); clients pinned to the old one then refuse the bridge until they pair again.
Without `openssl`, when making a certificate fails, or when the port is taken, the
bridge serves plaintext only and advertises no TLS.

Clients identify the bridge by the certificate's fingerprint: SHA-256 over its DER
encoding, 64 lowercase hex characters. They check no names, dates or authorities, and
send nothing (no token, no pairing code) on a connection whose certificate does not
match. While TLS is up the bridge says where to find it:

- `/health` adds `"tls_port": 8766`;
- the state snapshot adds `"tls": {"port": 8766, "fingerprint": "<64 hex>"}`;
- the `/pair` reply adds the same `tls` object.

A new client pairs over TLS and pins the certificate it was offered; an existing client
learns the fingerprint from the snapshot over its stored plaintext address, connects
over TLS pinned to it, and from then on never uses plaintext for that bridge. The full
client procedure, including what happens after a certificate change or a bridge
downgrade, is in the umbrella repository's `docs/contracts.md` (section 12).

`browse` with `app` lists that app's library: `{"id","command":"browse","app",
"path"?, "offset"?, "limit"?}` (`limit` 1-50, `path` a section name matching
`[a-z_]{1,32}`). Each item has `id`, `name` and either `path` (a section to browse
next) or `content_type` plus `media_content_type`, the typed ID to pass to `open`.
`next_offset` is null on the last page. Apps list `"browse": true` in the snapshot
when a library is available.

Security: constant-time token check, >=32-character generated secret, bounded
frames, bounded per-session result cache, no arbitrary launch arguments/URLs,
no remote eval, user-private config, no secrets in logs. Local D-Bus trusts the
logged-in Unix user; sandboxed app hooks need narrowly scoped bus permissions.

## Adapter contract (shared by every application hook)

Every app exposes one local request/response channel carrying strict JSON:
`{"id", "command", ...}` in, `{"id", "ok", "result" | "error": {"code", "message"}}`
out, with the request ID echoed. Two transports exist: `Execute(s) -> s` on a
session-bus name the sandboxed app owns (Couchside, Stremio, Flimmer), and one JSON
line per connection on a user-private Unix socket (VacuumTube). `get_state` returns
at least `protocol: 1`, `ready`, and `content_types`; apps with a player add `media`
and `capabilities`. In the bridge this is `hooks.py` (`Hook`, `DBusHook`,
`SocketHook`); an app module adds only its identity, validation and navigation call,
and `server.py` routes every app through one `ADAPTERS` table.

A hook may offer a read-only library with `"browse": true` in its state and a
`browse` command taking optional `path`, `offset` and `limit`, returning
`{"items": [{"id", "name", "content_type" | null, "path" | null}], "next_offset"}`.
The bridge rejects any page with an item it would not also agree to open. Couchside
(Music Assistant library sections) and Stremio (stored library) implement it;
Flimmer keeps its earlier `list_channels` command; VacuumTube has none.

A hook without its own signal can be followed through the app's MPRIS player
(`MprisRegistry.follow`): VacuumTube's Chromium player announces changes, and the
socket is then read for the authoritative state.

D-Bus hooks should emit a data-free `StateChanged` signal on their control interface
whenever the state they publish really changes (not for ordinary playback progress).
The bridge then re-reads `get_state`; it also watches the name's owner, so start and
exit are seen immediately. A hook that has never emitted the signal is polled every 2
seconds, so unpatched or older builds keep working. Everything is fully re-read every
10 seconds as a safety net.

Snapshots are sent to clients only when something other than the playback clock
changed: `updated_at` is ignored, and while playing, `position` only counts when it
departs from real time (a seek or a stall). Clients interpolate from `position` and
`updated_at`. Transport capabilities are listed only while the app reports playing,
paused or buffering; volume capabilities are listed whenever the app negotiates them.

An app that can close its audio output on request lists the capability `release_audio`, and
says in its state's `media` whether it holds one: `audio_open` (boolean; Stremio TV). The
snapshot repeats it as `audio_open` on the app's entry in `apps` and on every player in
`sessions`: `null` for an app that does not say and for every MPRIS player.
`release_audio` is not a player command: only interruptions use it (see "Asking for the
sound").

System commands (no `app` field) act on the device: `set_volume` (`volume_level`
0..1), `mute`, `unmute`, `screen_on`, `screen_off`, `lock_screen`, `get_power_state`,
and the session commands `pause_active`, `pause_all`, `resume_active`,
`resume_previously_paused`, `stop_active`, `stop_all`. In Home Assistant the device
player maps volume/mute and turn on/off to the first five; app players never do.

## Couchside UI extension (implemented phase 5)

The `open` command accepts `app: "couchside"`, `content_type` (without prefix), and
`content_id`. Allowed types: `now_playing`, `search`, `track`, `album`, `artist`,
`playlist`. Music item IDs must be Music Assistant URIs with the corresponding
kind, for example `library://album/123`. Search accepts up to 512 characters;
Now Playing accepts an empty ID or `now_playing`.

```json
{"id":"request-uuid","command":"open","app":"couchside","content_type":"album","content_id":"library://album/123"}
```

This navigates the existing Couchside UI and does not start playback. The UI
resolves exact music items through its authenticated MA client and acknowledges
QML navigation. ID resolution, MA disconnection, invalid types and navigation
failures return explicit errors. HA `play_media` uses the prefixed media content
types `couchside_now_playing`, `couchside_search`, `couchside_track`, etc.
Playback remains through the existing MA integration; no duplicate playback entity
or transport features are added. Snapshot attributes identify MA as playback
owner and expose the local MA player ID, never MA credentials.

Couchside's application IPC is session D-Bus
`io.github.shreyasajj.Couchside.Control`, object
`/io/github/shreyasajj/Couchside/Control`, `Execute(s) → s`. Its strict JSON
protocol supports `get_state`, `focus`, `navigate`; no shell/eval/player commands.
The app's D-Bus name lease enforces one patched UI instance. Sendspin has its own
independent supervisor and lock. The installed Flatpak grants only the one UI bus
name in addition to the existing Sendspin MPRIS permission.

The bridge probes this endpoint; `couchside_control: true` in private config
records installation of a verified patched app and enables cold launch even with
a background Sendspin Flatpak present. Do not enable that flag for an unpatched
Couchside. KWin snapshots exclude deleted windows and are refreshed before focus;
the control endpoint is also checked to distinguish a closing UI window from a
usable instance. A request waits for UI and, when needed, MA readiness.

`view` is the latest bridge-acknowledged navigation, not a mirror of later manual
remote navigation. Other applications still reject media content requests.

### Sendspin status and now playing

The bridge reads Sendspin without the Couchside UI (`bigscreen_bridge/sendspin.py`),
every 10 s: `sendspin_port` from Couchside's `settings.json` (default 8937, nothing
else from that file), `/proc/net/tcp` and `tcp6` for a listening socket and
established connections on that port, and the last 64 KiB of
`~/.var/app/io.github.shreyasajj.Couchside/.local/state/couchside/sendspin.log`, plus
Couchside's `sendspin.status` beside it. From the log: `Starting Sendspin daemon: <id>`
(the client ID, which is Music Assistant's player ID for this TV), the pairing lines
Couchside itself parses, and `Admitted server '<name>'`, which ends a pending code.
While Couchside is installed (or Sendspin is found), the snapshot carries:

```json
"sendspin": {"available", "status", "listening", "port", "music_assistant_connected",
             "server_address", "connection": "dial" | "listen", "server_name", "player_id",
             "pairing_code", "pairing_error",
             "supervisor": {"state", "exit_code", "reason", "mode", "server", "connected"} | null,
             "hold_reason", "last_log",
             "player": {"state", "media"} | null, "stream_active": true | false | null,
             "auto_pause": true | false | null}
```

**Couchside's `sendspin.status`.** The supervisor rewrites this JSON object whenever
one of its values changes:

```json
{"state": "running" | "restarting" | "held" | "stopped", "exit_code": <int> | null,
 "build", "pid", "updated", "reason": "<app>" | null,
 "mode": "dial" | "listen" | null, "server": "ws://192.0.2.10:8927/sendspin" | null,
 "connected": true | false | null}
```

`mode` is how the running daemon reaches Music Assistant: `dial` when it connects out
to `server` (`sendspin daemon --url ...`), `listen` when Music Assistant connects to
the port; `null` while stopped or held. `server` is the URL dialled (`null` when
listening) and `connected` whether a server is connected right now (`null` when
Couchside cannot tell). Older Couchside versions write none of the three. The bridge
keeps `state` (at most 32 characters), an integer `exit_code`, `reason` (below), `mode`
when it is `dial` or `listen`, `server` when it is a `ws://` or `wss://` URL of at most
256 printable ASCII characters with no spaces or user name, an IP or a valid host name
and a port in range, and a boolean `connected`; any other value is `null`. `build`,
`pid` and `updated` are not passed on.

`connection` is `dial` when `mode` is `dial` with a valid `server`, and `listen`
otherwise, including with an older Couchside or a value the bridge rejected; then
everything is read from the port, as before. While dialling, nothing listens on the
port, so `listening` is `false` and does not mean the daemon is down: the daemon is up
while the supervisor's `state` is `running`, `music_assistant_connected` is
`connected` (when it is `null`, whether there is an established connection to the
server's port, and to its address when `server` names an IP), and `server_address` is
the host in `server`. While listening, `server_address` is the address of the
connected Music Assistant.

`status` is `held` (Couchside's supervisor keeps the daemon off for the bridge's
speaker hold, below; a normal state, not a fault, shown as "Off while a video app is in
front"; `hold_reason` is then the app in front), `not_running` (nothing listens on the
port, or, while dialling, the supervisor's `state` is not `running`),
`pairing_failed`, `pairing_required` (a code was logged since the daemon started
and no server was admitted after it), `connected` (Music Assistant has a connection
open) or `waiting_for_server`, in that order in both modes. `held` comes from the
supervisor's `sendspin.status` (`"state": "held"`, with its `reason`: at most 64
printable characters, else `null`) and wins over what the port shows; `hold_reason`
is `null` in every other status. `player` is Sendspin's MPRIS player; for it alone `media` also
keeps `artist`, `album`, `album_artist`, `genre` and an `http(s)` `image_url` when they
are sent (Sendspin 9 sends title, artist, album and length only). Sendspin reports
`Stopped` for a pause, so with a track loaded its state is `paused`.
`stream_active` is its PipeWire stream. The bridge logs when Sendspin starts or
stops listening or dialling Music Assistant, and when Music Assistant connects or
disconnects.

**Pausing music for video.** When a player other than Couchside's *starts* playing
(a native app, or any MPRIS player) while Sendspin plays, the bridge calls MPRIS
`Pause` on Sendspin, which sends Music Assistant a group pause. It is the only command
the bridge sends Sendspin. Nothing resumes the music; music resumed by hand during a
video is left alone, and what plays at bridge start-up is not acted on. It is on by
default (`"pause_music_for_video": false` in `config.json` turns the default off) and
is changed with

```json
{"id": "uuid", "command": "set_music_auto_pause", "enabled": false}
```

which returns `{"enabled", "changed"}` and is kept in `sendspin.json` (0600) next to
the config. Diagnostics add `auto_pause` and `last_auto_pause: {"at", "app", "ok",
"error"}` to their `sendspin` section; the bridge logs every automatic pause. `app` is the app, else the MPRIS player's name.

**Speaker off for video.** While Stremio TV, Flimmer or VacuumTube is `active_app`, the
TV's speaker is off, so Home Assistant and Music Assistant cannot start music on it;
with any other app, the home screen or the screensaver in front it is on again. It is
always on; there is no setting. The bridge (`bigscreen_bridge/speaker_hold.py`) asks
Couchside's supervisor through a hold file,
`~/.var/app/io.github.shreyasajj.Couchside/.local/state/couchside/sendspin.hold`:

```json
{"until": 1797452314, "reason": "stremio"}
```

`until` is Unix time in seconds (wall clock), `reason` the app in front (`stremio`,
`flimmer` or `vacuumtube`). The supervisor keeps Sendspin off while `until` is in the
future and at most 120 s ahead. The bridge writes the file (a temporary file in the same
directory, mode 0600, then a rename) with `until` 60 s ahead when a video app comes to the
front, again at least every 20 s while it stays there, and at once when another video app
takes its place; it deletes the file as soon as none is in front. It checks on every pass of
its refresh loop, which runs on every KWin window change and at least every 2 s, so a
bridge that stops or stalls lets the hold run out within a minute. It writes only into
Couchside's existing state directory and never creates it; a write or delete that fails is
logged once per run of failures and tried again on the next pass. At start it deletes a
file left by an earlier run unless a video app is in front; on shutdown it deletes the
file it wrote. When it first places a hold and Sendspin plays, it pauses the music first
(MPRIS `Pause`, as above; a failure is logged and the hold is placed anyway). Nothing is
resumed when the hold ends. Every snapshot from a bridge that has this carries:

```json
"speaker_hold": {"held": true | false, "reason": "stremio" | "flimmer" | "vacuumtube" | null}
```

`held` is whether this bridge's hold file is in place; `reason` is the app it names.

Every snapshot also has `now_playing`: `{app, state, source: "app" | "mpris", title,
image_url, artist?, album?, album_artist?, genre?, position?, duration?,
updated_at?}` or `null`. It is the focused app when that is playing (or buffering),
else any playing app or MPRIS player, else the focused app when paused. `app` is
`null` for an MPRIS player the bridge cannot name. Position alone changing does not
push a new snapshot.

## Stremio extension (implemented phase 6)

`open` accepts `app: "stremio"`, content type `movie`, `series`, or `episode`.
Movie/series content IDs are bounded Stremio-compatible strings. Episode content
IDs are objects containing exactly `series_id` and `video_id`. Allowed ID
characters are alphanumerics plus colon, dot, underscore and hyphen (max 256).
`resume` is an optional boolean; it is rejected for other apps.

```json
{"id":"movie-request","command":"open","app":"stremio","content_type":"movie","content_id":"tt0133093"}
{"id":"episode-request","command":"open","app":"stremio","content_type":"episode","content_id":{"series_id":"tt0944947","video_id":"tt0944947:1:2"}}
{"id":"pause-request","command":"pause","app":"stremio"}
{"id":"seek-request","command":"seek","app":"stremio","position":120}
```

Open returns `delivery: "detail"`; stored resume can return `stream_selection`.
Neither reports playback started. Real playback state is observed separately.
Missing titles/episodes and missing matching resume records return errors.
Requests do not accept direct stream URLs, paths, addon configuration or scripts.

Play/pause/stop/seek require the installed native control hook. Volume and next/
previous are unsupported. App snapshots expose media state and capabilities;
transport controls are advertised only while an actual player is open, and seek
requires known duration. UTC `updated_at` anchors position interpolation.

The native endpoint is `io.github.shreyasajj.StremioTV.Control`, object
`/io/github/shreyasajj/StremioTV/Control`, method `Execute(s) → s`. It owns the app's
single-instance lease and waits for renderer acknowledgements. Stremio's legacy
MQTT messages are independent and retain their previous schema.

HA uses `stremio_movie`, `stremio_series`, and `stremio_episode`. Episode media IDs
are JSON text with the two fields above; `extra: {resume: true}` requests saved
progress. A dedicated Stremio entity exposes the same verified controls while the
main entity follows the active app. Neither provides unsupported volume features.

## Flimmer channel control

A verified Flimmer hook adds `flimmer_channel` to its advertised content types.
WebSocket commands use `app: flimmer`. Browse with
`{"id":"iptv-page","command":"browse","app":"flimmer","offset":0,"limit":50}`.
The result contains `items` with opaque `id`, `name`, `number`, `current` and `next`,
plus `total`, `loading` and nullable `next_offset`. Programme times are Unix seconds.
Use the returned ID with `command: open`, `content_type: channel`, and
`content_id: channel-<64 hex digits>`. Resume arguments are unsupported for live TV.

Selection acknowledges `delivery: player_accepted`; watch pushed media state for
actual playback. A loading catalogue is retried with the same request ID for up to
20 seconds. Unknown or ambiguous IDs fail explicitly. Play/pause/stop flags are
negotiated from the actual player state; volume and seek are not advertised.
Provider artwork and stream URLs are excluded. The native app endpoint is
`io.github.jclsn.Flimmer.Control.Execute` at `/io/github/jclsn/Flimmer/Control`.

## VacuumTube / YouTube (phase 8)

Use `app: vacuumtube` and `content_type: video|playlist|search` with `open`.
In Home Assistant the corresponding media types are `youtube_video`,
`youtube_playlist`, and `youtube_search`. Video IDs contain 11 URL-safe characters;
playlist IDs contain 10–128; search text is bounded to 200 characters without
control characters. Arbitrary URLs, script and resume arguments are rejected.

An open response reports `video_selected`, `playlist_selected`, or `search_opened`
after the native application observes the requested view/content. The native
listener alone is insufficient evidence. Startup transitions can discard links,
so the app retries the same fixed content request for a bounded 18 seconds.
Selection acknowledgements do not guarantee successful network playback.

`search_results` reads the videos of the search on screen, for a client that lets someone pick one:

```json
{"id": "r1", "command": "search_results", "app": "vacuumtube"}
{"type": "result", "id": "r1", "ok": true, "result": {"app": "vacuumtube", "query": "cats",
 "results": [{"video_id": "M7lc1UVf-VE", "title": "…", "channel": "…"}]}}
```

The order is the app's; open one with `open`, `content_type: video` and its `video_id`. The command only
reads: it never launches or focuses the app or changes playback, and `Control.Execute` does not have
it. Any other app is `unsupported`, and so is a VacuumTube whose state does not have the capability
`search_results`, which it lists only while a search with results is on screen. The app's entry in
`apps` repeats that capability (it is not a player command), but may be some seconds behind: the
command reads the app itself, so just ask. Its hook command is `list_results`, without arguments,
answering `{"query", "results"}`. The bridge passes on only the keys above and refuses with
`invalid_response` an answer with more than 12 results, a video ID that is not 11 URL-safe
characters, or a `query`, title or channel that is over 200 characters or has a control character
(U+0000-U+001F, U+007F-U+009F) or a lone surrogate. Of the app's own errors only `unsupported` and
`not_ready` keep their code, with the bridge's message; any other becomes `invalid_response`.

Media includes real video ID, title, fixed-host thumbnail, state, position,
duration and UTC observation time. Navigation `view` includes semantic kind and,
when applicable, the actual search query or playlist ID. Capabilities negotiate
play/pause/stop/absolute seek, plus `volume_set` (`volume_level`, 0–1) and
`volume_mute` (`muted`, boolean). Volume/mute use the app's existing authoritative
controller. `volume` is its configured level and `output_volume` is read from the
player; mute is represented separately. Music Assistant remains authoritative for
Couchside and gains no duplicate playback/volume controls.

The app's native transport is one bounded JSON line per private Unix-socket
connection at `$XDG_RUNTIME_DIR/bigscreen-bridge/vacuumtube.sock`, directory 0700,
socket 0600, both owned by the current user. The KDE bridge verifies ownership,
permissions and socket type before connecting. This transport is local to the
Unix user; external HA access continues through the authenticated WebSocket API.

## LED lights: LedFx and HyperHDR

The bridge reads both every 5 s over localhost, and whether their services run from
systemd over D-Bus. A service that doesn't answer only marks its own section
unavailable. Set `"lights": false` in `config.json` to turn the module off.

**Config keys** (all optional):

| Key | Default |
| --- | --- |
| `ledfx_url` | `http://127.0.0.1:8888` |
| `hyperhdr_url` | `http://127.0.0.1:8090` (JSON-RPC, for `serverinfo`) |
| `hyperhdr_socket` | `127.0.0.1:19444` (JSON server, for commands) |
| `ledfx_unit` | `ledfx.service` (user unit) |
| `hyperhdr_unit` | `hyperhdr@<user>.service` (system unit) |

`snapshot.lights` holds:
- **`ledfx`:**
  - `available`, `reason` (`service_inactive` or `not_reachable`), `service`
    (systemd `ActiveState`), `version`, `paused`;
  - `virtuals[]`: `{id, name, active, effect, effect_name, brightness, color}`;
  - `devices`: `{total, online, offline[]}`;
  - `scenes[]`: `{id, name, active}`;
  - `effects[]`: `{type, name}`.
- **`hyperhdr`:**
  - `available`, `reason`, `service`;
  - `output` (the `ALL` component of instance 0), `grabber`, `last_error`;
  - `effects[]` (names);
  - `instances[]`: `{id, name, running}`.

**Commands.** Each one acknowledges like any other command, and diagnostics record
only its name:

| Command | Arguments | Does |
| --- | --- | --- |
| `ledfx_pause` | `paused` | Pauses or resumes all of LedFx. It reads first, because LedFx only offers a toggle. |
| `ledfx_light` | `virtual`, plus any of `on`, `effect` (a type from `effects`), `brightness` (0-1), `color` (`#rrggbb`) | Changes one virtual. `color` sets the effect's `color`, or makes its `gradient` one solid colour, or switches to `singleColor`. |
| `ledfx_scene` | `scene`, `active` | Activates or deactivates a scene. |
| `hyperhdr_light` | `instance`, plus any of `on`, `effect` (a name from `effects`, or `Video`), `brightness` (0-1, `scaleOutput`), `color` (`[r, g, b]`) | `on` starts or stops the instance. Colour and effects run at priority 50 as "Bigscreen Bridge"; `Video` clears them. |

## Diagnostics

`{"id": "uuid", "command": "diagnostics"}` returns the bridge's own health record
(`bigscreen_bridge/diagnostics.py`). It takes no arguments (any other key is
`invalid_request`) and changes nothing. It is not part of the pushed `state`
snapshot or the MQTT `state` topic, so entities do not change on every request or
log line. Times are UTC ISO 8601 with milliseconds and `Z`; compute ages against
`generated_at`, not the client's clock.

```json
{"schema": 1, "generated_at": "…Z",
 "service":   {"version", "started_at", "port", "health": "ok" | "degraded"},
 "websocket": {"clients", "last_connected_at", "last_disconnected_at", "last_disconnect_reason"},
 "discovery": {"enabled", "announced", "error", "service_type", "instance"},
 "mqtt":      {"configured", "connected", "broker": "host:port", "tls", "commands_enabled",
               "last_connected_at", "last_error", "failures", "retry_seconds"},
 "kwin":      {"ready", "windows", "last_report_at"},
 "hooks": {"<app>": {"transport": "dbus" | "socket", "endpoint", "enabled", "reachable", "ready",
                     "mode": "pushed" | "polled", "poll_reason", "signal_source", "signals_received",
                     "last_signal_at", "last_read_at", "last_read_ok", "consecutive_failures",
                     "last_error": {"code", "message", "at"} | null}},
 "mpris":    [{"bus_name", "identity", "desktop", "app", "state", "role", "superseded_by"}],
 "sendspin": {<snapshot.sendspin without player and stream_active>, "log": ["<line>", …]} | null,
 "commands": [{"id", "command", "app", "transport", "started_at", "finished_at", "ok",
               "error_code", "duration_ms"}],
 "warnings": [{"at", "level", "logger", "message", "count"}]}
```

- `last_disconnect_reason`: `normal`, `heartbeat_timeout`, `send_timeout`,
  `connection_lost` or `unexpected_message` (a non-text frame).
- `mqtt.last_error` is the exception class name; `failures` counts attempts since
  the last successful connection.
- `poll_reason` (only while `mode` is `polled`): `not_running` (no endpoint, no
  window), `not_ready` (a window but no answering endpoint, or VacuumTube before
  Leanback is ready), or `never_signalled` (answers, but never signalled). `signal_source` is `StateChanged` or `mpris`.
- Couchside adds `music_assistant_ready`; Flimmer adds `catalogue_loading`,
  `catalogue_loading_since` and `channels` (the last `list_channels` total, `null`
  until a page was listed).
- `commands` keeps the last 50 requests from every transport; a retry answered from
  the cache is not listed again, and a request still running has `ok: null`.
  `command` and `app` are only known names (otherwise `unknown`).
- `warnings` keeps the last 50 distinct `bigscreen_bridge.*` log messages at INFO
  and above, with repeats folded into `count`.

- `sendspin.log` is the last 20 lines of Sendspin's daemon log (each at most 300
  characters, with protected values replaced by `***`), the one place an
  application's own text is passed on, so Sendspin can be debugged from Home
  Assistant.

Never included: the token, MQTT credentials, content IDs, URIs, search text, volume
levels, window captions or other application payloads. Error messages are the bridge's
own fixed strings; when an app reports an error only its code is kept (or `error`
if the code is not a plain identifier), with the message "`<App>` reported an error".

## Local read-only status (session bus)

For screens on the TV itself, which should not need the token, the bridge exports a
second interface beside the KWin receiver on its own name:

| | |
| --- | --- |
| Name | `org.bigscreen.Bridge` |
| Path | `/org/bigscreen/Bridge` |
| Interface | `org.bigscreen.Bridge.Status` |
| `Status() → s` | JSON `{"snapshot": <the state snapshot>, "diagnostics": <as above>, "pairing": <code or null, see Pairing>}` |
| `StatusChanged()` | no arguments; sent when either changes, at most about twice a second |

It has no other methods or properties and nothing on it can change the TV, the apps
or the bridge. (Asking for a new pairing code is a separate interface; see Pairing.) Listen for `StatusChanged` and re-read `Status()`; also re-read now
and then, because a signal can be missed while the bridge restarts. The session bus
is private to the logged-in user, who can already read the bridge's config and
token, so this does not widen access. The older `org.bigscreen.Bridge` interface at
the same path is the KWin script callback and is not meant for clients.

```sh
busctl --user call org.bigscreen.Bridge /org/bigscreen/Bridge org.bigscreen.Bridge.Status Status
```

## Pairing

`POST /pair` with `{"code": "7KQ4-MXD2", "name": "Home Assistant"}` exchanges the code
shown on the TV for a new bearer token for that client:
`{"ok": true, "token": "...", "device_id": "...", "name": "..."}`. Spaces, dashes
and case in the code are ignored. Errors are `{"ok": false, "error": {"code",
"message"}}` with HTTP 400 `invalid_request` (also for any browser `Origin`), 403
`invalid_code` (wrong, used or expired), 409 `too_many_clients` (32), 429
`rate_limited` (more than 20 attempts a minute from one source address, or more than
600 a minute from all sources together), or 404 when pairing is not enabled.

- Codes are 8 characters from `23456789ABCDEFGHJKMNPQRSTVWXYZ`, last 5 minutes, work
  once, and are withdrawn after 200 wrong guesses from any source. Only a well-formed
  code counts as a guess; anything else is answered `invalid_code` without counting.
  The per-source limit uses the TCP peer address (IPv4-mapped IPv6 counts as IPv4;
  never a forwarded-for header), so clients behind one address, such as one proxy,
  share it.
- While no client has paired, a code is always available (`reason: "unpaired"`);
  afterwards only on request (`reason: "requested"`).
- Each client gets its own token; only its SHA-256 hash is stored, in
  `clients.json` (mode 0600) beside the config. The WebSocket accepts these tokens
  and the config's `token`. `bigscreen-bridge-clients revoke <id>` removes one, and
  the running bridge stops accepting it at once. Existing WebSockets recheck authorization
  before dispatching commands and before sending state or events. A revoked connection is
  closed with policy-violation code 1008 on its next command or outbound frame, without
  processing that command or sending that frame. An idle connection is checked when it next
  has traffic; revocation does not undo a command already dispatched.
- The code is only ever in `Status()` (key `pairing`, `{"code", "reason",
  "expires_at"}` or `null`). It is never in the WebSocket, diagnostics, MQTT or the
  journal. Diagnostics carry `pairing: {"active", "reason", "paired_clients",
  "last_paired_at", "last_paired_name"}`.
- `org.bigscreen.Bridge.Pairing.StartPairing()` at `/org/bigscreen/Bridge` asks for a
  new code; it cannot pair by itself: the code still has to be typed into the client.

## Components: Glance, Ambient and Assist

The bridge watches three optional components on the session bus, each with the adapter
contract above (`Execute(s) -> s`, `StateChanged`):

| Component | Bus name | Object path |
| --- | --- | --- |
| Glance (overlays) | `org.bigscreen.Glance` | `/org/bigscreen/Glance` |
| Ambient (screensaver) | `org.bigscreen.Ambient` | `/org/bigscreen/Ambient` |
| Assist (voice assistant) | `org.bigscreen.Assist` | `/org/bigscreen/Assist` |

The shared contracts of the Plasma Bigscreen Suite define them (`docs/contracts.md`,
sections 1 to 6). The snapshot gains two keys:

- `components`: `{"glance": {...}, "ambient": {...}, "assist": {...}}`, each value the
  component's own `get_state` result. A key is present only while that name has an
  owner and its last `get_state` was valid: `protocol` 1, the right `component`, a known
  `state`, a boolean `ready`, `capabilities` a list of strings, and at most 16 KiB of
  JSON. Anything else counts as absent. A component that leaves the bus disappears at once.
- `features`: `["cards", "cast", "components", "events", "interruption_list", "interruptions",
  "overlay_lifecycle"]`.

Both keys are new; a client that does not know them ignores them. Component state
carries no clock, so a change in it is always pushed.

Commands, forwarded as one `Execute` with the client's request `id`:

| Bridge command | Component command |
| --- | --- |
| `glance_show`, `glance_open`, `glance_expand`, `glance_minimize`, `glance_dismiss`, `glance_toggle` | Glance `show`, `open`, `expand`, `minimize`, `dismiss`, `toggle` |
| `ambient_start`, `ambient_stop`, `ambient_next`, `ambient_configure` | Ambient `start`, `stop`, `next`, `configure` |
| `assist_activate`, `assist_toggle`, `assist_finish`, `assist_cancel`, `assist_set_wake_word`, `assist_set_muted` | Assist `activate`, `toggle`, `finish`, `cancel`, `set_wake_word`, `set_muted` |

`ambient_configure` takes Ambient's keys with Ambient's own values (bigscreen-bridge checks
each against the same sets and ranges, `CONFIGURE` in `component_commands.py`):

| Key | Values |
| --- | --- |
| `enabled`, `show_clock`, `show_date`, `show_music`, `favorites`, `expose_photo_details` | true or false |
| `source` | `scenic`, `immich` |
| `collection` | an id |
| `style` | `kenburns`, `pan`, `crossfade`, `still`, `panorama` (pan panoramas only; the Ambient release after 0.5.0) |
| `min_resolution` | `any`, `hd`, `4k`, `screen` (Ambient 0.5) |
| `picture_shape` | `any`, `panorama` (panoramas only; the Ambient release after 0.5.0) |
| `scenery` | `photos`, `motion` (moving footage instead of photos; the Ambient release with motion scenery) |
| `interval` | 5 to 3600, whole seconds |
| `idle_timeout` | 30 to 86400, whole seconds |
| `albums` | up to 50 ids |
| `people`, `tags` | up to 20 ids |
| `people_match` | `any`, `all` |
| `taken_after`, `taken_before` | an ISO date, or null for no limit |
| `media` | `photos`, `videos`, `both` |
| `motion` | `full`, `reduced`, `none` |
| `cache_limit_mb` | 64 to 65536, whole |
| `paused_video_timeout` | 0 to 86400, whole seconds |
| `overscan` | 0 to 10, whole percent |
| `burn_in_protection` | `off`, `standard`, `strong` (Ambient 0.5; also sets the next three unless they are given) |
| `clock_position` | `moving`, `top_left`, `top`, `top_right`, `right`, `bottom_right`, `bottom`, `bottom_left`, `left` |
| `text_color` | `white`, `shifting`, `dim` |
| `relocate_minutes` | 1 to 60, whole minutes |

The Immich address and key, `music_players`, `ignored_inhibitors` and `idle_source` are set on
the television only. Ambient 0.5 also reports `burn_in_protection`, `clock_position`,
`text_color`, `relocate_minutes`, `min_resolution` and `pictures` (`{"total", "eligible",
"too_small", "unknown_size", "showing_all"}`) in its state, and the release after 0.5.0 also
`picture_shape` and `pictures.not_panorama`; the bridge passes them on. The release with motion
scenery also reports `scenery` and `footage` (`{"available", "scene", "offline"}`: whether footage
can play now, the scene shown or null, the scenes with an offline copy), passed on unchanged in
`components.ambient`. The scene itself is chosen on the television only: `configure` from the
bridge cannot set it. An Ambient that does not know a key or value refuses it with
`invalid_request`, which the bridge passes on; a client that never sends `scenery` changes nothing.

Assist: `assist_activate` takes `source` and `mode` (`listen`, the default, or `hold`: the turn
listens until `assist_finish`, at most Assist's `max_hold`). `assist_toggle` (`source`) starts a
turn when Assist is idle and cancels it otherwise. `mode`, `assist_toggle` and `assist_finish`
need Assist 0.5 (it lists `finish` in `capabilities`); with an older Assist they are
`unsupported`. Assist's `prepare` is not forwarded: it opens the microphone ahead of a remote's
button press and is only of use on the television. Assist's `max_hold` and `microphone`
settings are not in its control interface, so they are set on the television only.

The other keys of the request are the command's arguments, exactly as the contracts
define them. The bridge is the trust boundary: it checks every argument (names, types,
ranges, string bounds, `http(s)` URLs with a host and no user-info, entity ids) before
anything is sent, and forwards exactly what it was given, adding no defaults
(`component_commands.py`). A command the component does not list in `capabilities`,
a component that is not on the bus, and an experience Glance offers but the bridge
cannot check are `unsupported`; an experience Glance does not offer is `not_found`;
everything malformed is `invalid_request`. The component's own errors (`untrusted`,
`busy`, `locked` ...) are passed through with their code. These commands do not wait
for an application launch that is in progress.

When Glance refuses a camera source because its origin is not in `trusted_origins`, its
`untrusted` error names that origin, and the bridge passes it on as `error.origin`:
`{"code": "untrusted", "message": "...", "origin": "http://homeassistant.local:8123"}`.
Only an origin in Glance's form (lower-case `http` or `https`, host, the port always
given, nothing after it) is passed on; anything else from the component's error is
dropped, and diagnostics keep only the code. A client uses it to tell the person which
address to allow on the television (Glance Settings → Sources); an older bridge or
Glance leaves it out. Glance's `get_state` also names the camera on screen as
`active.camera` (the entity, or `null` for anything else), which the bridge forwards
unchanged in `components.glance`.

Camera content sent by a client must carry `sources`; only Home Assistant can make
them (see Events, `glance_request`).

### Cards

`features` lists `cards` for a bridge whose `glance_show` takes `content.type` `card`: text, rows, a
list, posters, a chart, a comparison or steps. The bridge sends it only to a Glance whose `get_state`
has `cards` in `features`, `card_schema` 1 and the card's layout in `card_layouts`. `glance_open` takes no card, and the
television cannot request one.

A card is judged in this order, as Glance judges it:

1. `schema`: another whole number than 1 is `unsupported`; missing or anything else is `invalid_request`.
2. `layout`: a well-formed name (`[a-z0-9_]{1,64}`) that this Glance does not list, or that the bridge
   does not know, is `unsupported`, as is any card for a Glance without `cards`; a missing `layout` or
   anything else is `invalid_request`.
3. The size, measured as below: above 12000 bytes is `invalid_request`.
4. The rest: an unknown key anywhere and a value out of the bounds below are `invalid_request`.

| Key | Value |
| --- | --- |
| `type`, `schema` | `card`, `1` |
| `layout` | `text`, `key_value`, `list`, `poster_grid`, `chart`, `comparison`, `steps` |
| `title` | 1 to 200 characters |
| `summary` | 1 to 500 characters; optional while `state` is `ready`, else required |
| `state` | `ready` (the default), `empty`, `offline`, `error` |
| `items` | `ready`: 1 to 24 (`poster_grid` and `comparison`: 12); any other state: left out or `[]` |
| `page_size` | 1 to 8, whole; optional |
| `expires` | 5 to 3600, whole seconds; required when an item or action has a `ref` |
| `actions` | up to 4 of `{"label": 1 to 40 characters, "ref"}`; optional |
| `columns` | `comparison` only, and required there: 2 to 4 texts of 1 to 64 characters |
| `unit` | `chart` only: 1 to 16 characters; optional |

| Layout | Item (`?`: optional; the numbers are characters) |
| --- | --- |
| `text` | `text` 1 to 600 |
| `key_value` | `label` 1 to 64, `value` 1 to 120 (text), `unit`? 1 to 16 |
| `list` | `label` 1 to 120, `detail`? 1 to 160, `ref`? |
| `poster_grid` | `label` 1 to 120, `detail`? 1 to 80, `image`? a URL of at most 1024, `ref`? |
| `chart` | `label` 1 to 32, `value` a number from -1e308 to 1e308 |
| `comparison` | `label` 1 to 64, `values` one text of 0 to 64 per column |
| `steps` | `text` 1 to 400, `detail`? 1 to 160 |

A `ref` is 22 characters of `[A-Za-z0-9_-]`, made by the client; the bridge does not know what it
stands for. Whole numbers may be written with a fraction of zero (`6.0`); `true` and `false` are never
numbers. No text, `image` included, has a control character (U+0000-U+001F, U+007F-U+009F; so no line
break) or a lone surrogate. Lengths count characters (Unicode code points), so 120 emoji fit in 120.

The size is the UTF-8 length of the card as compact JSON: no spaces, other scripts written as themselves,
only `"` and `\` escaped. A number counts by its value, however the message spells it: a whole number
below 2^53 in magnitude as its digits (and a `-`; `1.0` is one byte, `-0.0` is `0`), any other number as
24 bytes. This is a measure only: the card is not rewritten.

An `image` is an `http` or `https` URL in ASCII, without spaces or any of ``" < > \ ^ ` { | }``, with two
hex digits after every `%`, and without `@` before the path. Its host is one of:

- a name of at most 253 characters, a final dot included. Its labels are 1 to 63 letters, digits, `_` or
  `-`, without a `-` at either end; one final dot is allowed;
- an IPv4 address. A host whose last label is digits only is always read as one, so `192.168.1.999` and
  `1.2.3.4.` are refused;
- an IPv6 address in brackets, without a zone (`%` in the brackets).

The port, if any, is 1 to 65535; an empty one (`https://host:/x`) counts as none. Any other `image` is
`invalid_request`. The bridge does not check that Glance trusts the origin; Glance shows a text tile when
it does not.

What passes reaches Glance unchanged. A WebSocket message to the bridge is at most 16 KiB as sent, so a
client sends such text as UTF-8 rather than as `\u` escapes, which can triple its size.

Voice timers need no bridge command or event of their own. Home Assistant keeps the timers of
the television's device and tells Assist about them over Assist's own Home Assistant
connection; Assist finds the television's device by the bridge's `device_id`, which it reads
from `snapshot.device_id` in the local `Status()` (it is not a secret). A finished timer is
announced by the Home Assistant integration with an ordinary `glance_show` of a
`notification` and `key` `timer.<timer id in lower case>`, without `priority` (Glance's
default applies), checked like any other: a key is at most 64 characters of `[a-z0-9_.-]`, a title at most 200 and a message at
most 500 characters without control characters, so the integration shortens a long timer name
itself.

### Application volumes

The TV's loudness is set on the TV or receiver and on the default sink, so every application's
own playback stream (a PulseAudio sink input) belongs at 100%. While Assist listens it turns
other sound down, and WirePlumber can remember that lower level as the program's volume for its
next stream. As a safety net the bridge (`bigscreen_bridge/app_volumes.py`) sets every stream
that is not at 100% to 100% (`pactl set-sink-input-volume <index> 100%`):

- once when the bridge starts (so after the computer restarts), every stream;
- each time Assist's `state` goes back to `idle` from any other state, every stream;
- for a stream the bridge sees for the first time, that stream only. New streams are noticed
  from the stream listing the bridge reads every 10 s, so it can take up to 10 s.

It never acts while Assist's state is anything but `idle`: Assist is turning sound down then.
What is due, a stream first seen during a turn included, waits until Assist is idle again. An
Assist that is not on the bus counts as idle. It changes only the volume of playback streams:
never their mute, never the default sink and never a recording stream; a stream already at
100% gets no command. It does not keep forcing: a volume changed by hand in between stays until
the next of those moments. One line is logged at INFO when it changes something, with the
number of streams and the applications' names. Without `pactl` it logs that once and does
nothing; a `pactl` that fails is logged once per run of failures, and a listing that failed is
tried again after 30 s. It is on by default; `"reset_app_volumes": false` in `config.json`
turns it off (restart the bridge after changing it). Nothing in the snapshot changes.

### Couchloom Cast

Couchloom Cast's receiver (`couchloom-castd`) is a fourth component, `cast`, on
`org.bigscreen.Cast` at `/org/bigscreen/Cast`, with the same contract. The snapshot's `features`
lists `cast` for a bridge that knows it; `components.cast` is present while the receiver runs.

Its `State` and `state` are `idle`, `starting`, `degraded`, `opening`, `ready`, `playing` or
`paused`. Its `get_state` is a redacted view made for Home Assistant: `enabled` (false until the
television's owner shares Couchloom Cast with Home Assistant; then nothing else is reported),
`now_playing` (`null`, `{"private": true, "status"}` for a private session, or `{"private": false,
"status", "media_type", "player", "live", "duration", "sender_role", "title"?, "source"?}`),
`queue_length`, `queue_paused`, `controls` (what Home Assistant may use for what plays now),
`volume_mode`, `cec` (`connected`, `tv_power`, `active_source`) and `pending_requests`. Never a
sender's name or device, a media reference, artwork, a position, an id or anything of a private
session. `player` is the application's id (`vacuumtube`, `stremio`, `couchside`, `direct`...):
the playback itself is the application's player in this snapshot, so a client creates no second
media player for it.

| Bridge command | Cast command | Arguments |
| --- | --- | --- |
| `cast_send` | `send` | `url` (http or https), `action` optional `play_now` or `ask`, `start_time` optional seconds 0 to 172800 |
| `cast_enqueue` | `enqueue` | `url` |
| `cast_stop` | `stop` | none |
| `cast_control` | `control` | `action`: `play`, `pause`, `next` or `previous` |

`capabilities` lists only the commands the owner allows Home Assistant; the receiver applies the
interruption rule set for Home Assistant (a `play_now` may become `ask` or a queue entry) and its
own checks. A repeated request id returns the first reply and casts nothing again. Events: only
`component_available` and `component_unavailable`.

Couchloom Cast may hold an interruption as `cast` (below): it guards the player while its TV app
shows a decision over another application, and the bridge's `Control` `focus` gives the focus
back afterwards.

## Media interruptions

An overlay, the screensaver, the assistant or Home Assistant can pause what is playing
and have it resumed afterwards. This builds on the pause receipts of
`resume_previously_paused`: an interruption *holds* the players that were playing when
it began. A hold is *settled* once the player is paused with the same content, whether
the bridge paused it or the application paused itself (Stremio TV pauses when it loses
focus); settling records the ordinary receipt.

A film the viewer pauses around the beginning stays paused, except in the cases listed below. A pause is
undone at `End` only when one of these holds:

- The bridge made it: its last reading before that said playing, and it sent the pause within half a second
  of asking for that reading (after a slower answer it asks once more).
- The player paused by itself after `Begin` or `Guard` was answered: a reading the bridge asked for after
  it sent the answer said that it was still playing. Callers show a surface that takes the keyboard only
  after the answer, so an application cannot lose the focus to it earlier. The bridge asks the players it
  holds and has not paused as soon as the answer is out, also while a launch or another player keeps it
  busy.

A reading is what the application reports, which may be older than the question (table below). Where an
application with a control hook also has an MPRIS player, that player is a second witness, and only against
the bridge: once it has announced a pause, the hook's "playing" proves nothing, and once it announces that
the film plays again, the film is the viewer's.

Any other pause counts as the viewer's: the player is not held, and nothing starts it (an open audio device
is still closed for `release_audio`). A pause sent through the bridge (`pause`, `pause_active`,
`pause_all`) is the viewer's too, also while it or `Begin` waits for a launch, when the launch has only just
started the film, and for 2 seconds after an application accepted it without pausing yet.

An interruption also takes over every player that another one has paused, also when the player pauses while
it begins, so that ending the other one does not start it.

What remains depends on how soon the bridge learns what the viewer did in the application itself:

| Application | A pause is known to the bridge |
| --- | --- |
| Stremio TV | once its page has published it, which it does at the change |
| VacuumTube with its MPRIS player | once that player has announced it; the control socket alone trails by up to 1 second |
| VacuumTube without one | up to 1 second later (it publishes its state once a second) |
| Flimmer, which has no MPRIS player | up to 0.5 seconds later (it publishes its state twice a second) |
| Any other MPRIS player | once it reports it |

These delays were read from the applications' source code; they have not been measured on a television. An
application that is busy or hangs takes longer, and the bridge cannot tell. In these cases a film the viewer paused is played at `End`:

- **Just before the bridge's pause, or before the answer:** the viewer pauses in the application, and the
  bridge does not know yet when it sends its own pause, or when it reads the player after the answer. This
  is the time in the table plus one round trip. The bridge limits the time between its question and the
  sending of its pause to half a second; it does not limit how long the application then takes to act on
  it, and a viewer's pause that the application handles first is taken for the bridge's.
- **After the answer**, a viewer's pause that reaches the application directly looks like a pause of its own.
  This concerns a `Guard`, and a `Begin` whose own pause is still waiting (for a launch, up to 25 seconds)
  or was refused.
- **After the bridge's pause**, a viewer who plays and pauses again before the bridge has seen it play. Where
  an MPRIS player announces both, they count, also when the bridge hung meanwhile. Stremio TV announces the
  change on its control interface too, and the bridge reads it at once: one round trip, or as long as the
  bridge hangs, if its MPRIS player is missing. Flimmer: up to 0.5 seconds and that round trip, or as long
  as the bridge hangs. VacuumTube without its MPRIS player: up to 1 second and the 2 seconds between two
  readings, longer behind a slow command.

The price is that some films stay paused although the viewer did not pause them:

- **A caller whose own deadline passes without an answer** and that shows its surface: an application that
  then pauses itself stays paused, also when the late answer is adopted and ended.
- An application that pauses itself before it has answered the reading that follows the answer, or that did
  not answer it.
- A film that the bridge paused although two answers in a row took more than half a second. After a plain
  `Begin` that was answered before that pause, the reading after the answer usually still counts; with
  `release_audio`, whose answer waits for the pause, the film stays paused.
- An application whose MPRIS player says paused, or announces late that it plays, while its hook says
  playing: for example when an interruption begins right after another one ended, before VacuumTube's player
  has announced the play. An application with a second MPRIS player that stays paused is not resumed at all;
  the bridge cannot tell which of them shows the film, so it does not let one that plays outweigh one that
  is paused.

When the bridge leaves a player paused at `End` that the interruption held, it writes one line to the journal
with the application, the owner and the reason, and no title.

Ending an interruption resumes a player only if its receipt still exists, its content
is unchanged, it is still paused, and no other interruption holds it. A player the user
resumed, stopped, changed or commanded meanwhile is left alone, and its receipt is
dropped. An interruption that begins while another holds a paused player takes its own
hold, so the player stays paused until both have ended. Music Assistant's player is
never held. An interruption older than 6 hours is dropped without resuming anything.

Whether an interruption's players may resume can be said when it begins and when it ends, with the
option `resume` (boolean):

- What `End` says wins. Without it, what `Begin` said applies, however the interruption ends: a plain
  `End`, or an owner that crashed, restarted or left the bus. Said by neither: the rules above.
- `true`: the rules above. It starts nothing that they would not start, so an interruption dropped
  after 6 hours resumes nothing either.
- `false`: its players stay paused, also once every other interruption that held them has ended. One
  interruption that ends with `false` is enough, in whatever order they end and whatever the others
  say; after 6 hours it counts too. Only the interruption that ends is asked: `false` given to `Begin`
  does nothing if its `End` says `true`.

At most 64 interruptions run at a time, of all owners together, and at most 16 of them of
`home_assistant`, so that a client cannot take the room of the television's own components. One more
is refused and pauses nothing: `busy` over the WebSocket and MQTT, the D-Bus error
`org.bigscreen.Bridge.Error.Busy` for `Begin` and `Guard`. Trying again without options does not help;
there is room once one has ended or expired (when `home_assistant` has 16, one of its own).

Interruptions live in memory: a bridge restart forgets them and resumes nothing.
The updater restarts the bridge only while nothing plays, so a player paused by an
interruption at that moment stays paused.

WebSocket commands, for Home Assistant (the owner is always `home_assistant`):

- `{"id", "command": "interrupt_begin", "reason"?, "resume"?}` → `{"interruption_id": "<id>"}`.
  It answers within about a second even while an application is launching; the
  pausing finishes in the background and is announced in the next state.
- `{"id", "command": "interrupt_begin", "reason"?, "release_audio": true, "resume"?}` →
  `{"interruption_id", "players": [...]}` (below).
- `interrupt_begin` also takes `"display": "keep"` (see "A film that has the whole display").
- `{"id", "command": "interrupt_end", "interruption_id", "resume"?}` → `{}`. An unknown id does
  nothing, and so does the id of an interruption that `home_assistant` does not own: a client can
  read those in the snapshot but not end them. `id` stays the request's own id.

A Home Assistant interruption ends only by `interrupt_end` or after 6 hours; a dropped
WebSocket does not end it, so a network fault never resumes a film.

Players paused for an interruption appear in the snapshot's existing `paused_by_bridge`
list, like any other pause the bridge made.

The snapshot also lists the interruptions themselves, for a bridge whose `features` have
`interruption_list`. The key is new; a client that does not know it ignores it:

```json
"interruptions": [{"id": "…", "owner": "assist", "reason": "assist_speech", "players": ["app:stremio"],
                   "resume": true, "release_audio": true, "released": {"app:stremio": true}}]
```

The rows are those of `List` (see "Local command and request interfaces"): `resume` only if it was
given at the start, `release_audio` and `released` only for one that asked for the sound. The list is
empty while nothing interrupts. Clients get a new state when an interruption begins, ends or expires,
and when its players or a `released` value change. One whose pausing outlasts the answer to its
`Begin` is announced at once, and again when the pausing is done. `reason` is the caller's own text and
reaches every client, and the MQTT `state` topic where MQTT is on.

### Asking for the sound

A paused player may keep the audio device to itself: Stremio TV's Dolby or DTS passthrough opens
the ALSA device directly, and a plain pause leaves it open. An interruption begun with
`release_audio: true` also has the device closed:

- every playing player is paused as always, with `{"command": "pause", "release_audio": true}`
  where the app lists the capability `release_audio`, and a plain pause elsewhere;
- a player that is already paused but reports `audio_open: true` gets the same command. It is not
  held, so `End` never starts it;
- Music Assistant's player is left alone, as always.

The answer comes once every player that reports `audio_open` has closed the device, and after 3
seconds in any case, pauses included (an ordinary interruption still answers within 1 second). Set
a client timeout of at least 4 seconds. It blocks rather than answering "pending" because the
caller opens its own sound next and needs to know. Work that takes longer goes on in the
background, and `List` shows the device as it is when asked. Per player it names:

```json
{"interruption_id": "…",
 "players": [{"player": "app:stremio", "app": "stremio", "released": true}]}
```

`released` is `true` (closed), `false` (not closed in time, or playing again) or `null` (the
app cannot tell: a Stremio TV without the capability, and every MPRIS player). `app` is `null` for
an MPRIS player the bridge cannot name. An empty list means nothing was playing and nothing
reported an open device. A Stremio TV without the capability is only paused; it frees the device
only when its window loses the focus, so nothing confirms it.

An explicit player command during the interruption takes the player back as always, and ends the
wait for it. The bridge logs which apps released the device and, at the end, whether players may
resume; never titles or the reason.

### A film that has the whole display

Dolby Vision films are played by a program outside the desktop, which has the whole display meanwhile: no
window can be seen. The session service `org.bigscreen.ExclusiveDisplay` says so and gives the display back
on request (`Yield`), until that is ended (`EndYield`). Without that service, or while its state is `free`,
nothing in this section applies. The bridge never starts the service. While the display is in use:

- **An interruption gets the desktop.** `Begin` and `Guard` both pause the film (it cannot go on without the
  display) and the bridge calls `Yield`. They answer as quickly as always, which may be before the desktop is
  back; that takes about a second, at most 5. The bridge asks once for all interruptions together and gives
  the claim up when the last of them has ended, before it resumes the film; if one ended with `resume: false`
  the film stays paused. A film that was paused already gives way too, and stays paused.
- **`"display": "keep"`**, an option of `Begin` and `interrupt_begin`, pauses the film and leaves it the
  display, with the picture standing: for an owner that only needs the sound, or that draws into the
  picture. It changes nothing while the display is free. `List` shows it. Any other value is refused, and
  so is the option by a bridge that does not know it (`InvalidArgs`, `invalid_request`): call again without.
- **`focus`, `open` and `open_uri` of another application** get the desktop first, and the film stays paused.
  If the display does not come back within 5 seconds the answer is `busy` and nothing is launched. The
  application of the film is in front already.
- **`screen_off`** takes the display from the film first, which stays paused.
- **The snapshot** has the film's application as `active_app`, whatever window the desktop has active, so the
  speaker's hold and the `*_active` commands follow the film. `power.display` is on, without asking the
  desktop, which has no screen. The film itself is that application's `media`, as always.

The service drops a claim after one hour. An interruption that lasts longer goes on, and its film stays paused,
but another film may take the display then.

## Local command and request interfaces (session bus)

Three more interfaces sit at `/org/bigscreen/Bridge` on the name `org.bigscreen.Bridge`:

| Interface | Member | |
| --- | --- | --- |
| `org.bigscreen.Bridge.Interruptions` | `Begin(s owner, s reason) → s id` | pause what plays |
| | `Guard(s owner, s reason) → s id` | pause nothing; resume what paused itself after the answer |
| | `Begin(s owner, s reason, s options) → s result` | `options` `{"release_audio": true}`: also free the audio device; `{"resume": false}`: leave its players paused however it ends; `{"display": "keep"}`: leave a film the whole display |
| | `End(s id)` | end it, resuming per the rules above |
| | `End(s id, s options)` | `options` `{"resume": false}`: leave its players paused |
| | `List() → s` | JSON `[{"id", "owner", "reason", "players": [...]}]` |
| `org.bigscreen.Bridge.Control` | `Execute(s request) → s reply` | allow-listed commands |
| `org.bigscreen.Bridge.Requests` | `Glance(s request) → s reply` | a camera request or a card selection for Home Assistant |

`Begin` and `Guard` take an `owner` of `glance`, `ambient`, `assist` or `cast` (else the D-Bus
error `org.bigscreen.Bridge.Error.InvalidOwner`) whose name is on the bus (else
`org.bigscreen.Bridge.Error.UnknownOwner`), and a `reason` of at most 128 characters
(control characters are removed). They reply within a second, also while the bridge
is busy; `End` waits for the pausing to finish first. When the owner's name leaves the
bus, its interruptions end as if the plain `End` was called, so a component that crashes never
leaves the TV paused, unless it gave `Begin` `{"resume": false}`. A component calls `Begin` before
it shows a surface that takes the keyboard, waits for the answer, and calls `End` after it has given
the keyboard back. An application that pauses itself before the answer is not resumed. That includes a
caller that stopped waiting and showed its surface without one.

D-Bus has no optional arguments, so the forms with options are the same members with one more
string argument, a JSON object (at most 16 KiB; any other key or type is
`org.freedesktop.DBus.Error.InvalidArgs`). `Begin` with options returns the JSON object of
`interrupt_begin` instead of the bare id. A bridge without them answers
`org.freedesktop.DBus.Error.UnknownMethod`: call the plain form then. In `List` an interruption
begun with `resume` also has `"resume": true | false`, as given to `Begin`. One that asked for the
sound also has `"release_audio": true` and `"released": {"<player>": true | false | null}`, read at
that moment, for the players that are still its own.

`resume` on `Begin` is newer than the other options. A bridge that has the options but not this one
refuses it with `org.freedesktop.DBus.Error.InvalidArgs` (over the WebSocket `invalid_request`), and
one without options answers `UnknownMethod`. Neither has started anything then, and introspection does
not tell the first apart, so just try. A caller that wants the film to stay paused:

1. calls `Begin` with `{"release_audio": true, "resume": false}`. Accepted: done, also if it crashes;
2. on `InvalidArgs`, calls it again with `{"release_audio": true}`; on `UnknownMethod`, calls the plain
   `Begin`;
3. after either of these, sends `{"id", "command": "pause", "app": "<app>"}` to `Control.Execute` at once, for
   every `app` in `players` that is not null (after a plain `Begin`: every app that was playing). An
   explicit command takes the player back, so no interruption resumes it any more, and pausing a
   paused player changes nothing else;
4. still ends the interruption, with `{"resume": false}` where `End` takes options.

What is left with such a bridge: a crash between steps 2 and 3, and a player with `app` `null`, which
`Control` cannot name. There the film may resume.

`Control.Execute` accepts only `get_state`, `focus`, `play`, `pause`, `stop`, `seek`,
`set_volume`, `mute`, `unmute`, `update_check` and `update_install`, with the arguments and
validation of the WebSocket commands of the same name; anything else is `unsupported`. Request ids are remembered
like a WebSocket session's (a repeated id returns the first reply).

`Requests.Glance` takes `{"request_id", "command": "show" | "open", "arguments"}` for
camera content that names an `entity` and has no `sources` (`content.type` `camera`, or
the `camera` and `cameras` experiences); any other `show` or `open` is `invalid_request`. The bridge
sends it to every connected client as a `glance_request` event and answers
`result: {"delivered": true}` when it was sent to at least one, `unavailable` when it was sent to none and
`unsupported` while Glance is not on the bus. Delivered means sent, not granted. **Every** paired client
with an open connection counts, also one that ignores the event, such as a remote on a phone: no client
tells the bridge that it is Home Assistant. So `delivered` does not say that Home Assistant is connected.

It also takes a selection made on a card with the remote: `{"request_id", "command": "select",
"arguments": {"overlay_id", "ref"}}`, where `ref` is that of the chosen item or action (see Cards)
and nothing else is allowed. It goes out as the same `glance_request` event, with the same answers;
from a Glance that does not list `card_select` in the `features` of its `get_state` it is
`unsupported`. The bridge does not check that the card with this `ref` is on screen. Delivered means
sent, not played: Glance closes the card then, and nothing happens if only other clients than Home Assistant
were connected.

The bridge does not verify who on the session bus makes the request, it broadcasts a repeated
`request_id` again, and every paired WebSocket client receives the `ref`. What protects a selection is
the Home Assistant integration: it redeems a `ref` once, and only for the television it was made for.

Both replies use the components' envelope, without `type`: `{"id", "ok": true, "result"}`
or `{"id", "ok": false, "error": {"code", "message"}}`, with the components' closed list
of codes. The bridge's own codes are mapped: `internal_error` → `internal`;
`command_timeout`, `readiness_timeout`, `state_not_confirmed` → `timeout`;
`unknown_app`, `not_installed`, `up_to_date` → `not_found`; `playing` → `busy`; others not in
the list → `unavailable`.
A request that is not JSON, has no usable id, or is larger than 16 KiB is answered with
the id `""`. Diagnostics list `Control` requests with the transport `local`.

Trust model: the session bus belongs to the logged-in user, who can already read the
bridge's configuration and token, as for the Status interface. These interfaces add no
access beyond that, and `Control` can do less than a paired client.

## Updates

The bridge's own updater (`bigscreen-bridge-update.service`, run nightly by its timer) can also be
started by hand. The snapshot has the key `update`:

```json
"update": {"installed": "0.5.0", "latest": "0.5.1", "available": true,
           "release_url": "https://github.com/Plasma-Bigscreen-Suite/bigscreen-bridge/releases/tag/v0.5.1",
           "channel": "stable", "auto": true,
           "checked_at": "…Z", "check_error": null,
           "running": false, "phase": "idle", "target": null,
           "last_result": {"outcome": "updated", "version": "0.5.1", "from": "0.5.0",
                           "message": "Updated 0.5.0 -> 0.5.1", "at": "…Z"}}
```

- `latest` is the newest release on the configured `channel`; `latest`, `available` and
  `checked_at` are `null` until a check has answered. `check_error` is the last check's failure
  (`GitHub unreachable (URLError)`, `GitHub rate limit reached; trying again next time` …) or `null`.
- `running` is true while `bigscreen-bridge-update.service` runs, or for up to 30 s after the bridge
  asked systemd to start it. `phase`: `idle`, `starting`, `checking`, `waiting` (for playback to
  stop), `installing`; `target` is the version being installed.
- `last_result` is the last install attempt, or `null`: `outcome` `updated`, `rolled_back` (the new
  version did not become healthy and the previous one runs again), `failed` (nothing was changed),
  `postponed` (still playing after 4 hours) or `skipped` (that release failed before); `message`
  is the updater's own journal line.
- The updater writes this record (`~/.local/share/bigscreen-bridge/update-status.json`), so it
  survives the restart that an update causes. Reading the state never calls GitHub.

Commands (WebSocket and `org.bigscreen.Bridge.Control`; not MQTT, where they are `unsupported`):

- `{"id", "command": "update_check"}` → the `update` object after asking GitHub's release list.
  A check within a minute of the last one answers from the cache. Fails with `unavailable` when
  GitHub cannot be reached. The bridge also checks by itself every 6 hours.
- `{"id", "command": "update_install", "even_if_playing"?: false}` →
  `{"started": true, "installed", "version", "interrupts_playback"}`. Writes
  `update-request.json` and runs `systemctl --user start --no-block bigscreen-bridge-update.service`,
  so the reply comes before the update restarts the bridge; the outcome is in `update.last_result`
  once the bridge is back. Errors: `playing` (something plays and `even_if_playing` is not true:
  ask the person, then send it again with `even_if_playing: true`), `up_to_date`, `busy` (an
  update is already installing), `unavailable` (GitHub or systemd failed), `invalid_request` (any
  other argument). Nothing in the request chooses what is installed: always the newest release on
  the configured channel, from the updater's own source, with its checksum check, health check and
  rollback. A manual update installs even with `"auto": false` and retries a release that failed
  before. While the nightly run waits for playback to stop, `update_install` makes it go ahead
  within seconds instead of starting another run.

"Playing" is the updater's own test: any application or MPRIS session in `state` `playing`.

## Events

Every connected client receives `{"type": "event", "event": "<name>", "at": <UTC
seconds>, "data": {...}}`, after the state frame that carries the change. The bridge
derives them by comparing successive component states:

| Event | `data` |
| --- | --- |
| `component_available`, `component_unavailable` | `component` |
| `assist_activated` | none |
| `assist_completed` | `outcome`: `done`, `cancelled` or `error` |
| `ambient_started` | `source`, `collection` |
| `ambient_stopped` | none |
| `overlay_shown` | the overlay's fields (below), `priority`, `expires_at` |
| `overlay_expanded`, `overlay_minimized` | the overlay's fields, `presentation` the new one |
| `overlay_updated` | the overlay's fields |
| `overlay_hidden` | the overlay's fields, `reason` |
| `overlay_dismissed` | the overlay's fields, `presentation` the last one, `reason` |
| `experience_opened`, `experience_closed` | `experience` |

A component that appears reports only `component_available`, whatever it shows.
`assist_completed.outcome`
is Assist's `last_outcome` when it reports one; otherwise it is inferred from the state
it left (`error` → `error`; `responding`, `executing` → `done`; any other → `cancelled`).
Data values are ids, types and numbers only, at most 128 characters: never titles, URLs
or anything a person said. Events are not sent over MQTT.

`glance_request` (see above) is the one event a client is asked to act on: Home Assistant
answers it with an ordinary `glance_show` or `glance_open` carrying signed sources. Its `data` is
the request as Glance made it (`request_id`, `command`, `arguments`). With `command` `select` it is a
selection on a card, and what the `ref` stands for is the client's to know; a client that does not
know the command ignores it.

### An overlay's life

The snapshot key `features` lists `overlay_lifecycle` for a bridge that reports overlays as
described here (`components`, `events`, `interruptions` and `overlay_lifecycle`). Every overlay
event carries the overlay's fields `overlay_id`, `key`, `content_type`, `presentation`, `camera`
(the entity of a single camera, else null) and `experience` (the experience id, else null), null
when Glance does not report one. They are derived from successive Glance states (`active`, and
`last_dismissed` from a Glance with the `overlay_events` feature):

- `overlay_shown`: an overlay came on screen, new or back from the queue. `expires_at` (UTC
  seconds) is null for one shown until it is dismissed (`glance_show` with `duration` 0).
- `overlay_expanded`, `overlay_minimized`: its presentation grew or shrank.
- `overlay_updated`: a `glance_show` with the same `key` changed its `key`, `content_type`,
  `camera` or `experience` in place; `overlay_id` stays the same.
- `overlay_hidden`, `reason` `preempted`: a higher priority overlay took the screen and this one
  waits in Glance's queue; it comes back with `overlay_shown`. Only a Glance with
  `overlay_events` tells this apart; with an older one only the other overlay's `overlay_shown`
  is sent.
- `overlay_dismissed`: it is gone for good. `reason` is Glance's own (`last_dismissed.reason`:
  `timeout`; `user`, a person pressed Back or a button on the remote, spoke or used the command
  line; `command`, an automation through the bridge; `locked`; `error`, a camera without a
  picture for 2 minutes), `unavailable` when Glance left the session bus while it showed the
  overlay (sent before `component_unavailable`), or `unknown` from a Glance that reports no
  reason. An overlay that came and went between two reads of Glance's state, and a queued one
  that was dismissed, are reported from `last_dismissed` alone, with the fields it has.

Events go only to the clients connected when they happen; they are never stored or sent again.
A client that connects reads the overlay on screen from `components.glance.active` and the last
dismissal from `components.glance.last_dismissed` in its first state frame.

`glance_expand`, `glance_minimize` and `glance_dismiss` also take `key` (`[a-z0-9_.-]`, 1 to 64
characters) instead of `overlay_id`; with `overlay_id` or `all` as well it is `invalid_request`.
A Glance with the `key_targets` feature gets the key itself (and also dismisses a queued
overlay by it). For an older Glance the bridge looks the key up in `active` and forwards that overlay's `overlay_id`;
`not_found` when no overlay with that key is on screen. An overlay shown with `duration` 0 stays
until one of these, a person, or Glance itself (session lock, a dead camera) ends it.

## The active application under an overlay

KWin reports only normal windows, so while Glance shows an interactive or fullscreen
surface (which takes the keyboard) no window is active. While Glance reports
`interactive` or `fullscreen` and no window is active, `active_app` stays the
application of the last active window, if that window still exists; `now_playing` and
the `*_active` commands follow it. When a window report has no active window, the
bridge reads Glance's state before it announces the change.
