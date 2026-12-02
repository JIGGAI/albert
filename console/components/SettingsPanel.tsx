"use client";

import { useCallback, useEffect, useState } from "react";
import {
  createApiKey,
  createConnectionLink,
  getCredentials,
  listSettingsWorkspaces,
  revokeApiKey,
  revokeConnectionLink,
} from "@/lib/api";
import type { Credentials, NativeLinkCreated, ScopeFields, SettingsWorkspaces } from "@/lib/types";

const CAPABILITY_HELP: Record<string, string> = {
  "console.read": "Read-only console view. All Albert Cloud needs.",
  "memory.read": "Search and read memories",
  "memory.write": "Store memories",
  "memory.write.organization":
    "Also write and change the organization-wide memories every workspace shares",
  "memory.delete": "Delete memories",
  "memory.export": "Export everything in scope",
  "memory.import": "Import a bundle",
  "memory.confidential": "Also see confidential memories",
  "memory.restricted": "Also see restricted memories",
  "graph.query": "Query the knowledge graph",
  "graph.write": "Add relationships",
  "working_memory.read": "Read working memory",
  "working_memory.write": "Write working memory",
  "locks.acquire": "Take coordination locks",
  "capture.write": "Record automatic-capture sessions and events",
  "capture.system": "Also record privileged system and tool events, and edit capture profiles",
};

const EXPIRY_OPTIONS = [
  { label: "15 minutes", seconds: 15 * 60 },
  { label: "1 hour", seconds: 3600 },
  { label: "24 hours", seconds: 24 * 3600 },
  { label: "7 days", seconds: 7 * 24 * 3600 },
];

const AGENTS = [
  { family: "codex", label: "Codex" },
  { family: "claude-code", label: "Claude Code" },
  { family: "openclaw", label: "OpenClaw" },
] as const;
type AgentFamily = (typeof AGENTS)[number]["family"];
const AGENT_LABEL: Record<string, string> = Object.fromEntries(AGENTS.map((a) => [a.family, a.label]));

const NATIVE_EXPIRY_OPTIONS = EXPIRY_OPTIONS.filter((option) => option.seconds <= 3600);

const when = new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeStyle: "short" });

export function at(value: string | null): string {
  return value ? when.format(new Date(value)) : "–";
}

export function message(cause: unknown): string {
  return cause instanceof Error ? cause.message : String(cause);
}

function CapabilityPicker({
  options,
  value,
  onChange,
}: {
  options: string[];
  value: string[];
  onChange: (next: string[]) => void;
}) {
  return (
    <fieldset className="capabilities">
      <legend>Capabilities</legend>
      {options.map((capability) => (
        <label key={capability} className="check">
          <input
            type="checkbox"
            checked={value.includes(capability)}
            onChange={(event) =>
              onChange(
                event.target.checked
                  ? [...value, capability]
                  : value.filter((item) => item !== capability),
              )
            }
          />
          <code>{capability}</code>
          <span className="muted">{CAPABILITY_HELP[capability] ?? ""}</span>
        </label>
      ))}
    </fieldset>
  );
}

/** Where a credential is held: one workspace (plus the shared memories), or the whole organization. */
function scopeName(row: ScopeFields): string {
  return row.workspace_name ?? (row.workspace_id ? "workspace" : "Organization-wide");
}

/**
 * Which workspace a new credential is held to. An organization-wide console
 * can issue into any workspace or the whole organization; a workspace-scoped
 * one only into its own, so there is nothing to pick.
 */
function ScopePicker({
  issuer,
  workspaces,
  value,
  onChange,
}: {
  issuer: ScopeFields;
  workspaces: SettingsWorkspaces | null;
  value: string;
  onChange: (value: string) => void;
}) {
  if (issuer.workspace_id) {
    return (
      <p className="field">
        <span>Scope</span>
        <strong data-testid="issue-scope">
          {issuer.workspace_name ?? "This workspace"}, plus the shared memories
        </strong>
      </p>
    );
  }
  return (
    <label className="field">
      <span>Scope</span>
      <select value={value} onChange={(e) => onChange(e.target.value)} aria-label="Scope">
        <option value="">Organization-wide: every workspace</option>
        {(workspaces?.items ?? []).map((w) => (
          <option key={w.id} value={w.id}>
            {`${w.name} + shared`}
          </option>
        ))}
      </select>
    </label>
  );
}

