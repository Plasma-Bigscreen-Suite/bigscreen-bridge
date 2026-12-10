"""Short-lived pairing codes shown on the TV, exchanged for a token per client.

The TV shows an 8-character code (on the Bridge status screen, read through the
session bus). A client sends it to `POST /pair` and receives its own bearer token.
Only a SHA-256 hash of each token is stored, in a user-private `clients.json` next
to the config. The config's original `token` keeps working.

A code lives 5 minutes and is withdrawn after 200 wrong guesses. While no client has
paired, a code is kept available all the time; afterwards one is made only on request
(`StartPairing()` on the session bus). Redeeming a code ends it at once. Codes and
tokens never reach logs, diagnostics, WebSocket replies other than `/pair`, or MQTT.

Limits, so that no single device on the LAN can keep the owner from pairing:
- each source address may try 20 times a minute; requests refused by that limit do not
  count anywhere else, so one noisy device cannot use up another device's attempts;
- all sources together may try 600 times a minute, which also bounds a guesser that
  spreads itself over many addresses;
- only a well-formed code (8 characters from the alphabet) counts as a wrong guess
  towards withdrawing the current code. With 30**8 (about 6.6e11) possible codes, 200
  guesses give at most a 3.1e-10 chance against one code. A single source at its limit
  makes at most 100 guesses in a code's 5 minutes, so withdrawing a code takes at least
  two sources working at full rate.
"""

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import time
from collections import OrderedDict, deque
from datetime import UTC, datetime
from pathlib import Path

from .adapters import BridgeError
from .diagnostics import utc

LOG = logging.getLogger(__name__)

ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"  # no 0/O, 1/I/L or U: readable from a sofa
CODE_LENGTH = 8
LIFETIME = 300
MAX_FAILURES = 200  # well-formed wrong guesses against one code
ATTEMPTS_PER_MINUTE = 20  # per source address
GLOBAL_ATTEMPTS_PER_MINUTE = 600  # all sources together
MAX_SOURCES = 256  # source addresses remembered for the per-source limit
MAX_CLIENTS = 32
NAME = re.compile(r"[^\x00-\x1f\x7f]{1,64}")
HASH = re.compile(r"[0-9a-f]{64}")


def normalize(code):
    """What a person typed, without spaces, dashes or case."""
    if not isinstance(code, str) or len(code) > 32:
        return None
    code = re.sub(r"[\s-]", "", code).upper()
    return code if len(code) == CODE_LENGTH and all(c in ALPHABET for c in code) else None


