"use client";

import { useState } from "react";
import type { ScopeFields, SettingsWorkspaces } from "@/lib/types";

/**
 * Building blocks shared by the credential forms: Settings issues keys and
 * generic connection links, the Agents page issues native agent setup links.
 */

export const CAPABILITY_HELP: Record<string, string> = {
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

export const EXPIRY_OPTIONS = [
  { label: "15 minutes", seconds: 15 * 60 },
  { label: "1 hour", seconds: 3600 },
  { label: "24 hours", seconds: 24 * 3600 },
  { label: "7 days", seconds: 7 * 24 * 3600 },
];

export const AGENTS = [
  { family: "codex", label: "Codex" },
  { family: "claude-code", label: "Claude Code" },
  { family: "openclaw", label: "OpenClaw" },
] as const;
export type AgentFamily = (typeof AGENTS)[number]["family"];
export const AGENT_LABEL: Record<string, string> = Object.fromEntries(
  AGENTS.map((a) => [a.family, a.label]),
);

const when = new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeStyle: "short" });

export function at(value: string | null): string {
  return value ? when.format(new Date(value)) : "–";
}

export function message(cause: unknown): string {
  return cause instanceof Error ? cause.message : String(cause);
}

/** Where a credential is held: one workspace (plus the shared memories), or the whole organization. */
export function scopeName(row: ScopeFields): string {
  return row.workspace_name ?? (row.workspace_id ? "workspace" : "Organization-wide");
}

export function CapabilityPicker({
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

/**
 * Which workspace a new credential is held to. An organization-wide console
 * can issue into any workspace or the whole organization; a workspace-scoped
 * one only into its own, so there is nothing to pick.
 */
export function ScopePicker({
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

export function Secret({ label, value, note }: { label: string; value: string; note: string }) {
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
