"""Shared pieces of the native-adapter setup contract (adapter manifest v2).

Albert Cloud and a self-hosted Albert both issue v2 setup links that the
``albert-*-lifecycle connect`` commands redeem. Cloud's issuer lives in the
albert-cloud console (TypeScript); the self-hosted issuer is
``albert.native_links``. The client is ``albert.capture_installer``. This module
holds what the Python issuer and the client must agree on byte for byte.

Trust: a Cloud manifest must be signed by a key shipped in the wheel. A
self-hosted manifest must be signed by exactly the issuer key carried in the
setup link (``?issuer_key=``). The link is already the bearer secret that mints
the credential, so pinning the key in it adds tamper detection on the manifest
fetch without trusting anything the link holder could not already do. A
self-hosted manifest declares ``identity.issuer = "albert-self-hosted"`` and can
never pass as Cloud: Cloud mode verifies only against the shipped keys.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from ipaddress import ip_address
from urllib.parse import urlsplit, urlunsplit

CONTRACT_VERSION = "2.0"
MANIFEST_SCHEMA = "com.jiggai.albert.adapter-manifest"
SELF_HOSTED_ISSUER = "albert-self-hosted"
ISSUER_KEY_PARAMETER = "issuer_key"
ADAPTER_FAMILIES = ("claude-code", "codex", "openclaw")
CONNECT_COMMANDS = {
    "claude-code": "albert-claude-lifecycle connect",
    "codex": "albert-codex-lifecycle connect",
    "openclaw": "albert-capture connect",
}
DOCTOR_COMMANDS = {
    "claude-code": "albert-claude-lifecycle doctor --smoke",
    "codex": "albert-codex-lifecycle doctor --smoke",
    "openclaw": "albert-capture doctor --smoke",
}
MANIFEST_TTL_LIMIT_SECONDS = 3600
COMPENSATION_TTL_SECONDS = 600
CREDENTIAL_NOTICE = "Shown once; store only in the Albert-owned credential file."
# Host suffixes that never resolve on the public internet. Plain HTTP is
# accepted only for these and for non-global IP literals (Tailscale's
# 100.64.0.0/10, RFC 1918, loopback): traffic that stays on a private network.
PRIVATE_SUFFIXES = (".ts.net", ".local", ".internal", ".lan", ".home.arpa", ".localhost")
_ISSUER_KEY = re.compile(r"[A-Za-z0-9_-]{43}")


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def b64url_decode(value: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value) or len(value) > 8192:
        raise ValueError("malformed base64url")
    try:
        return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("malformed base64url") from None


def issuer_key_id(public_key: str) -> str:
    """The signature ``key_id`` a self-hosted issuer uses for this public key."""
    return "albert-self-hosted-" + hashlib.sha256(public_key.encode("ascii")).hexdigest()[:16]


def valid_issuer_key(value: str) -> bool:
    if not _ISSUER_KEY.fullmatch(value):
        return False
    try:
        return len(b64url_decode(value)) == 32
    except ValueError:
        return False


def private_host(hostname: str) -> bool:
    """Whether a host is only reachable on a private network."""
    host = hostname.rstrip(".").lower()
    try:
        return not ip_address(host).is_global
    except ValueError:
        pass
    return host == "localhost" or "." not in host or host.endswith(PRIVATE_SUFFIXES)


def self_hosted_url(value: object) -> str:
    """Validate an endpoint of a self-hosted issuer; raise ValueError if unsafe.

    HTTPS is accepted for any host and port. Plain HTTP only for a private host
    (see ``private_host``). Credentials in the URL, fragments and non-canonical
    spellings are refused, as for Cloud.
    """
    if not isinstance(value, str) or len(value) > 4096:
        raise ValueError("not a URL")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("not a URL") from None
    hostname = (parsed.hostname or "").rstrip(".").lower()
    if (
        parsed.scheme not in {"http", "https"}
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or (parsed.scheme == "http" and not private_host(hostname))
    ):
        raise ValueError("not an acceptable self-hosted URL")
    try:
        version = ip_address(hostname).version
    except ValueError:
        version = 4
    host = f"[{hostname}]" if version == 6 else hostname
    netloc = host if port is None else f"{host}:{port}"
    canonical = urlunsplit(
        (parsed.scheme, netloc, parsed.path.rstrip("/") or "/", parsed.query, "")
    )
    if canonical.rstrip("/") != value.rstrip("/"):
        raise ValueError("not a canonical URL")
    return value.rstrip("/")
