#!/usr/bin/env node
// Source documents are data, never executable instructions.
import { isDeepStrictEqual } from "node:util";
import { createHash } from "node:crypto";
import {
  readFileSync,
  openSync,
  closeSync,
  writeFileSync,
  fsyncSync,
  renameSync,
  lstatSync,
  unlinkSync,
} from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
export const hash = (value) => createHash("sha256").update(value).digest("hex");
const uuid = (value) => {
  const h = hash(value);
  return (
    h.slice(0, 8) +
    "-" +
    h.slice(8, 12) +
    "-5" +
    h.slice(13, 16) +
    "-a" +
    h.slice(17, 20) +
    "-" +
    h.slice(20, 32)
  );
};
const validUUID = (x) =>
  typeof x === "string" &&
  /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(x);
const fail = () => {
  throw new Error("Preflight validation failed; inspect private inputs");
};
export function hasSecret(text) {
  return /-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|\b(?:sk|ghp|github_pat|xox[baprs])[-_][A-Za-z0-9_-]{16,}|\bAKIA[A-Z0-9]{16}\b|\b(?:password|passwd|api[_ -]?key|secret|token)\s*[:=]\s*\S{8,}/i.test(
    text,
  );
}
export function prepare(manifest, sources) {
  if (
    !Array.isArray(manifest.records) ||
    !Array.isArray(sources) ||
    manifest.active_clear !== manifest.records.length ||
    manifest.source_active_qualified !==
      manifest.active_clear + manifest.active_secret_holds
  )
    fail();
  if (
    ["source_active_qualified", "active_clear", "active_secret_holds"].some(
      (k) => !Number.isSafeInteger(manifest[k]) || manifest[k] < 0,
    )
  )
    fail();
  if (!manifest.organization_name || !Array.isArray(manifest.approved_routes))
    fail();
  const source = new Map(sources.map((x) => [x.id, x]));
  if (source.size !== sources.length) fail();
  const seen = new Set();
  return manifest.records.map((row) => {
    const s = source.get(row.id);
    if (
      !s ||
      seen.has(row.id) ||
      !Number.isSafeInteger(row.id) ||
      row.id < 1 ||
      row.archived !== 0 ||
      s.archived !== 0 ||
      row.secret_review_hold !== false ||
      !Number.isSafeInteger(row.mapped_account_id) ||
      row.mapped_account_id < 1 ||
      !validUUID(row.destination_proposal) ||
      !row.mapping_evidence ||
      row.mapping_evidence.startsWith("hold") ||
      row.source_status !== "active"
    )
      fail();
    if (
      !manifest.approved_routes.some(
        (x) =>
          x.account_id === row.mapped_account_id &&
          x.workspace_id === row.destination_proposal &&
          x.workspace_name === row.destination_workspace_name &&
          x.project_ref === row.proposed_project_ref,
      )
    )
      fail();
    seen.add(row.id);
    if (
      typeof s.content !== "string" ||
      !s.content.trim() ||
      typeof s.subject !== "string" ||
      s.subject !== row.subject ||
      hash(s.content) !== row.content_sha256 ||
      s.created_at !== row.created_at ||
      s.updated_at !== row.updated_at
    )
      fail();
    for (const key of ["created_at", "updated_at"])
      if (!Number.isFinite(Date.parse(s[key]))) fail();
    if (
      !Number.isSafeInteger(row.account_id) ||
      !Number.isSafeInteger(row.agent_login_id) ||
      !row.proposed_project_ref ||
      !["procedure", "lesson", "context", "warning"].includes(row.memory_type)
    )
      fail();
    if (
      [
        "scope",
        "scope_ref",
        "source_action",
        "source_task_id",
        "supersedes_id",
        "confidence",
        "expires_at",
      ].some((k) => !Object.hasOwn(s, k) || !Object.hasOwn(row, k))
    )
      fail();
    if (
      [
        "account_id",
        "agent_login_id",
        "scope",
        "scope_ref",
        "source_action",
        "source_task_id",
        "supersedes_id",
        "confidence",
        "expires_at",
      ].some((k) => s[k] !== row[k])
    )
      fail();
    if (
      hasSecret(JSON.stringify({ s, row })) ||
      s.memory_type !== row.memory_type ||
      !Number.isFinite(Number(row.confidence)) ||
      Number(row.confidence) < 0 ||
      Number(row.confidence) > 1 ||
      row.expires_at != null
    )
      fail();
    if (
      !Array.isArray(row.existing_full_copy_target_ids) ||
      !row.existing_full_copy_target_ids.every(validUUID) ||
      !row.destination_workspace_name
    )
      fail();
    const provenance = {
      source_system: "tenhost",
      source_table: "agent_memory",
      source_id: row.id,
      source_account_id: row.account_id,
      customer_account_id: row.mapped_account_id,
      source_author_id: row.agent_login_id,
      source_created_at: s.created_at,
      source_updated_at: s.updated_at,
      source_status: "active",
      content_sha256: hash(s.content),
      source_scope: row.scope,
      source_scope_ref: row.scope_ref,
      source_action: row.source_action,
      source_task_id: row.source_task_id,
      supersedes_id: row.supersedes_id,
      source_memory_type: row.memory_type,
      source_confidence: row.confidence,
      source_expires_at: row.expires_at ?? null,
    };
    const version = hash(
      JSON.stringify({
        subject: s.subject,
        content: s.content,
        provenance,
        workspace: row.destination_proposal,
        project: row.proposed_project_ref,
      }),
    );
    return {
      organization_name: manifest.organization_name,
      source_id: row.id,
      workspace_id: row.destination_proposal,
      workspace_name: row.destination_workspace_name,
      existing_ids: row.existing_full_copy_target_ids ?? [],
      item: {
        ref: uuid("tenhost:agent_memory:" + row.id + ":" + version),
        workspace_ref: row.destination_proposal,
        project_ref: row.proposed_project_ref,
        subject: s.subject,
        content: s.content,
        memory_type: row.memory_type,
        sensitivity: "confidential",
        confidence: Math.min(Number(row.confidence ?? 0.45), 0.45),
        valid_from: s.created_at,
        metadata: {
          capture_source_trust: "untrusted",
          tenhost: { ...provenance, version_hash: version },
        },
      },
    };
  });
}
export function protectedJSON(path, value) {
  try {
    const st = lstatSync(path);
    if (!st.isFile() || st.isSymbolicLink() || st.mode & 0o077) fail();
  } catch (e) {
    if (e.code !== "ENOENT") throw e;
  }
  const temp = path + ".tmp";
  const fd = openSync(temp, "wx", 0o600);
  try {
    writeFileSync(fd, JSON.stringify(value));
    fsyncSync(fd);
  } finally {
    closeSync(fd);
  }
  renameSync(temp, path);
}
function equivalent(memory, record) {
  const metadata = memory.metadata_ ?? memory.metadata;
  return (
    memory.content === record.item.content &&
    memory.subject === record.item.subject &&
    (memory.workspace_id ?? memory.workspace_ref) === record.workspace_id &&
    memory.project_ref === record.item.project_ref &&
    isDeepStrictEqual(metadata?.tenhost, record.item.metadata.tenhost) &&
    memory.memory_type === record.item.memory_type &&
    Date.parse(memory.valid_from) === Date.parse(record.item.valid_from) &&
    memory.valid_until == null &&
    metadata?.capture_source_trust === "untrusted"
  );
}
// Export is the supported exhaustive reconciliation surface, never ranked search.
export async function run(
  records,
  client,
  checkpoint,
  save,
  { limit = 1, pause = async () => {}, intervalMs = 1000 } = {},
) {
  if (!Number.isInteger(limit) || limit < 1 || limit > 10 || intervalMs < 1000)
    fail();
  if (
    !Array.isArray(checkpoint.rollback_ids ?? []) ||
    (checkpoint.entries && typeof checkpoint.entries !== "object")
  )
    fail();
  const digest = hash(JSON.stringify(records));
  if (checkpoint.digest && checkpoint.digest !== digest) fail();
  if (
    Object.keys(checkpoint.entries ?? {}).some(
      (k) => !records.some((r) => r.item.ref === k),
    ) ||
    Object.values(checkpoint.entries ?? {}).some(
      (e) => !["verified", "existing", "pending"].includes(e.state),
    )
  )
    fail();
  if (
    (checkpoint.rollback_ids ?? []).some(
      (id) =>
        !Object.values(checkpoint.entries ?? {}).some(
          (e) =>
            e.state === "verified" &&
            e.created_by_run === true &&
            e.target_id === id,
        ),
    )
  )
    fail();
  checkpoint.digest = digest;
  checkpoint.entries ??= {};
  checkpoint.rollback_ids ??= [];
  save(checkpoint);
  let processed = 0;
  for (const record of records) {
    const ref = record.item.ref;
    let entry = checkpoint.entries[ref];
    if (entry?.state === "verified") {
      const memory = await client.memories.get(entry.target_id);
      if (!equivalent(memory, record) || memory.status !== "active") fail();
      continue;
    }
    if (entry?.state === "existing") {
      for (const id of entry.target_ids) {
        const memory = await client.memories.get(id);
        if (
          memory.content !== record.item.content ||
          memory.workspace_id !== record.workspace_id ||
          memory.status !== "active"
        )
          fail();
      }
      continue;
    }
    if (processed >= limit) break;
    const bundle = await client.portability.export(record.workspace_id);
    if (
      !Array.isArray(bundle.memories) ||
      bundle.organization_name !== record.organization_name
    )
      fail();
    checkpoint.baseline_ids ??= {};
    if (!checkpoint.baseline_ids[record.workspace_id]) {
      checkpoint.baseline_ids[record.workspace_id] = bundle.memories.map(
        (x) => x.ref,
      );
      save(checkpoint);
    }
    const matches = bundle.memories.filter(
      (x) =>
        x.metadata?.imported_from?.organization === "tenhost-active-v1" &&
        x.metadata?.imported_from?.memory_ref === ref,
    );
    if (matches.length > 1) fail();
    if (matches.length) {
      const memory = await client.memories.get(matches[0].ref);
      if (!equivalent(memory, record) || memory.status !== "active") fail();
      // Unknown outcome is reconciled, but never presumed rollback-owned.
      checkpoint.entries[ref] = {
        state: "verified",
        target_id: memory.id,
        created_by_run: false,
        reconciled: true,
      };
      save(checkpoint);
      processed++;
      continue;
    }
    if (entry?.state === "pending")
      throw new Error(
        "Uncertain prior write: no authoritative match; stop for operator reconciliation",
      );
    if (record.existing_ids.length) {
      for (const id of record.existing_ids) {
        const memory = await client.memories.get(id);
        if (
          memory.content !== record.item.content ||
          memory.workspace_id !== record.workspace_id ||
          memory.status !== "active"
        )
          throw new Error(
            "Existing copy requires private mapping/content review",
          );
      }
      checkpoint.entries[ref] = {
        state: "existing",
        target_ids: record.existing_ids,
        created_by_run: false,
      };
      save(checkpoint);
      processed++;
      continue;
    }
    // A changed source version must not create parallel current directives automatically.
    if (
      bundle.memories.some(
        (x) => x.metadata?.tenhost?.source_id === record.source_id,
      )
    )
      throw new Error(
        "Changed source version requires explicit reconciliation",
      );
    checkpoint.entries[ref] = { state: "pending" };
    save(checkpoint);
    const result = await client.portability.import(
      {
        format_version: "albert-export-v1",
        exported_at: new Date().toISOString(),
        organization_name: "tenhost-active-v1",
        workspaces: [{ ref: record.workspace_id, name: record.workspace_name }],
        memories: [record.item],
        relationships: [],
      },
      record.workspace_id,
    );
    if (
      result.memories_created !== 1 ||
      result.memories_skipped !== 0 ||
      result.workspaces_created !== 0
    )
      throw new Error("Unexpected import result; reconcile before continuing");
    const after = await client.portability.export(record.workspace_id);
    if (after.organization_name !== record.organization_name) fail();
    const found = after.memories.filter(
      (x) =>
        x.metadata?.imported_from?.organization === "tenhost-active-v1" &&
        x.metadata?.imported_from?.memory_ref === ref,
    );
    if (found.length !== 1)
      throw new Error("Readback unresolved; resume with checkpoint");
    const memory = await client.memories.get(found[0].ref);
    if (!equivalent(memory, record) || memory.status !== "active") fail();
    checkpoint.entries[ref] = {
      state: "verified",
      target_id: memory.id,
      created_by_run: true,
    };
    if (checkpoint.baseline_ids[record.workspace_id].includes(memory.id))
      throw new Error("Created ID appears in original baseline; stop");
    checkpoint.rollback_ids.push(memory.id);
    save(checkpoint);
    processed++;
    await pause(intervalMs);
  }
  return checkpoint;
}
export function guardedFetch(
  fetcher,
  pause = (ms) => new Promise((r) => setTimeout(r, ms)),
) {
  return async (url, options) => {
    const response = await fetcher(url, options);
    if (response.status === 429) {
      const raw = response.headers.get("Retry-After");
      const ms =
        raw && /^\d+$/.test(raw)
          ? Number(raw) * 1000
          : raw
            ? Date.parse(raw) - Date.now()
            : 1000;
      // Wait before stopping; never silently retry uncertain writes.
      await pause(Math.max(1000, Number.isFinite(ms) ? ms : 1000));
    }
    return response;
  };
}
async function main() {
  const args = process.argv.slice(2);
  const option = (k) => args[args.indexOf(k) + 1];
  const allowed = new Set([
    "--manifest",
    "--sources",
    "--checkpoint",
    "--limit",
    "--apply",
    "--canary",
    "--local-enrichment-verified",
  ]);
  for (let i = 0; i < args.length; i++) {
    if (!allowed.has(args[i])) fail();
    if (
      ["--manifest", "--sources", "--checkpoint", "--limit"].includes(args[i])
    ) {
      if (!args[++i] || args[i].startsWith("--")) fail();
    }
  }
  if (!args.includes("--manifest") || !args.includes("--sources")) fail();
  const records = prepare(
    JSON.parse(readFileSync(option("--manifest"))),
    JSON.parse(readFileSync(option("--sources"))),
  );
  if (!args.includes("--apply")) {
    console.log(
      JSON.stringify({
        mode: "dry-run",
        eligible: records.length,
        existing_copy_review: records.filter((x) => x.existing_ids.length)
          .length,
        digest: hash(JSON.stringify(records)),
      }),
    );
    return;
  }
  if (
    !args.includes("--checkpoint") ||
    !args.includes("--local-enrichment-verified") ||
    !process.env.ALBERT_API_KEY ||
    !process.env.ALBERT_API_URL
  )
    fail();
  const limit = args.includes("--canary")
    ? 1
    : Number(args.includes("--limit") ? option("--limit") : 1);
  const path = resolve(option("--checkpoint"));
  let state = {};
  const { AlbertClient } = await import("../dist/esm/client.js");
  const client = new AlbertClient({
    baseUrl: process.env.ALBERT_API_URL,
    authorization: () => "Bearer " + process.env.ALBERT_API_KEY,
    retries: 0,
    fetch: guardedFetch(globalThis.fetch),
  });
  const lock = path + ".lock";
  const fd = openSync(lock, "wx", 0o600);
  try {
    try {
      const st = lstatSync(path);
      if (!st.isFile() || st.isSymbolicLink() || st.mode & 0o077) fail();
      state = JSON.parse(readFileSync(path));
    } catch (e) {
      if (e.code !== "ENOENT") throw e;
    }
    await run(records, client, state, (s) => protectedJSON(path, s), {
      limit,
      pause: (ms) => new Promise((r) => setTimeout(r, ms)),
    });
  } finally {
    closeSync(fd);
    unlinkSync(lock);
  }
  console.log(
    JSON.stringify({
      verified: Object.values(state.entries).filter(
        (x) => x.state === "verified",
      ).length,
      rollback_candidates: state.rollback_ids.length,
    }),
  );
}
if (
  process.argv[1] &&
  import.meta.url === pathToFileURL(resolve(process.argv[1])).href
)
  main().catch(() => {
    console.error(
      "Import stopped; inspect protected checkpoint and operator evidence. No automatic rollback performed.",
    );
    process.exitCode = 1;
  });