function Secret({ label, value, note }: { label: string; value: string; note: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="secret" role="status">
      <span className="label">{label}</span>
      <div className="secret-row">
        <code data-testid="secret">{value}</code>
        <button
          type="button"
          onClick={() => {
            navigator.clipboard?.writeText(value).then(() => setCopied(true));
          }}
        >
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <p className="notice">{note}</p>
    </div>
  );
}

/**
 * A native agent setup link: the same `albert-*-lifecycle connect` command that
 * connects an agent to Albert Cloud redeems it here. One link per computer, so
 * each computer gets its own credential and is revoked on its own.
 */
function NativeLinkForm({
  options,
  issuer,
  workspaces,
  onCreated,
}: {
  options: string[];
  issuer: ScopeFields;
  workspaces: SettingsWorkspaces | null;
  onCreated: () => void;
}) {
  const [family, setFamily] = useState<AgentFamily>("codex");
  const [name, setName] = useState("");
  const [workspace, setWorkspace] = useState("");
  const [capabilities, setCapabilities] = useState<string[]>(["capture.write", "memory.read"]);
  const [expires, setExpires] = useState(15 * 60);
  const [created, setCreated] = useState<NativeLinkCreated | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const needsWorkspace = !issuer.workspace_id && !workspace;

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const result = await createConnectionLink({
        name: name.trim(),
        capabilities,
        expires_in_seconds: expires,
        workspace_id: workspace || undefined,
        adapter_family: family,
      });
      setCreated(result as NativeLinkCreated);
      onCreated();
    } catch (cause) {
      setError(message(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card settings-card" aria-labelledby="native-title">
      <h2 id="native-title">Connect an agent</h2>
      <p className="muted">
        Automatic memory capture and recall for Codex, Claude Code or OpenClaw on another computer.
        Create one link per computer: each one works once, expires within an hour, and gives that
        computer its own credential, held to one workspace.
      </p>
      <form onSubmit={submit}>
        <label className="field">
          <span>Agent</span>
          <select
            value={family}
            aria-label="Agent"
            onChange={(e) => setFamily(e.target.value as AgentFamily)}
          >
            {AGENTS.map((agent) => (
              <option key={agent.family} value={agent.family}>
                {agent.label}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>Computer</span>
          <input
            value={name}
            maxLength={150}
            required
            placeholder="for example: arthur laptop"
            aria-label="Computer"
            onChange={(e) => setName(e.target.value)}
          />
        </label>
        {issuer.workspace_id ? (
          <ScopePicker issuer={issuer} workspaces={workspaces} value={workspace} onChange={setWorkspace} />
        ) : (
          <label className="field">
            <span>Workspace</span>
            <select value={workspace} onChange={(e) => setWorkspace(e.target.value)} aria-label="Workspace">
              <option value="">Choose a workspace</option>
              {(workspaces?.items ?? []).map((w) => (
                <option key={w.id} value={w.id}>
                  {`${w.name} + shared`}
                </option>
              ))}
            </select>
          </label>
        )}
        <CapabilityPicker options={options} value={capabilities} onChange={setCapabilities} />
        <label className="field">
          <span>Expires after</span>
          <select value={expires} onChange={(e) => setExpires(Number(e.target.value))}>
            {NATIVE_EXPIRY_OPTIONS.map((option) => (
              <option key={option.seconds} value={option.seconds}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
        <button type="submit" disabled={busy || !capabilities.length || !name.trim() || needsWorkspace}>
          Create setup link
        </button>
      </form>
      {error ? <p className="search-error" role="alert">{error}</p> : null}
      {created ? (
        <>
          <Secret
            label={`${AGENT_LABEL[created.adapter_family] ?? "Agent"} setup link`}
            value={created.url}
            note="Shown once. Paste it only into the connect command's prompt on that computer."
          />
          <div className="setup-steps" data-testid="setup-steps">
            <p className="muted">
              On that computer, install the release this Albert runs (albert-memory{" "}
              {created.package_version}), connect, and check:
            </p>
            <pre className="mono">
              {[created.install_command, created.connect_command, created.doctor_command].join("\n")}
            </pre>
            <p className="muted">
              <code>connect</code> asks for the link without echoing it, verifies that this Albert
              signed it, and restores the previous setup and revokes the new credential if anything
              fails.
            </p>
          </div>
        </>
      ) : null}
    </section>
  );
}

function LinkForm({
  options,
  issuer,
  workspaces,
  onCreated,
}: {
  options: string[];
  issuer: ScopeFields;
  workspaces: SettingsWorkspaces | null;
  onCreated: () => void;
}) {
  const [name, setName] = useState("Albert Cloud");
  const [workspace, setWorkspace] = useState("");
  const [capabilities, setCapabilities] = useState<string[]>(["console.read"]);
  const [expires, setExpires] = useState(3600);
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const created = await createConnectionLink({
        name,
        capabilities,
        expires_in_seconds: expires,
        workspace_id: workspace || undefined,
      });
      setUrl(created.url);
      onCreated();
    } catch (cause) {
      setError(message(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card settings-card" aria-labelledby="link-title">
      <h2 id="link-title">One-time connection link</h2>
      <p className="muted">
        Paste it into Albert Cloud&apos;s <b>Connect external Albert</b>, or give it to an MCP or REST
        client. It works once, then mints a key with only the capabilities you choose here. To set up
        automatic memory for Codex, Claude Code or OpenClaw, use <b>Connect an agent</b> instead.
      </p>
      <form onSubmit={submit}>
        <label className="field">
          <span>Name</span>
          <input value={name} maxLength={200} required onChange={(e) => setName(e.target.value)} />
        </label>
        <ScopePicker issuer={issuer} workspaces={workspaces} value={workspace} onChange={setWorkspace} />
        <CapabilityPicker options={options} value={capabilities} onChange={setCapabilities} />
        <label className="field">
          <span>Expires after</span>
          <select value={expires} onChange={(e) => setExpires(Number(e.target.value))}>
            {EXPIRY_OPTIONS.map((option) => (
              <option key={option.seconds} value={option.seconds}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
        <button type="submit" disabled={busy || !capabilities.length || !name.trim()}>
          Create link
        </button>
      </form>
      {error ? <p className="search-error" role="alert">{error}</p> : null}
      {url ? (
        <Secret
          label="Connection link"
          value={url}
          note="Shown once. Anyone with this link can redeem it until it is used or expires."
        />
      ) : null}
    </section>
  );
}

function KeyForm({
  options,
  issuer,
  workspaces,
  restUrl,
  mcpUrl,
  onCreated,
}: {
  options: string[];
  issuer: ScopeFields;
  workspaces: SettingsWorkspaces | null;
  restUrl: string;
  mcpUrl: string;
  onCreated: () => void;
}) {
  const [name, setName] = useState("");
  const [workspace, setWorkspace] = useState("");
  const [capabilities, setCapabilities] = useState<string[]>(["memory.read"]);
  const [key, setKey] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const created = await createApiKey({
        name,
        capabilities,
        workspace_id: workspace || undefined,
      });
      setKey(created.credential);
      onCreated();
    } catch (cause) {
      setError(message(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card settings-card" aria-labelledby="key-title">
      <h2 id="key-title">Least-privilege API key</h2>
      <p className="muted">
        For manual setup. Each key gets its own identity, so you can audit and revoke one agent
        without touching the others.
      </p>
      <form onSubmit={submit}>
        <label className="field">
          <span>Name</span>
          <input
            value={name}
            maxLength={200}
            required
            placeholder="Research agent"
            onChange={(e) => setName(e.target.value)}
          />
        </label>
        <ScopePicker issuer={issuer} workspaces={workspaces} value={workspace} onChange={setWorkspace} />
        <CapabilityPicker options={options} value={capabilities} onChange={setCapabilities} />
        <button type="submit" disabled={busy || !capabilities.length || !name.trim()}>
          Create key
        </button>
      </form>
      {error ? <p className="search-error" role="alert">{error}</p> : null}
      {key ? (
        <>
          <Secret
            label="API key"
            value={key}
            note="Shown once. Store it in the agent's secret store; Albert keeps only a hash."
          />
          <dl className="config">
            <dt>REST URL</dt>
            <dd>
              <code>{restUrl}</code>
            </dd>
            <dt>MCP URL</dt>
            <dd>
              <code>{mcpUrl}</code>
            </dd>
          </dl>
        </>
      ) : null}
    </section>
  );
}

export function SettingsPanel() {
  const [data, setData] = useState<Credentials | null>(null);
  const [workspaces, setWorkspaces] = useState<SettingsWorkspaces | null>(null);
  const [error, setError] = useState<{ status?: number; text: string } | null>(null);

  const load = useCallback(() => {
    getCredentials()
      .then((next) => {
        setData(next);
        setError(null);
      })
      .catch((cause) => setError({ status: cause?.status, text: message(cause) }));
    listSettingsWorkspaces()
      .then(setWorkspaces)
      .catch(() => setWorkspaces(null));
  }, []);

  useEffect(load, [load]);

  async function revoke(kind: "key" | "link", id: string, name: string) {
    if (!window.confirm(`Revoke ${kind === "key" ? "API key" : "connection link"} "${name}"?`)) {
      return;
    }
    try {
      await (kind === "key" ? revokeApiKey(id) : revokeConnectionLink(id));
      load();
    } catch (cause) {
      window.alert(message(cause));
    }
  }

  if (error?.status === 403) {
    return (
      <div className="error-box" role="alert">
        <p>
          The console&apos;s API key can&apos;t manage credentials. Issue it a key with{" "}
          <code>keys.manage</code> and restart the console. Settings issues credentials no wider
          than the console principal: give it no workspace to manage the whole organization.
        </p>
        <pre className="mono">
          albert-admin create-key --principal-id &lt;console principal id&gt; --name console
          --capabilities console.read,memory.read,keys.manage
        </pre>
      </div>
    );
  }
  if (error) return <div className="error-box" role="alert">{error.text}</div>;
  if (!data) return <p className="empty">Loading…</p>;

  const options = data.grantable_capabilities;
  return (
    <div className="ops settings">
      <NativeLinkForm options={options} issuer={data} workspaces={workspaces} onCreated={load} />
      <div className="grid-2">
        <LinkForm options={options} issuer={data} workspaces={workspaces} onCreated={load} />
        <KeyForm
          options={options}
          issuer={data}
          workspaces={workspaces}
          restUrl={data.rest_url}
          mcpUrl={data.mcp_url}
          onCreated={load}
        />
      </div>

      <section className="card" aria-labelledby="links-title">
        <h2 id="links-title">Connection links</h2>
        {data.connection_links.length ? (
          <table className="data stack" data-testid="links">
            <thead>
              <tr>
                <th>Name</th>
                <th>Type</th>
                <th>Scope</th>
                <th>Capabilities</th>
                <th>State</th>
                <th>Expires</th>
                <th>Used</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {data.connection_links.map((link) => (
                <tr key={link.id}>
                  <td data-label="Name">{link.name}</td>
                  <td data-label="Type">
                    {link.adapter_family
                      ? `${AGENT_LABEL[link.adapter_family] ?? link.adapter_family} setup`
                      : "Connection link"}
                  </td>
                  <td data-label="Scope">{scopeName(link)}</td>
                  <td data-label="Capabilities" className="mono">
                    {link.capabilities.join(", ")}
                  </td>
                  <td data-label="State">
                    <span className={`badge ${link.state === "open" ? "on" : ""}`}>{link.state}</span>
                  </td>
                  <td data-label="Expires">{at(link.expires_at)}</td>
                  <td data-label="Used">{at(link.used_at)}</td>
                  <td className="right">
                    {link.state === "open" ? (
                      <button type="button" className="revoke" onClick={() => revoke("link", link.id, link.name)}>
                        Revoke
                      </button>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="muted">No connection links yet.</p>
        )}
      </section>

      <section className="card" aria-labelledby="keys-title">
        <h2 id="keys-title">API keys</h2>
        <table className="data stack" data-testid="keys">
          <thead>
            <tr>
              <th>Name</th>
              <th>Scope</th>
              <th>Prefix</th>
              <th>Capabilities</th>
              <th>Created</th>
              <th>Last used</th>
              <th>State</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {data.api_keys.map((key) => (
              <tr key={key.id}>
                <td data-label="Name">
                  {key.name}
                  {key.current ? <span className="muted"> (this console)</span> : null}
                </td>
                <td data-label="Scope">{scopeName(key)}</td>
                <td data-label="Prefix" className="mono">
                  {key.prefix}
                </td>
                <td data-label="Capabilities" className="mono">
                  {key.capabilities.join(", ")}
                </td>
                <td data-label="Created">{at(key.created_at)}</td>
                <td data-label="Last used">{at(key.last_used_at)}</td>
                <td data-label="State">
                  <span className={`badge ${key.active ? "on" : ""}`}>{key.active ? "active" : "revoked"}</span>
                </td>
                <td className="right">
                  {key.active && !key.current ? (
                    <button type="button" className="revoke" onClick={() => revoke("key", key.id, key.name)}>
                      Revoke
                    </button>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}