def source_key(address):
    """One rate-limit bucket per peer address: IPv4-mapped IPv6 as IPv4, without a zone index.

    Whole IPv6 addresses rather than /64 prefixes: on a home LAN every device shares one
    prefix, so a prefix bucket would let one device block all the others again.
    """
    if not isinstance(address, str) or not address:
        return "unknown"
    try:
        parsed = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return "unknown"
    mapped = getattr(parsed, "ipv4_mapped", None)
    return str(mapped or parsed)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Pairing:
    def __init__(self, path: Path, changed=lambda: None, clock=time.time, monotonic=time.monotonic):
        self.path = Path(path)
        self.changed, self.clock, self.monotonic = changed, clock, monotonic
        self.loaded = None
        self.clients = self._load()
        self.code = None
        self.expires = 0.0
        self.reason = None
        self.failures = 0
        self.attempts = deque()  # every source together
        self.sources = OrderedDict()  # source key -> deque of attempt times, least recent first
        self.last_paired = None
        self.timer = None

    # -- storage ----------------------------------------------------------------

    def _stamp(self):
        try:
            info = self.path.stat()
            return info.st_mtime_ns, info.st_size
        except OSError:
            return None

    def _reload(self):
        """Pick up `bigscreen-bridge-clients revoke` without a restart."""
        if self._stamp() != self.loaded:
            self.clients = self._load()

    def _load(self):
        self.loaded = self._stamp()
        try:
            data = json.loads(self.path.read_text())
            clients = data.get("clients", []) if isinstance(data, dict) else []
            if not isinstance(clients, list):
                raise ValueError("clients is not a list")
            # Only what `digest` writes: hmac.compare_digest raises on non-ASCII text.
            return [c for c in clients if isinstance(c, dict) and HASH.fullmatch(str(c.get("hash")))][
                :MAX_CLIENTS
            ]
        except FileNotFoundError:
            return []
        except (OSError, ValueError):
            LOG.warning("Paired clients file is unreadable; only the configured token is accepted")
            return []

    def _save(self):
        temporary = self.path.with_suffix(".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump({"clients": self.clients}, stream, indent=2)
        os.replace(temporary, self.path)
        self.loaded = self._stamp()

    # -- codes ------------------------------------------------------------------

    @property
    def automatic(self):
        """Nothing has paired yet, so a code is kept on screen."""
        return not self.clients

    def _expired(self):
        return self.code is not None and self.monotonic() >= self.expires

    def _issue(self, reason):
        self.code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
        self.expires = self.monotonic() + LIFETIME
        self.reason, self.failures = reason, 0
        self._schedule()
        LOG.info("Pairing code issued (%s), valid %d min", reason, LIFETIME // 60)
        self.changed()

    def _end(self):
        self.code, self.reason, self.failures = None, None, 0
        if self.timer:
            self.timer.cancel()
            self.timer = None

    def _schedule(self):
        """Replace or drop the code when it runs out, even if nobody is looking."""
        if self.timer:
            self.timer.cancel()
        try:
            self.timer = asyncio.get_running_loop().call_later(LIFETIME + 0.05, self.refresh)
        except RuntimeError:
            self.timer = None

    def refresh(self):
        """Expire the code; keep one available while nothing has paired."""
        self._reload()
        if self._expired():
            self._end()
            self.changed()
        if self.code is None and self.automatic:
            self._issue("unpaired")

    def start(self):
        """A person asked for a new code on the TV."""
        self._end()
        self._issue("requested")

    def public(self):
        """For the TV screen only (`Status()` on the session bus)."""
        self.refresh()
        if self.code is None:
            return None
        return {
            "code": self.code[:4] + "-" + self.code[4:],
            "reason": self.reason,
            "expires_at": utc(
                datetime.fromtimestamp(self.clock() + max(0.0, self.expires - self.monotonic()), UTC)
            ),
        }

    def summary(self):
        self._reload()
        return self._summary()

    def _summary(self):
        """For diagnostics: never the code itself."""
        active = self.code is not None and not self._expired()
        return {
            "active": active,
            "reason": self.reason if active else None,
            "paired_clients": len(self.clients),
            "last_paired_at": self.last_paired and self.last_paired["at"],
            "last_paired_name": self.last_paired and self.last_paired["name"],
        }

    # -- redeeming and checking -------------------------------------------------

    def _admit(self, source):
        """Count one attempt, or refuse it: per source first, then all sources together."""
        now = self.monotonic()
        for times in (self.attempts, *self.sources.values()):
            while times and now - times[0] > 60:
                times.popleft()
        for key in [key for key, times in self.sources.items() if not times]:
            del self.sources[key]
        key = source_key(source)
        mine = self.sources.pop(key, None) or deque()
        self.sources[key] = mine  # most recently used last
        if len(mine) >= ATTEMPTS_PER_MINUTE:
            raise BridgeError("rate_limited", "Too many pairing attempts; wait a minute")
        if len(self.attempts) >= GLOBAL_ATTEMPTS_PER_MINUTE:
            raise BridgeError("rate_limited", "Too many pairing attempts; wait a minute")
        while len(self.sources) > MAX_SOURCES:
            # Forget the least recently seen source; the global limit still holds for it.
            self.sources.popitem(last=False)
        mine.append(now)
        self.attempts.append(now)

    def redeem(self, code, name, source=None):
        self._admit(source)
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise BridgeError("invalid_request", "A client name of 1-64 printable characters is required")
        self.refresh()
        wanted = normalize(code)
        if self.code is None or wanted is None or not hmac.compare_digest(wanted, self.code):
            # Only a well-formed guess counts against the code: junk cannot withdraw it.
            if self.code is not None and wanted is not None:
                self.failures += 1
                if self.failures >= MAX_FAILURES:
                    LOG.warning("Pairing code withdrawn after %d wrong attempts", self.failures)
                    self._end()
                    self.refresh()  # a fresh code if nothing has paired yet
                    self.changed()
                elif self.failures == 1 or self.failures % 50 == 0:  # not one journal line per guess
                    LOG.warning("Rejected a pairing attempt (%d left)", MAX_FAILURES - self.failures)
            raise BridgeError("invalid_code", "The pairing code is wrong or has expired")
        if len(self.clients) >= MAX_CLIENTS:
            raise BridgeError("too_many_clients", "Too many paired clients")
        token = secrets.token_urlsafe(32)
        at = utc(datetime.fromtimestamp(self.clock(), UTC))
        self.clients.append(
            {"id": secrets.token_hex(8), "name": name, "hash": digest(token), "created_at": at}
        )
        self._save()
        self.last_paired = {"name": name, "at": at}
        self._end()
        LOG.info("Paired a new client: %s", name)
        self.changed()
        return token

    def accepts(self, token):
        if not isinstance(token, str) or not token:
            return False
        self._reload()
        wanted = digest(token)
        # Compare against every entry so the time taken does not say which one matched.
        return any([hmac.compare_digest(wanted, client["hash"]) for client in self.clients])


def main(argv=None):
    """`bigscreen-bridge-clients list` / `revoke <id>`: manage paired clients on the TV."""
    import argparse

    parser = argparse.ArgumentParser(prog="bigscreen-bridge-clients")
    parser.add_argument("--config-dir", type=Path, default=Path.home() / ".config" / "bigscreen-bridge")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="paired clients (never their tokens)")
    revoke = commands.add_parser("revoke", help="remove one client; its token stops working at once")
    revoke.add_argument("id")
    args = parser.parse_args(argv)
    pairing = Pairing(args.config_dir / "clients.json")
    if args.command == "list":
        for client in pairing.clients:
            print(f"{client.get('id', '?')}  {client.get('created_at', '?')}  {client.get('name', '')}")
        if not pairing.clients:
            print("No paired clients; the TV shows a pairing code.")
        return 0
    kept = [c for c in pairing.clients if c.get("id") != args.id]
    if len(kept) == len(pairing.clients):
        print(f"No client {args.id}")
        return 1
    pairing.clients = kept
    pairing._save()
    print(f"Revoked {args.id}")
    return 0
