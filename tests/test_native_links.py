"""Native-adapter setup links on a self-hosted Albert, end to end.

The real connect client (``redeem_setup_link``) talks to the real server routes
through a TestClient, so the issuer and the client are proven against each other
rather than against hand-written fixtures.
"""

from __future__ import annotations

import importlib.metadata
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from albert.adapter_contract import ISSUER_KEY_PARAMETER, SELF_HOSTED_ISSUER
from albert.api import app
from albert.capture_installer import (
    InstallError,
    _verify_manifest,
    redeem_setup_link,
)
from albert.config import get_settings
from albert.db import SessionLocal
from albert.models import APIKey, AuditEvent, ConnectionLink

from .conftest import create_principal_key

VERSION = importlib.metadata.version("albert-memory")
BASE = "http://testserver"


@pytest.fixture(autouse=True)
def private_base_url(monkeypatch):  # type: ignore[no-untyped-def]
    # TestClient's host is a single-label name: a private-network address.
    monkeypatch.setattr(get_settings(), "public_base_url", BASE)


@pytest.fixture()
def tenant(identity):  # type: ignore[no-untyped-def]
    writer_key, organization, workspace = identity
    manager = create_principal_key(organization, None, "Console", ["console.read", "keys.manage"])
    with TestClient(app) as client:
        client.headers["Authorization"] = f"Bearer {manager}"
        yield client, writer_key, organization, workspace


