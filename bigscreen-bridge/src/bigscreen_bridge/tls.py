"""The bridge's own TLS identity: a self-signed certificate that clients pin by fingerprint.

The certificate and its key live beside the config (`tls.crt`, `tls.key`, the key mode 0600), so
updates and restarts keep them. They are made with the `openssl` command at start-up when missing
or unusable. Clients never check names, dates or authorities: the SHA-256 of the certificate is
the identity (see docs/protocol.md, "Pinned TLS"). Without `openssl`, or when making a
certificate fails, the bridge serves plaintext only and says so once in the journal.
"""

import contextlib
import hashlib
import logging
import os
import shutil
import ssl
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .adapters import BridgeError
from .runtime_io import run

LOG = logging.getLogger(__name__)
CERTIFICATE = "tls.crt"
KEY = "tls.key"
DAYS = 36500  # clients do not check dates; a certificate that never expires never changes
OPENSSL_TIMEOUT = 30


@dataclass(frozen=True)
class Identity:
    context: ssl.SSLContext
    fingerprint: str  # SHA-256 of the DER certificate, 64 lowercase hex characters


def fingerprint(pem):
    """The pinned value: SHA-256 over the certificate's DER encoding, lowercase hex."""
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()


def tls_port(config):
    """The TLS listener's port, or None when it is turned off."""
    if config.get("tls", True) is False:
        return None
    port = config.get("port", 8765)
    return config.get("tls_port", port + 1 if port < 65535 else port - 1)


def _load(folder):
    """The identity in `folder`; raises when either file is missing or unusable."""
    certificate, key = folder / CERTIFICATE, folder / KEY
    for path in (certificate, key):
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError(f"{path.name} is not a regular file")
    if stat.S_IMODE(key.stat().st_mode) & 0o077:
        LOG.warning("TLS key was readable by others; restricting it to this user")
        key.chmod(0o600)
    pem = certificate.read_text()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certificate, key)  # also checks that the key matches
    return Identity(context, fingerprint(pem))


async def _generate(folder):
    """A new key and certificate, written beside the config only once both are complete."""
    work = Path(tempfile.mkdtemp(prefix=".tls-", dir=folder))
    try:
        await run(
            "openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
            "-sha256", "-nodes", "-days", str(DAYS), "-subj", "/CN=bigscreen-bridge",
            "-keyout", str(work / KEY), "-out", str(work / CERTIFICATE),
            timeout=OPENSSL_TIMEOUT,
        )  # fmt: skip
        (work / KEY).chmod(0o600)
        (work / CERTIFICATE).chmod(0o644)
        os.replace(work / KEY, folder / KEY)
        os.replace(work / CERTIFICATE, folder / CERTIFICATE)
    finally:
        shutil.rmtree(work, ignore_errors=True)


async def identity(folder):
    """The bridge's TLS identity, made when missing or unusable; None when TLS is unavailable."""
    folder = Path(folder)
    try:
        return _load(folder)
    except (OSError, ValueError) as exc:  # ssl.SSLError is an OSError
        if any((folder / name).is_symlink() or (folder / name).exists() for name in (CERTIFICATE, KEY)):
            LOG.warning(
                "The bridge's TLS certificate is unusable (%s); making a new one. Home Assistant "
                "pinned to the old one must pair again",
                type(exc).__name__,
            )
        else:
            LOG.info("Making the bridge's TLS certificate")
    try:
        for name in (CERTIFICATE, KEY):
            with contextlib.suppress(FileNotFoundError):
                (folder / name).unlink()
        await _generate(folder)
        return _load(folder)
    except (OSError, ValueError, BridgeError) as exc:
        LOG.warning("TLS is unavailable, serving plaintext only: %s", type(exc).__name__)
        return None
