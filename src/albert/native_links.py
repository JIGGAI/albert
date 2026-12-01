"""Native-adapter setup links issued by a self-hosted Albert (adapter manifest v2).

The same ``albert-*-lifecycle connect`` command that connects an agent to Albert
Cloud connects it here. A native setup link is a connection link with an agent
family recorded on it. The setup URL carries this server's Ed25519 public key
(``?issuer_key=``), and the client accepts only a manifest signed by that key and
declaring ``identity.issuer = "albert-self-hosted"``.
See ``albert.adapter_contract`` for the trust model.

Routes (all under /onboard, unauthenticated; the token is the secret):

* ``GET  /onboard/{token}/manifest/v2``: the signed manifest. Reading it does not
  consume the link.
* ``POST /onboard/{token}/redeem/v2``: identity-bound, single-use redemption.
  Mints one principal and one key per redemption (so each computer is revoked
  on its own) and returns a signed compensation receipt.
* ``POST /onboard/compensate``: revokes exactly the credential a receipt names,
  for an install that failed after redemption. Valid for ten minutes.

The signing key is derived from ``ALBERT_API_KEY_PEPPER``, so every Albert
process of one deployment signs with the same key and no new secret is stored.
Rotating the pepper rotates the key (and, as before, invalidates every API key
and open link). Native links are refused while the development pepper is in use.
"""

from __future__ import annotations

import hashlib
import hmac
import importlib.metadata
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from albert.adapter_contract import (
    COMPENSATION_TTL_SECONDS,
    CONNECT_COMMANDS,
    CONTRACT_VERSION,
    CREDENTIAL_NOTICE,
    DOCTOR_COMMANDS,
    ISSUER_KEY_PARAMETER,
    MANIFEST_SCHEMA,
    MANIFEST_TTL_LIMIT_SECONDS,
    SELF_HOSTED_ISSUER,
    b64url_decode,
    b64url_encode,
    canonical_json,
    issuer_key_id,
    self_hosted_url,
)
from albert.config import get_settings
from albert.db import get_session
from albert.host_targets import HostTargetError, load_host_target
from albert.models import APIKey, ConnectionLink
from albert.security import AuthContext, _as_utc
from albert.services import audit

router = APIRouter(prefix="/onboard", tags=["onboarding"])

LINK_TTL_MAX_SECONDS = MANIFEST_TTL_LIMIT_SECONDS
_DEVELOPMENT_PEPPER = "development-only-change-me"
_RECEIPT_TYPE = "agent-install-compensation"
_NO_STORE = {"Cache-Control": "no-store"}


def _signing_key() -> Ed25519PrivateKey:
    pepper = get_settings().api_key_pepper.get_secret_value()
    if pepper == _DEVELOPMENT_PEPPER:
        raise HTTPException(
            status_code=503,
            detail="Set ALBERT_API_KEY_PEPPER before issuing native agent setup links",
        )
    seed = hmac.new(pepper.encode(), b"albert:adapter-manifest-signing:v1", hashlib.sha256)
    return Ed25519PrivateKey.from_private_bytes(seed.digest())


def issuer_key() -> str:
    """This deployment's manifest public key, base64url (43 characters)."""
    public = _signing_key().public_key()
    return b64url_encode(
        public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    )


def package_version() -> str:
    """The albert-memory version clients must run; the server is that package."""
    try:
        return importlib.metadata.version("albert-memory")
    except importlib.metadata.PackageNotFoundError:
        raise HTTPException(
            status_code=503, detail="Albert's package version is unavailable"
        ) from None


def _base_url() -> str:
    try:
        return self_hosted_url(get_settings().public_base_url)
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail=(
                "ALBERT_PUBLIC_BASE_URL must be an HTTPS URL, or plain HTTP on a private "
                "address (for example a Tailscale name or 100.x address), that agents reach"
            ),
        ) from None


def assert_ready() -> None:
    """Fail closed before issuing a link the connect command could not redeem."""
    _signing_key()
    _base_url()
    package_version()


def setup_details(family: str, url: str) -> dict[str, Any]:
    """The setup URL and version-matched instructions shown once to the operator."""
    version = package_version()
    return {
        "url": f"{url}?{ISSUER_KEY_PARAMETER}={issuer_key()}",
        "package_version": version,
        "install_command": f'pipx install --force "albert-memory=={version}"',
        "connect_command": CONNECT_COMMANDS[family],
        "doctor_command": DOCTOR_COMMANDS[family],
    }


