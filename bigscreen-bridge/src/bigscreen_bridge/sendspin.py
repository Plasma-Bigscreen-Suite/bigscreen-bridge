"""Read-only Sendspin status, whether or not the Couchside UI is running.

Couchside's Flatpak supervises the Sendspin daemon. It either dials Music Assistant
(`sendspin daemon --url ws://HOST:PORT/sendspin`) or listens on a TCP port that Music
Assistant connects to. Without talking to either, the bridge reads:

- `sendspin_port` from Couchside's settings (nothing else from that file);
- `/proc/net/tcp` and `/proc/net/tcp6`: a listening socket on the port means the daemon
  is up, an established one means Music Assistant is connected;
- the tail of the daemon log Couchside keeps: its client ID (Music Assistant's player
  ID for this TV), pairing codes and failures (the daemon only logs them; Couchside's
  own patterns, from sendspin 9.1.0) and the server it admitted;
- Couchside's `sendspin.status`, the supervisor's own record (`state`, `exit_code`, and
  `reason` while it holds the speaker off: `state` is then `held`, see speaker_hold.py).
  Newer Couchside versions add `mode` (`dial` or `listen`), `server` (the URL dialled)
  and `connected` (true, false, or null when it cannot tell). With `mode` `dial` and a
  sane `server`, nothing listens on the port: the daemon is up while `state` is
  `running`, and the connection comes from `connected`, else from an established socket
  to the server's port. Anything else is read as before, from the listening port.
"""

import asyncio
import ipaddress
import json
import logging
import re
from pathlib import Path
from urllib.parse import urlsplit

LOG = logging.getLogger(__name__)
FLATPAK = "io.github.shreyasajj.Couchside"
DEFAULT_ROOT = Path.home() / ".var/app" / FLATPAK
DEFAULT_PORT = 8937
LOG_TAIL_BYTES = 65536
LOG_LINES = 20
LINE_LIMIT = 300
STATUSES = ("not_running", "waiting_for_server", "connected", "pairing_required", "pairing_failed", "held")
REASON_LIMIT = 64
MODES = ("dial", "listen")
SERVER_LIMIT = 256
_HOSTNAME = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))*")

LISTEN, ESTABLISHED = "0A", "01"
_STARTED = re.compile(r"Starting Sendspin daemon: (?P<v>\S+)")
_CODE = re.compile(r"Pairing required: enter pairing code (?P<v>.+?) on the server\.")
_FAILED = re.compile(r"Pairing failed: (?P<v>.+)")
_ADMITTED = re.compile(r"Admitted server '(?P<v>[^']+)'")


def _address(hex_address):
    """The kernel's hex address: 32-bit words in host (little-endian) byte order."""
    raw = bytes.fromhex(hex_address)
    raw = b"".join(raw[i : i + 4][::-1] for i in range(0, len(raw), 4))
    address = ipaddress.ip_address(raw)
    mapped = getattr(address, "ipv4_mapped", None)
    return str(mapped or address)


def parse_sockets(text, port):
    """(listening, peers) for `port` in a /proc/net/tcp or tcp6 table."""
    listening, peers = False, []
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 4:
            continue
        local, remote, state = fields[1], fields[2], fields[3]
        try:
            if int(local.rsplit(":", 1)[1], 16) != port:
                continue
            if state == LISTEN:
                listening = True
            elif state == ESTABLISHED:
                peers.append(_address(remote.rsplit(":", 1)[0]))
        except (ValueError, IndexError):
            continue
    return listening, peers


def parse_remote(text, port, address=None):
    """Remote addresses of established connections to `port` (at `address`, when given)."""
    peers = []
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 4 or fields[3] != ESTABLISHED:
            continue
        try:
            host, remote_port = fields[2].rsplit(":", 1)
            if int(remote_port, 16) != port:
                continue
            peer = _address(host)
        except ValueError:
            continue
        if address is None or peer == address:
            peers.append(peer)
    return peers


def parse_server(url):
    """(host, port, ip) of a `ws://` or `wss://` URL Couchside dials, or None when it is not
    a sane one. `ip` is the normalised address when the host is an IP literal, else None."""
    if not (isinstance(url, str) and 0 < len(url) <= SERVER_LIMIT and url.isascii()):
        return None
    if not url.isprintable() or any(char.isspace() for char in url):
        return None
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if parts.scheme not in ("ws", "wss") or not host or "@" in parts.netloc:
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is None and not _HOSTNAME.fullmatch(host):
        return None
    if port is None:
        port = 443 if parts.scheme == "wss" else 80
    if not 0 < port < 65536:
        return None
    if ip is not None:
        ip = str(getattr(ip, "ipv4_mapped", None) or ip)
    return host, port, ip


def parse_log(text):
    """Pairing state since the daemon last started, and the last lines of the log."""
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    pairing = code = error = server = player_id = None
    for line in lines:
        if match := _STARTED.search(line):
            pairing = code = error = server = None
            player_id = match["v"][:128]
        elif match := _CODE.search(line):
            pairing, code, error = "required", match["v"].strip()[:64], None
        elif match := _FAILED.search(line):
            pairing, code, error = "failed", None, match["v"].strip()[:LINE_LIMIT]
        elif match := _ADMITTED.search(line):
            pairing, code, error, server = None, None, None, match["v"][:LINE_LIMIT]
    tail = [line[:LINE_LIMIT] for line in lines[-LOG_LINES:]]
    return {
        "pairing": pairing,
        "pairing_code": code,
        "pairing_error": error,
        "server_name": server,
        "player_id": player_id,
        "lines": tail,
        "last_line": tail[-1] if tail else None,
    }


