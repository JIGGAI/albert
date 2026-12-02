from __future__ import annotations

import argparse
import json
import os
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from mcp.server import MCPServer
from starlette.responses import JSONResponse

from albert import __version__

mcp = MCPServer(
    "Albert",
    description="Independent hybrid memory service for AI agents",
    version=__version__,
)

_request_api_key: ContextVar[str | None] = ContextVar("albert_mcp_request_api_key", default=None)


def _oauth_issuer() -> str:
    """Public origin of the OAuth front (ALBERT_OAUTH_ISSUER); empty when the connector is off."""
    return os.environ.get("ALBERT_OAUTH_ISSUER", "").rstrip("/")


def _protected_resource_metadata() -> dict[str, Any]:
    issuer = _oauth_issuer()
    return {
        "resource": os.environ.get("ALBERT_PUBLIC_MCP_URL", f"{issuer}/mcp"),
        "authorization_servers": [issuer],
        "bearer_methods_supported": ["header"],
        "scopes_supported": ["memory"],
        "resource_name": "Albert memory",
    }


class ForwardBearerAuth:
    """Require an Albert bearer key and make it available to the REST adapter.

    With ALBERT_OAUTH_ISSUER set, an unauthenticated request gets the RFC 9728 pointer
    (``WWW-Authenticate: Bearer resource_metadata=...``) that lets claude.ai and
    Claude Code discover the OAuth front, and the resource metadata document itself is
    served here too, so a deployment without path routing still works.
    """

    def __init__(self, app):  # type: ignore[no-untyped-def]
        self.app = app

    async def __call__(self, scope, receive, send):  # type: ignore[no-untyped-def]
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        issuer = _oauth_issuer()
        path = scope.get("path", "")
        if issuer and scope.get("method") == "GET" and (
            path == "/.well-known/oauth-protected-resource"
            or path.startswith("/.well-known/oauth-protected-resource/")
        ):
            await JSONResponse(_protected_resource_metadata())(scope, receive, send)
            return
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        authorization = headers.get(b"authorization", b"").decode("latin-1")
        scheme, _, value = authorization.partition(" ")
        if scheme.casefold() != "bearer" or not value:
            challenge = "Bearer"
            if issuer:
                challenge = (
                    f'Bearer resource_metadata="{issuer}/.well-known/oauth-protected-resource"'
                )
            response = JSONResponse(
                {"detail": "Bearer API key required"},
                status_code=401,
                headers={"WWW-Authenticate": challenge},
            )
            await response(scope, receive, send)
            return
        token = _request_api_key.set(value)
        try:
            await self.app(scope, receive, send)
        finally:
            _request_api_key.reset(token)


def _credential_file_settings() -> tuple[str, str] | None:
    """URL and key from an Albert-owned credential file (ALBERT_MCP_CREDENTIAL_FILE).

    The Claude Code plugin points this at the lifecycle installer's file, so the
    bundled MCP server uses the same Brain and credential as the hooks without a
    key in any environment or settings file.
    """
    value = os.environ.get("ALBERT_MCP_CREDENTIAL_FILE", "")
    if not value:
        return None
    path = Path(value).expanduser()
    try:
        metadata = path.lstat()
        if path.is_symlink() or not path.is_file():
            return None
        if metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077:
            return None
        values = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(values, dict):
        return None
    url, key = values.get("ALBERT_API_URL"), values.get("ALBERT_CAPTURE_TOKEN")
    if not isinstance(url, str) or not isinstance(key, str) or not url or not key:
        return None
    return url.rstrip("/"), key


def _settings() -> tuple[str, str]:
    url = os.environ.get("ALBERT_API_URL", "http://127.0.0.1:8080").rstrip("/")
    key = _request_api_key.get() or os.environ.get("ALBERT_MCP_API_KEY", "")
    if not key and (from_file := _credential_file_settings()):
        url, key = from_file
    if not key:
        raise RuntimeError(
            "An HTTP Authorization bearer key or ALBERT_MCP_API_KEY for stdio is required"
        )
    return url, key


