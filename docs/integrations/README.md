# Integration handbook

This handbook explains how to connect ordinary agent clients to Albert and how
to use memory safely in day-to-day work.

## Start here

1. Deploy Albert by following [Deployment](../DEPLOYMENT.md).
2. Choose an integration:
   - [Codex](codex.md)
   - [Claude Desktop and Claude Code MCP](claude-desktop.md)
   - [Claude Code automatic memory](claude-code.md)
   - [claude.ai connector: web, Desktop and mobile over OAuth](claude-ai-connector.md)
   - [Cursor](cursor.md)
   - [OpenClaw](openclaw.md)
   - [Native agent setup links on a self-hosted Albert](self-hosted-setup-links.md)
   - [Direct REST clients](rest-client.md)
3. Copy [the example agent instructions](AGENTS.example.md) into the agent's
   project instructions and tailor the scope names.
4. Adopt the [standard workflows](agent-workflows.md). For concurrent agents,
   also read [multi-agent handoffs](multi-agent-handoffs.md).
5. Keep [troubleshooting](troubleshooting.md) available to operators.

## Choosing an integration

OpenClaw users should start with its supported native adapter and
`albert-capture connect`. It provides lifecycle recall and capture plus
transactional ownership and rollback. MCP and REST are secondary custom-client
interfaces for OpenClaw and do not provide the same lifecycle behavior.

## Choosing MCP or REST for custom clients

| Use case | Interface |
|---|---|
| Interactive coding or assistant client | MCP |
| Application or service integration | REST |
| Bulk ingestion or custom orchestration | REST |
| Agent that already supports MCP tools | MCP |

Both interfaces reach the same FastAPI service and authorization rules. The MCP
server is a thin REST client and has no separate database.

## Organizations and workspaces

An organization is the hard tenant boundary. A workspace is an optional team,
client, or project partition inside that organization. Records whose
`workspace_id` is `null` are organization-wide and shared by every workspace.

- A workspace-scoped key is confined automatically. It reads its own workspace
  plus the shared organization-wide records, never another workspace, and its
  writes land in its workspace.
- To publish something every workspace should see, a workspace-scoped key
  needs `memory.write.organization` and sends `"scope": "organization"` (MCP:
  `shared=True`). The same capability is needed to change or delete a shared
  record.
- An organization-scoped key can select one workspace per request (that
  workspace plus the shared records) or omit it to cover every workspace.

Prefer workspace-scoped keys for ordinary agents and reserve
organization-wide identities for trusted administration and portability
operations. Keys for each agent can be issued from the console's Settings page.

## Important deployment boundary

Streamable HTTP requires an Albert API key in the caller's bearer header and
forwards that identity to REST. Give independently trusted agents separate keys
so capability checks, audit attribution, and revocation remain distinct.

The bearer scheme is appropriate for controlled self-hosting behind TLS. A
public human-facing service still needs OAuth/OIDC, rate limits, abuse controls,
and the additional protections listed in [Security](../SECURITY.md).