def _native_link(client: TestClient, workspace_id: object, **extra) -> dict:
    body = {
        "name": "arthur laptop",
        "capabilities": ["capture.write", "memory.read"],
        "expires_in_seconds": 900,
        "workspace_id": str(workspace_id),
        "adapter_family": "codex",
        **extra,
    }
    response = client.post("/v1/settings/connection-links", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _connect(url: str, *, install=None, pending_path=None) -> list[tuple]:  # type: ignore[no-untyped-def]
    installed: list[tuple] = []
    with TestClient(app) as http:
        redeem_setup_link(
            link_url=url,
            family="codex",
            agent_name="Codex",
            install=install or (lambda *args: installed.append(args)),
            package_version=VERSION,
            http=http,
            pending_path=pending_path,
        )
    return installed


def _search(credential: str, **extra) -> int:
    with TestClient(app) as client:
        return client.post(
            "/v1/search",
            json={"query": "probe", **extra},
            headers={"Authorization": f"Bearer {credential}"},
        ).status_code


def test_two_computers_connect_with_the_standard_flow_and_revoke_independently(tenant):
    client, writer_key, _organization, workspace = tenant
    first = _native_link(client, workspace.id)
    second = _native_link(client, workspace.id, name="arthur desktop")

    assert first["kind"] == "native" and first["adapter_family"] == "codex"
    assert first["package_version"] == VERSION
    assert first["connect_command"] == "albert-codex-lifecycle connect"
    assert first["install_command"] == f'pipx install --force "albert-memory=={VERSION}"'
    assert set(parse_qs(urlsplit(first["url"]).query)) == {ISSUER_KEY_PARAMETER}

    [(rest_a, credential_a, workspace_a, metadata_a)] = _connect(first["url"])
    [(rest_b, credential_b, _, metadata_b)] = _connect(second["url"])

    assert rest_a == rest_b == BASE
    assert workspace_a == str(workspace.id)
    assert credential_a != credential_b
    assert metadata_a["issuer"] == SELF_HOSTED_ISSUER
    assert metadata_a["credential_id"] != metadata_b["credential_id"]
    assert metadata_a["connection_id"] != metadata_b["connection_id"]

    # Both see the shared workspace's memories.
    with TestClient(app) as writer:
        stored = writer.post(
            "/v1/memories",
            json={"content": "Arthur prefers tabs"},
            headers={"Authorization": f"Bearer {writer_key}"},
        )
        assert stored.status_code == 201, stored.text
    assert _search(credential_a) == 200 and _search(credential_b) == 200

    # Revoking one computer leaves the other connected.
    revoked = client.delete(f"/v1/settings/api-keys/{metadata_a['credential_id']}")
    assert revoked.status_code == 204
    assert _search(credential_a) == 401
    assert _search(credential_b) == 200

    listing = client.get("/v1/settings/credentials").json()
    names = {key["name"] for key in listing["api_keys"]}
    assert {"Codex (arthur laptop)", "Codex (arthur desktop)"} <= names


def test_other_workspaces_are_refused(tenant):
    client, _writer, _organization, workspace = tenant
    other = client.post("/v1/settings/workspaces", json={"name": "Elsewhere"})
    assert other.status_code == 201, other.text
    [(_, credential, _, _)] = _connect(_native_link(client, workspace.id)["url"])

    assert _search(credential, workspace_id=other.json()["id"]) == 403


def test_reused_expired_and_revoked_links_fail_safely(tenant):
    client, _writer, _organization, workspace = tenant
    used = _native_link(client, workspace.id)
    _connect(used["url"])
    with pytest.raises(InstallError, match=r"rejected \(410\)"):
        _connect(used["url"])

    expired = _native_link(client, workspace.id)
    with SessionLocal() as session:
        link = session.get(ConnectionLink, UUID(expired["id"]))
        link.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()
    with pytest.raises(InstallError, match=r"rejected \(410\)"):
        _connect(expired["url"])

    revoked = _native_link(client, workspace.id)
    assert client.delete(f"/v1/settings/connection-links/{revoked['id']}").status_code == 204
    with pytest.raises(InstallError, match=r"rejected \(410\)"):
        _connect(revoked["url"])


def test_tampered_manifests_and_foreign_issuer_keys_are_refused(tenant):
    client, _writer, _organization, workspace = tenant
    created = _native_link(client, workspace.id)
    split = urlsplit(created["url"])
    with TestClient(app) as http:
        manifest = http.get(f"{split.path}/manifest/v2?{split.query}").json()

    widened = {**manifest, "capabilities": ["capture.write", "memory.read", "memory.write"]}
    with pytest.raises(InstallError, match="signature is invalid"):
        _verify_manifest(widened, link_url=created["url"], family="codex", package_version=VERSION)
    with pytest.raises(InstallError, match="provenance"):
        _verify_manifest(manifest, link_url=created["url"], family="codex", package_version="0.0.1")
    with pytest.raises(InstallError, match="provenance"):
        _verify_manifest(
            manifest, link_url=created["url"], family="openclaw", package_version=VERSION
        )
    # The same manifest under a link naming another key is not trusted.
    foreign = created["url"].replace(split.query, f"{ISSUER_KEY_PARAMETER}={'A' * 42}E")
    with pytest.raises(InstallError, match="not signed by a trusted key"):
        _verify_manifest(manifest, link_url=foreign, family="codex", package_version=VERSION)
    # And the server refuses to serve or redeem it for a foreign key.
    with pytest.raises(InstallError, match=r"rejected \(409\)"):
        _connect(foreign)
    # A self-hosted manifest is never accepted as Cloud's (no issuer key in the link).
    cloud_style = f"https://brain.example.com{split.path}?adapter_context=x"
    with pytest.raises(InstallError):
        _verify_manifest(manifest, link_url=cloud_style, family="codex", package_version=VERSION)
    # Nothing was redeemed by any of this.
    assert _connect(created["url"])


def test_link_types_are_redeemed_only_by_their_own_routes(tenant):
    client, _writer, _organization, workspace = tenant
    native = _native_link(client, workspace.id)
    path = urlsplit(native["url"]).path
    assert client.get(f"{path}/manifest").status_code == 409
    assert client.post(f"{path}/redeem", json={"agent_name": "x"}).status_code == 409

    plain = client.post(
        "/v1/settings/connection-links",
        json={"name": "Albert Cloud", "capabilities": ["console.read"]},
    ).json()
    assert plain["kind"] == "connection" and "connect_command" not in plain
    plain_path = urlsplit(plain["url"]).path
    query = urlsplit(native["url"]).query
    assert client.get(f"{plain_path}/manifest/v2?{query}").status_code == 409
    # The plain link still works for its v1 consumers.
    assert client.get(f"{plain_path}/manifest").json()["version"] == "1"


def test_failed_install_revokes_exactly_the_new_credential(tenant):
    client, _writer, _organization, workspace = tenant
    created = _native_link(client, workspace.id)
    seen: list[str] = []

    def failing_install(_rest, credential, _workspace, _metadata):  # type: ignore[no-untyped-def]
        seen.append(credential)
        raise InstallError("smoke test failed")

    with pytest.raises(InstallError, match="smoke test failed"):
        _connect(created["url"], install=failing_install)

    assert _search(seen[0]) == 401
    with SessionLocal() as session:
        link = session.get(ConnectionLink, UUID(created["id"]))
        key = session.get(APIKey, link.api_key_id)
        assert key.active is False
        events = [
            event.event_type
            for event in session.query(AuditEvent).filter(AuditEvent.resource_id == str(key.id))
        ]
    assert "connection_link.compensate" in events
    # The link stays used: a retry needs a fresh link, not a second credential.
    with pytest.raises(InstallError, match=r"rejected \(410\)"):
        _connect(created["url"])


def test_an_interrupted_connect_is_compensated_by_the_next_run(tenant, tmp_path):
    client, _writer, _organization, workspace = tenant
    pending = tmp_path / ".albert-connect-pending.json"
    orphaned: list[str] = []

    def killed(_rest, credential, _workspace, _metadata):  # type: ignore[no-untyped-def]
        orphaned.append(credential)
        raise KeyboardInterrupt  # not handled like a failure: nothing is compensated

    with pytest.raises(KeyboardInterrupt):
        _connect(_native_link(client, workspace.id)["url"], install=killed, pending_path=pending)
    assert pending.exists() and pending.stat().st_mode & 0o777 == 0o600
    assert orphaned[0] not in pending.read_text()
    assert _search(orphaned[0]) == 200

    [(_, credential, _, _)] = _connect(
        _native_link(client, workspace.id)["url"], pending_path=pending
    )

    assert _search(orphaned[0]) == 401
    assert _search(credential) == 200
    assert not pending.exists()


def test_native_links_fail_closed_before_issuing(tenant, monkeypatch):
    client, _writer, _organization, workspace = tenant
    body = {
        "name": "x",
        "capabilities": ["capture.write"],
        "adapter_family": "codex",
        "expires_in_seconds": 900,
    }
    assert client.post("/v1/settings/connection-links", json=body).status_code == 422
    too_long = {**body, "workspace_id": str(workspace.id), "expires_in_seconds": 7200}
    assert client.post("/v1/settings/connection-links", json=too_long).status_code == 422

    scoped = {**body, "workspace_id": str(workspace.id)}
    monkeypatch.setattr(get_settings(), "public_base_url", "http://brain.example.com")
    response = client.post("/v1/settings/connection-links", json=scoped)
    assert response.status_code == 422 and "PUBLIC_BASE_URL" in response.text

    monkeypatch.setattr(get_settings(), "public_base_url", BASE)
    # Pretend the running pepper is the development default (changing the real
    # pepper would also invalidate the console key making the request).
    monkeypatch.setattr(
        "albert.native_links._DEVELOPMENT_PEPPER",
        get_settings().api_key_pepper.get_secret_value(),
    )
    response = client.post("/v1/settings/connection-links", json=scoped)
    assert response.status_code == 503 and "PEPPER" in response.text


@pytest.mark.parametrize(
    "url",
    [
        "http://100.103.210.102:8081",
        "http://arthur:8081",
        "http://arthur.tail1234.ts.net:8081",
        "http://192.168.1.20:8081/albert",
        "http://localhost:8081",
        "https://brain.example.com",
        "https://arthur.tail1234.ts.net:8443",
    ],
)
def test_self_hosted_endpoints_accept_https_and_private_http(url):
    from albert.adapter_contract import self_hosted_url

    assert self_hosted_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        "http://brain.example.com",
        "http://8.8.8.8:8081",
        "http://user:secret@arthur:8081",
        "https://brain.example.com/#fragment",
        "https://BRAIN.example.com",
        "ftp://arthur",
    ],
)
def test_self_hosted_endpoints_refuse_public_http_and_unsafe_urls(url):
    from albert.adapter_contract import self_hosted_url

    with pytest.raises(ValueError):
        self_hosted_url(url)