async def _request(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    base_url, api_key = _settings()
    async with httpx.AsyncClient(timeout=120) as client:
        response = await client.request(
            method,
            f"{base_url}{path}",
            headers={"Authorization": f"Bearer {api_key}", **(headers or {})},
            json=payload,
        )
    if response.status_code >= 400:
        raise RuntimeError(f"Albert API returned {response.status_code}: {response.text[:2000]}")
    return None if response.status_code == 204 else response.json()


def _shared(shared: bool) -> dict[str, str]:
    return {"scope": "organization"} if shared else {}


@mcp.tool()
async def memory_profile_read(budget: int = 100) -> dict[str, Any]:
    """Read the caller's current evidence-backed standing profile.

    The bounded result reports total and truncated, and every assertion carries
    canonical memory citations, temporal validity, trust, and sensitivity.
    """
    return await _request("GET", f"/v1/profile?budget={budget}")


@mcp.tool()
async def memory_profile_rebuild() -> dict[str, Any]:
    """Deterministically rebuild the caller's profile from canonical memories."""
    return await _request("POST", "/v1/profile/rebuild")


@mcp.tool()
async def memory_profile_status() -> dict[str, Any]:
    """Report whether and when the caller's standing profile was materialized."""
    return await _request("GET", "/v1/profile/status")


@mcp.tool()
async def memory_remember(
    content: str,
    subject: str = "",
    memory_type: str = "fact",
    project_ref: str | None = None,
    task_ref: str | None = None,
    sensitivity: str = "internal",
    shared: bool = False,
) -> dict[str, Any]:
    """Store an explicit durable memory and queue semantic/graph enrichment.

    memory_type labels what the statement is: fact, decision, lesson, procedure,
    warning, project_state, or a standing fact about the user, an agent or the
    organization: identity (who they are, role, team, what they own),
    preference (how they like things done), goal (an outcome they are working
    toward) or constraint (a standing rule or limit they operate under). The
    last four build the principal's standing profile, so use them for anything
    a future session should know about the person before work starts.

    shared=True stores it organization-wide, for every workspace to read; a
    workspace-scoped key needs the memory.write.organization capability.
    """
    return await _request(
        "POST",
        "/v1/memories",
        {
            "content": content,
            "subject": subject,
            "memory_type": memory_type,
            "project_ref": project_ref,
            "task_ref": task_ref,
            "sensitivity": sensitivity,
            **_shared(shared),
        },
    )


@mcp.tool()
async def memory_ingest(
    content: str,
    source_type: str = "agent",
    source_uri: str = "",
    project_ref: str | None = None,
    task_ref: str | None = None,
    sensitivity: str = "internal",
    wait_seconds: float = 0,
    shared: bool = False,
) -> dict[str, Any]:
    """Ingest a canonical episode for asynchronous classification and indexing.

    The result's `indexing.state` says whether it is searchable yet. Pass
    wait_seconds (up to the server's limit, 30 by default) to return only once
    it is searchable or has failed, so a search straight afterwards finds it.
    shared=True stores it organization-wide, as for memory_remember.
    """
    return await _request(
        "POST",
        "/v1/episodes",
        {
            "content": content,
            "source_type": source_type,
            "source_uri": source_uri,
            "project_ref": project_ref,
            "task_ref": task_ref,
            "sensitivity": sensitivity,
            **_shared(shared),
        },
        headers={"Prefer": f"wait={wait_seconds:g}"} if wait_seconds > 0 else None,
    )


@mcp.tool()
async def memory_get(memory_id: str) -> dict[str, Any]:
    """Read one authorized memory by UUID."""
    return await _request("GET", f"/v1/memories/{memory_id}")


@mcp.tool()
async def memory_update(
    memory_id: str,
    subject: str | None = None,
    content: str | None = None,
    memory_type: str | None = None,
    sensitivity: str | None = None,
    confidence: float | None = None,
) -> dict[str, Any]:
    """Update an authorized durable memory and re-enrich changed content."""
    payload = {
        key: value
        for key, value in {
            "subject": subject,
            "content": content,
            "memory_type": memory_type,
            "sensitivity": sensitivity,
            "confidence": confidence,
        }.items()
        if value is not None
    }
    return await _request("PATCH", f"/v1/memories/{memory_id}", payload)


@mcp.tool()
async def memory_get_episode(episode_id: str, wait_seconds: float = 0) -> dict[str, Any]:
    """Read one authorized canonical episode by UUID, with its indexing status.

    Pass wait_seconds to return only once it is searchable or has failed.
    """
    return await _request(
        "GET",
        f"/v1/episodes/{episode_id}",
        headers={"Prefer": f"wait={wait_seconds:g}"} if wait_seconds > 0 else None,
    )


@mcp.tool()
async def memory_search(
    query: str,
    limit: int = 10,
    project_ref: str | None = None,
    task_ref: str | None = None,
    include_graph: bool = True,
) -> dict[str, Any]:
    """Hybrid lexical, vector, and temporal-graph memory retrieval."""
    return await _request(
        "POST",
        "/v1/search",
        {
            "query": query,
            "limit": limit,
            "project_ref": project_ref,
            "task_ref": task_ref,
            "include_graph": include_graph,
        },
    )


@mcp.tool()
async def memory_assemble_context(
    query: str,
    limit: int = 10,
    max_characters: int = 12000,
    project_ref: str | None = None,
    task_ref: str | None = None,
) -> dict[str, Any]:
    """Build a bounded, cited context block using Albert's hybrid retrieval."""
    return await _request(
        "POST",
        "/v1/context/assemble",
        {
            "query": query,
            "limit": limit,
            "max_characters": max_characters,
            "project_ref": project_ref,
            "task_ref": task_ref,
        },
    )


@mcp.tool()
async def memory_forget(memory_id: str) -> dict[str, bool]:
    """Delete an authorized memory and invalidate its derived relationships."""
    await _request("DELETE", f"/v1/memories/{memory_id}")
    return {"deleted": True}


@mcp.tool()
async def memory_forget_episode(episode_id: str) -> dict[str, bool]:
    """Delete a canonical episode together with every memory and edge derived from it."""
    await _request("DELETE", f"/v1/episodes/{episode_id}")
    return {"deleted": True}


@mcp.tool()
async def memory_query_graph(query: str, limit: int = 50) -> list[dict[str, Any]]:
    """Search temporally valid entity relationships."""
    return await _request("POST", "/v1/graph/query", {"query": query, "limit": limit})


@mcp.tool()
async def memory_get_subgraph(
    entity_id: str, hops: int = 2, limit: int = 50
) -> list[dict[str, Any]]:
    """Traverse the authorized temporal subgraph around an entity."""
    return await _request(
        "GET", f"/v1/graph/entities/{entity_id}/subgraph?hops={hops}&limit={limit}"
    )


@mcp.tool()
async def memory_add_relationship(
    source_name: str,
    relation_type: str,
    target_name: str,
    source_type: str = "concept",
    target_type: str = "concept",
    sensitivity: str = "internal",
    source_memory_id: str | None = None,
    shared: bool = False,
) -> dict[str, Any]:
    """Create an explicit typed relationship in the authorized memory graph.

    shared=True makes it organization-wide, as for memory_remember.
    """
    return await _request(
        "POST",
        "/v1/relationships",
        {
            "source": {"name": source_name, "entity_type": source_type},
            "relation_type": relation_type,
            "target": {"name": target_name, "entity_type": target_type},
            "sensitivity": sensitivity,
            "source_memory_id": source_memory_id,
            **_shared(shared),
        },
    )


@mcp.tool()
async def working_memory_start(
    task_id: str,
    description: str,
    resource_type: str | None = None,
    resource_ref: str | None = None,
    expires_in_seconds: int = 7200,
    acquire_lock: bool = False,
) -> dict[str, Any]:
    """Start mutable task coordination state."""
    return await _request(
        "POST",
        "/v1/working-memory",
        {
            "task_id": task_id,
            "description": description,
            "resource_type": resource_type,
            "resource_ref": resource_ref,
            "expires_in_seconds": expires_in_seconds,
            "acquire_lock": acquire_lock,
        },
    )


@mcp.tool()
async def memory_export(workspace_id: str | None = None) -> dict[str, Any]:
    """Export authorized durable memories and explicit graph relationships."""
    suffix = f"?workspace_id={workspace_id}" if workspace_id else ""
    return await _request("GET", f"/v1/export{suffix}")


@mcp.tool()
async def memory_import(bundle: dict[str, Any], workspace_id: str | None = None) -> dict[str, Any]:
    """Import an Albert export bundle, optionally flattening it into one workspace."""
    return await _request("POST", "/v1/import", {"bundle": bundle, "workspace_id": workspace_id})


@mcp.tool()
async def working_memory_update(
    working_id: str, progress: dict[str, Any], expires_in_seconds: int | None = None
) -> dict[str, Any]:
    """Update task progress and optionally extend its expiration."""
    return await _request(
        "PATCH",
        f"/v1/working-memory/{working_id}",
        {"progress": progress, "expires_in_seconds": expires_in_seconds},
    )


@mcp.tool()
async def working_memory_get(working_id: str) -> dict[str, Any]:
    """Read current task coordination state by UUID."""
    return await _request("GET", f"/v1/working-memory/{working_id}")


@mcp.tool()
async def working_memory_complete(
    working_id: str,
    consolidation_notes: str = "",
    record: bool = True,
    record_sensitivity: str = "internal",
    project_ref: str | None = None,
) -> dict[str, Any]:
    """Complete task coordination state and release associated locks.

    Also writes a task-record episode (source_type "task-record", source_uri
    "working-memory://<task_id>") from the task and its consolidation notes,
    so the task is searchable afterwards. Pass record=False to skip it.
    """
    return await _request(
        "POST",
        f"/v1/working-memory/{working_id}/complete",
        {
            "consolidation_notes": consolidation_notes,
            "record": record,
            "record_sensitivity": record_sensitivity,
            "project_ref": project_ref,
        },
    )


@mcp.tool()
async def working_memory_fail(
    working_id: str,
    consolidation_notes: str = "",
    record: bool = True,
    record_sensitivity: str = "internal",
    project_ref: str | None = None,
) -> dict[str, Any]:
    """Mark task coordination state failed and release associated locks.

    A failed task leaves a task-record episode too (status "failed"), unless
    record=False.
    """
    return await _request(
        "POST",
        f"/v1/working-memory/{working_id}/fail",
        {
            "consolidation_notes": consolidation_notes,
            "record": record,
            "record_sensitivity": record_sensitivity,
            "project_ref": project_ref,
        },
    )


@mcp.tool()
async def memory_lock_acquire(
    resource_type: str,
    resource_ref: str,
    working_memory_id: str | None = None,
    ttl_seconds: int = 900,
) -> dict[str, Any]:
    """Acquire a fenced, expiring exclusive resource lease."""
    return await _request(
        "POST",
        "/v1/locks/acquire",
        {
            "resource_type": resource_type,
            "resource_ref": resource_ref,
            "working_memory_id": working_memory_id,
            "ttl_seconds": ttl_seconds,
        },
    )


@mcp.tool()
async def memory_lock_renew(
    lock_id: str, token: str, fence: int, ttl_seconds: int = 900
) -> dict[str, Any]:
    """Renew a resource lease if its secret token and fencing value are current."""
    return await _request(
        "POST",
        f"/v1/locks/{lock_id}/renew",
        {"token": token, "fence": fence, "ttl_seconds": ttl_seconds},
    )


@mcp.tool()
async def memory_lock_release(lock_id: str, token: str, fence: int) -> dict[str, bool]:
    """Release a resource lease."""
    await _request("POST", f"/v1/locks/{lock_id}/release", {"token": token, "fence": fence})
    return {"released": True}


def run() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", choices=("stdio", "sse", "streamable-http"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8081)
    args = parser.parse_args()
    if args.transport == "stdio":
        mcp.run("stdio")
    else:
        if args.transport == "sse":
            app = mcp.sse_app(host=args.host)
        else:
            app = mcp.streamable_http_app(host=args.host)
        uvicorn.run(ForwardBearerAuth(app), host=args.host, port=args.port)


if __name__ == "__main__":
    run()
