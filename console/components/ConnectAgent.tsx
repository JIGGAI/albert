"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { createConnectionLink, getCredentials, listSettingsWorkspaces } from "@/lib/api";
import type { Credentials, NativeLinkCreated, ScopeFields, SettingsWorkspaces } from "@/lib/types";
import {
  AGENT_LABEL,
  AGENTS,
  type AgentFamily,
  CapabilityPicker,
  EXPIRY_OPTIONS,
  message,
  ScopePicker,
  Secret,
} from "./credentials";

const NATIVE_EXPIRY_OPTIONS = EXPIRY_OPTIONS.filter((option) => option.seconds <= 3600);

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
        computer its own credential, held to one workspace. Once connected, the agent appears in
        the table above as soon as it recalls or stores.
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
              fails. Open and used setup links are listed under{" "}
              <Link href="/settings">Settings</Link>, where they can be revoked.
            </p>
          </div>
        </>
      ) : null}
    </section>
  );
}

/**
 * The "Connect an agent" card on the Agents page. It needs the console key to
 * hold keys.manage; a read-only console sees a note instead of the form, and the
 * activity above it is unaffected.
 */
export function ConnectAgent() {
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

  if (error?.status === 403) {
    return (
      <section className="card settings-card" aria-labelledby="native-title">
        <h2 id="native-title">Connect an agent</h2>
        <p className="muted" data-testid="connect-agent-locked">
          Issuing setup links needs a console key with <code>keys.manage</code>. See{" "}
          <Link href="/settings">Settings</Link> for the command that issues one.
        </p>
      </section>
    );
  }
  if (error) {
    return (
      <div className="error-box" role="alert">
        Connect an agent could not be loaded: {error.text}
      </div>
    );
  }
  if (!data) return null;

  return (
    <div className="settings connect-agent">
      <NativeLinkForm
        options={data.grantable_capabilities}
        issuer={data}
        workspaces={workspaces}
        onCreated={load}
      />
    </div>
  );
}