def read_port(path):
    try:
        port = json.loads(Path(path).read_text()).get("sendspin_port")
    except (OSError, ValueError, AttributeError):
        return DEFAULT_PORT
    return port if type(port) is int and 0 < port < 65536 else DEFAULT_PORT


def read_supervisor(path):
    """Couchside's `sendspin.status`: {"state", "exit_code", "reason", "mode", "server",
    "connected"}, or None without one. A value of the wrong kind is None."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    state, code, reason = data.get("state"), data.get("exit_code"), data.get("reason")
    if not (isinstance(reason, str) and reason.isprintable()):
        reason = ""
    mode, server, connected = data.get("mode"), data.get("server"), data.get("connected")
    return {
        "state": state[:32] if isinstance(state, str) else None,
        "exit_code": code if type(code) is int else None,
        "reason": reason[:REASON_LIMIT] or None,
        "mode": mode if mode in MODES else None,
        "server": server if parse_server(server) else None,
        "connected": connected if type(connected) is bool else None,
    }


def read_tail(path, size=LOG_TAIL_BYTES):
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            end = fh.tell()
            fh.seek(max(0, end - size))
            data = fh.read()
    except OSError:
        return None
    if end > size:
        data = data[data.find(b"\n") + 1 :]  # drop the partial first line
    return data.decode("utf-8", errors="replace")


class SendspinMonitor:
    def __init__(self, root=DEFAULT_ROOT, proc=Path("/proc")):
        self.root, self.proc = Path(root), Path(proc)
        self.lines = []
        self.state = {
            "available": False,
            "status": "not_running",
            "listening": False,
            "port": DEFAULT_PORT,
            "music_assistant_connected": False,
            "server_address": None,
            "connection": "listen",
            "pairing_code": None,
            "pairing_error": None,
            "server_name": None,
            "player_id": None,
            "supervisor": None,
            "hold_reason": None,
            "last_log": None,
        }
        self._previous = None

    def read(self):
        port = read_port(self.root / "config/couchside/settings.json")
        tables = []
        for table in ("net/tcp", "net/tcp6"):
            try:
                tables.append((self.proc / table).read_text())
            except OSError:
                continue
        state = self.root / ".local/state/couchside"
        text = read_tail(state / "sendspin.log")
        log = parse_log(text) if text is not None else parse_log("")
        return port, tables, log, text is not None, read_supervisor(state / "sendspin.status")

    async def refresh(self):
        port, tables, log, log_found, supervisor = await asyncio.to_thread(self.read)
        listening, peers = False, []
        for text in tables:
            found, more = parse_sockets(text, port)
            listening, peers = listening or found, peers + more
        pending = log["pairing"] == "required"
        # Dialling Music Assistant, nothing listens: the supervisor says whether the daemon runs.
        server = parse_server(supervisor["server"]) if supervisor and supervisor["mode"] == "dial" else None
        if server:
            host, server_port, ip = server
            up = supervisor["state"] == "running"
            connected = supervisor["connected"]
            if connected is None:  # Couchside cannot tell: an open connection to the server's port
                connected = any(parse_remote(text, server_port, ip) for text in tables)
            connected = up and connected
            address = host
        else:
            up, connected, address = listening, bool(peers), peers[0] if peers else None
        # The supervisor turned the daemon off on purpose (a video app is in front): not a fault.
        held = bool(supervisor and supervisor["state"] == "held")
        status = (
            "held"
            if held
            else "not_running"
            if not up
            else "pairing_failed"
            if log["pairing"] == "failed"
            else "pairing_required"
            if pending
            else "connected"
            if connected
            else "waiting_for_server"
        )
        self.lines = log["lines"]
        self.state = {
            "available": listening or log_found or supervisor is not None,
            "status": status,
            "listening": listening,
            "port": port,
            "music_assistant_connected": connected,
            "server_address": address,
            "connection": "dial" if server else "listen",
            "pairing_code": log["pairing_code"],
            "pairing_error": log["pairing_error"],
            "server_name": log["server_name"],
            "player_id": log["player_id"],
            "supervisor": supervisor,
            "hold_reason": supervisor["reason"] if held else None,
            "last_log": log["last_line"],
        }
        self._report(self.state["connection"], up, connected, port, address)
        return self.state

    def _report(self, mode, up, connected, port, address):
        """Log what changed: the daemon starting or stopping, in the way it reaches Music
        Assistant, and Music Assistant connecting or disconnecting."""
        current = (mode, up, connected)
        previous, self._previous = self._previous, current
        if previous is None or previous == current:
            return
        if previous[:2] != (mode, up):
            if up and mode == "dial":
                LOG.info("Sendspin is dialling Music Assistant at %s", address)
            elif up:
                LOG.info("Sendspin is listening on port %d", port)
            elif previous[1] and previous[0] == "dial":
                LOG.info("Sendspin stopped dialling Music Assistant")
            elif previous[1]:
                LOG.info("Sendspin stopped listening on port %d", port)
        if previous[2] != connected:
            LOG.info("Music Assistant %s Sendspin", "connected to" if connected else "disconnected from")