def _timestamp(value: datetime) -> str:
    return _as_utc(value).astimezone(UTC).isoformat().replace("+00:00", "Z")


def _signed(payload: dict[str, Any]) -> dict[str, Any]:
    key = _signing_key()
    return {
        **payload,
        "signature": {
            "algorithm": "Ed25519",
            "key_id": issuer_key_id(issuer_key()),
            "value": b64url_encode(key.sign(canonical_json(payload).encode("utf-8"))),
        },
    }


def _signed_token(payload: dict[str, Any]) -> str:
    encoded = b64url_encode(canonical_json(payload).encode("utf-8"))
    return f"{encoded}.{b64url_encode(_signing_key().sign(encoded.encode('ascii')))}"


def _verified_token(value: str) -> dict[str, Any]:
    parts = value.split(".")
    if len(parts) != 2 or len(value) > 8192:
        raise HTTPException(status_code=400, detail="Compensation receipt is malformed")
    encoded, signature = parts
    try:
        _signing_key().public_key().verify(b64url_decode(signature), encoded.encode("ascii"))
        payload = json.loads(b64url_decode(encoded).decode("utf-8"))
    except (ValueError, InvalidSignature, UnicodeError):
        raise HTTPException(status_code=400, detail="Compensation receipt is invalid") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Compensation receipt is invalid")
    return payload


def _check_issuer(value: str) -> None:
    if not hmac.compare_digest(value, issuer_key()):
        # A link from another deployment, or from before a pepper rotation.
        raise HTTPException(status_code=409, detail="This setup link was issued by another key")


def _manifest(link: ConnectionLink, token: str) -> dict[str, Any]:
    family = link.adapter_family or ""
    try:
        reload_command = list(load_host_target(family).install["reload"])
    except (HostTargetError, KeyError, TypeError):
        raise HTTPException(status_code=503, detail="Agent family is unsupported") from None
    rest = _base_url()
    issued = _as_utc(link.created_at)
    expires = _as_utc(link.expires_at)
    if expires - issued > timedelta(seconds=MANIFEST_TTL_LIMIT_SECONDS):
        raise HTTPException(status_code=409, detail="This setup link lives too long")
    request_id = str(link.id)
    query = f"{ISSUER_KEY_PARAMETER}={issuer_key()}"
    return _signed(
        {
            "adapter": {
                "family": family,
                "package": "albert-memory",
                "package_version": package_version(),
            },
            "capabilities": sorted(set(link.capabilities or [])),
            "compensation": {
                "credential_specific": True,
                "method": "POST",
                "receipt_ttl_seconds": COMPENSATION_TTL_SECONDS,
                "url": f"{rest}/onboard/compensate",
            },
            "connection": {"authorization": "Bearer", "rest_url": rest},
            "expires_at": _timestamp(expires),
            "identity": {
                "brain_id": str(link.organization_id),
                "issuer": SELF_HOSTED_ISSUER,
                "request_id": request_id,
                "workspace_id": str(link.workspace_id),
            },
            "issued_at": _timestamp(issued),
            "manifest_id": request_id,
            "manifest_version": CONTRACT_VERSION,
            "redemption": {
                "identity_bound": True,
                "method": "POST",
                "single_use": True,
                "url": f"{rest}/onboard/{token}/redeem/v2?{query}",
            },
            "reload": {"command": reload_command},
            "revocation": {
                "credential_id_issued_on_redemption": True,
                "independent_agent": True,
                "scope": "single-credential",
            },
            "rollback": {
                "compensate_before_commit": True,
                "ownership_marker": "albert-memory",
                "restore_previous_state": True,
            },
            "schema": MANIFEST_SCHEMA,
            "verification": {
                "capture_recall_smoke": True,
                "health": "/v1/health/ready",
                "runtime_inspection": True,
            },
        }
    )


@router.get("/{token}/manifest/v2")
def manifest_v2(
    token: str,
    issuer: str = Query(alias=ISSUER_KEY_PARAMETER),
    session: Session = Depends(get_session),
) -> JSONResponse:
    from albert.credentials import _open_link

    _check_issuer(issuer)
    link = _open_link(session, token, native=True)
    return JSONResponse(_manifest(link, token), headers=_NO_STORE)


class RedeemV2(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_name: str = Field(min_length=1, max_length=200)
    brain_id: str
    capabilities: list[str] = Field(min_length=1, max_length=32)
    manifest_id: str
    manifest_version: str
    request_id: str
    workspace_id: str


@router.post("/{token}/redeem/v2", status_code=201)
def redeem_v2(
    token: str,
    payload: RedeemV2,
    issuer: str = Query(alias=ISSUER_KEY_PARAMETER),
    session: Session = Depends(get_session),
) -> JSONResponse:
    from albert.credentials import _open_link, redeem_link

    _check_issuer(issuer)
    link = _open_link(session, token, native=True)
    if payload.manifest_version.split(".")[0] != "2":
        raise HTTPException(status_code=400, detail="Unsupported adapter manifest major version")
    request_id = str(link.id)
    if (
        payload.manifest_id != request_id
        or payload.request_id != request_id
        or payload.brain_id != str(link.organization_id)
        or payload.workspace_id != str(link.workspace_id)
    ):
        raise HTTPException(status_code=409, detail="Adapter redemption identity does not match")
    if payload.capabilities != sorted(set(payload.capabilities)):
        raise HTTPException(status_code=400, detail="Adapter redemption capabilities are malformed")
    if not set(payload.capabilities) <= set(link.capabilities or []):
        raise HTTPException(
            status_code=403, detail="Adapter redemption widens the requested capabilities"
        )
    agent_name = payload.agent_name.strip()
    if not agent_name:
        raise HTTPException(status_code=400, detail="Adapter agent name is invalid")
    # Name the credential after the link, so the operator sees which computer it is.
    key, raw, link = redeem_link(
        session,
        token,
        agent_name=f"{agent_name} ({link.name})"[:200],
        capabilities=payload.capabilities,
        native=True,
    )
    expires = datetime.now(UTC) + timedelta(seconds=COMPENSATION_TTL_SECONDS)
    receipt = _signed_token(
        {
            "brainId": str(link.organization_id),
            "connectionId": str(key.principal_id),
            "credentialId": str(key.id),
            "expiresAt": _timestamp(expires),
            "requestId": request_id,
            "type": _RECEIPT_TYPE,
        }
    )
    body = {
        "capabilities": payload.capabilities,
        "compensation": {"expires_at": _timestamp(expires), "receipt": receipt},
        "credential": raw,
        "credential_notice": CREDENTIAL_NOTICE,
        "identity": {
            "brain_id": str(link.organization_id),
            "connection_id": str(key.principal_id),
            "credential_id": str(key.id),
            "request_id": request_id,
            "workspace_id": str(link.workspace_id),
        },
        "manifest_version": CONTRACT_VERSION,
        "rest_url": _base_url(),
    }
    return JSONResponse(body, status_code=201, headers=_NO_STORE)


class Compensate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    receipt: str = Field(min_length=1, max_length=8192)


@router.post("/compensate")
def compensate(payload: Compensate, session: Session = Depends(get_session)) -> JSONResponse:
    receipt = _verified_token(payload.receipt)
    try:
        expires = datetime.fromisoformat(str(receipt.get("expiresAt")).replace("Z", "+00:00"))
        credential_id = UUID(str(receipt.get("credentialId")))
        connection_id = UUID(str(receipt.get("connectionId")))
        request_id = UUID(str(receipt.get("requestId")))
        organization_id = UUID(str(receipt.get("brainId")))
    except ValueError:
        raise HTTPException(status_code=400, detail="Compensation receipt is invalid") from None
    if receipt.get("type") != _RECEIPT_TYPE or expires <= datetime.now(UTC):
        raise HTTPException(status_code=410, detail="Compensation receipt is expired")
    key = session.get(APIKey, credential_id)
    link = session.get(ConnectionLink, request_id)
    if (
        key is None
        or link is None
        or link.api_key_id != key.id
        or key.principal_id != connection_id
        or link.organization_id != organization_id
        or key.principal.organization_id != organization_id
    ):
        raise HTTPException(status_code=410, detail="Compensation receipt does not match")
    if key.active:
        key.active = False
        # The agent revokes its own fresh credential; the actor is that principal.
        audit(
            session,
            AuthContext(
                principal_id=key.principal_id,
                organization_id=organization_id,
                workspace_id=key.principal.workspace_id,
                capabilities=frozenset(key.capabilities or []),
            ),
            "connection_link.compensate",
            resource_type="api_key",
            resource_id=str(key.id),
            detail={"connection_link_id": str(link.id)},
        )
        session.commit()
    body = {"connection_id": str(connection_id), "credential_id": str(key.id), "revoked": True}
    return JSONResponse(body, headers=_NO_STORE)
