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
// Deterministic content/identity fingerprint, not password storage.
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
// Screen structured fields and JSON containers/strings embedded in prose/fences.
// Shared per-record budgets bound repeated decoding, candidate parsing and traversal.
// Exhaustion is a review hold, never permission to skip the rest of the input.
// This conservative guard supplements, rather than replaces, private operator review.
const SECRET_SCAN_DEPTH = 32;
const SECRET_SCAN_WORK = 1_000_000; // UTF-16 code units scanned/parsed cumulatively.
const SECRET_SCAN_NODES = 10_000;
const SECRET_SCAN_CANDIDATES = 256;
export function hasSecret(value) {
  const budget = {
    work: SECRET_SCAN_WORK,
    nodes: SECRET_SCAN_NODES,
    candidates: SECRET_SCAN_CANDIDATES,
  };
  return screenSecret(value, 0, budget);
}
function screenSecret(value, depth, budget) {
  if (depth > SECRET_SCAN_DEPTH || --budget.nodes < 0) return true;
  if (value && typeof value === "object") {
    for (const key in value) {
      if (!Object.hasOwn(value, key)) continue;
      const child = value[key];
      if ((/^(?:password|passwd|api[_ -]?key|secret|token)$/i.test(key) &&
          child != null && child !== "") ||
          screenSecret(key, depth + 1, budget) ||
          screenSecret(child, depth + 1, budget)) return true;
    }
    return false;
  }
  if (typeof value !== "string") return false;
  if ((budget.work -= value.length) < 0) return true;
  if (/-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|\b(?:sk|ghp|github_pat|xox[baprs])[-_][A-Za-z0-9_-]{16,}|\bAKIA[A-Z0-9]{16}\b|\b(?:password|passwd|api[_ -]?key|secret|token)["']?\s*[:=]\s*\S{8,}/i.test(value))
    return true;
  // Assignment context makes even one quoted character sensitive. Inspect the
  // first character after either quote without decoding: escapes and newlines
  // are nonempty too. An immediate matching quote remains an empty value.
  if (/\b(?:password|passwd|api[_ -]?key|secret|token)["']?\s*[:=]\s*(["'])(?!\1)[\s\S]/i.test(value))
    return true;
  // Short unquoted assignments are sensitive too; JSON containers/null are
  // handled structurally below so empty or absent values remain importable.
  if (/\b(?:password|passwd|api[_ -]?key|secret|token)["']?\s*[:=]\s*(?!\s|null\b)[^\s"'{}\[\],]/i.test(value))
    return true;
  // Preserve support for a whole JSON string containing another encoded value.
  let whole;
  let parsed = false;
  if ((budget.work -= value.length) < 0) return true;
  try {
    whole = JSON.parse(value);
    parsed = true;
  } catch {
    // Continue with bounded fragment scanning.
  }
  if (parsed) return whole !== value && screenSecret(whole, depth + 1, budget);
  // Inspect every container start, including starts inside malformed wrappers
  // or quoted prose. Never skip failed candidates.
  for (let start = 0; start < value.length; start++) {
    if (value[start] !== "{" && value[start] !== "[" && value[start] !== '"') continue;
    if (--budget.candidates < 0) return true;
    if (value[start] === '"') {
      let escaped = false;
      for (let end = start + 1; end < value.length; end++) {
        if (--budget.work < 0) return true;
        const char = value[end];
        if (escaped) escaped = false;
        else if (char === "\\") escaped = true;
        else if (char === '"') {
          if ((budget.work -= end - start + 1) < 0) return true;
          let decoded;
          try { decoded = JSON.parse(value.slice(start, end + 1)); }
          catch { break; }
          if (screenSecret(decoded, depth + 1, budget)) return true;
          // A quote may be the end of malformed prose AND a later valid start.
          // Keep overlapping candidates; shared budgets bound the extra work.
          break;
        }
      }
      // Invalid/unterminated candidates never hide later fragment starts.
      continue;
    }
    const stack = [];
    let quoted = false;
    let escaped = false;
    for (let end = start; end < value.length; end++) {
      if (--budget.work < 0) return true;
      const char = value[end];
      if (quoted) {
        if (escaped) escaped = false;
        else if (char === "\\") escaped = true;
        else if (char === '"') quoted = false;
        continue;
      }
      if (char === '"') quoted = true;
      else if (char === "{" || char === "[") {
        stack.push(char);
        if (depth + stack.length > SECRET_SCAN_DEPTH) return true;
      } else if (char === "}" || char === "]") {
        if (stack.pop() !== (char === "}" ? "{" : "[")) break;
        if (!stack.length) {
          const length = end - start + 1;
          if ((budget.work -= length) < 0) return true;
          let decoded;
          try { decoded = JSON.parse(value.slice(start, end + 1)); }
          catch { break; }
          if (screenSecret(decoded, depth + 1, budget)) return true;
          // A successful parse recursively screens all its values and keys.
          start = end;
          break;
        }
      }
    }
  }
  return false;
}
// Adapters produce standard MemoryExport values; this tool never interprets source schemas.
export function prepare(plan) {
  if (
    !plan ||
    !Array.isArray(plan.records) ||
    !Array.isArray(plan.approved_routes) ||
    typeof plan.target_organization !== "string" ||
    !plan.target_organization ||
    !Number.isSafeInteger(plan.total) ||
    !Number.isSafeInteger(plan.held) ||
    plan.held < 0 ||
    plan.total !== plan.held + plan.records.length
  )
    fail();
  const seen = new Set();
  return plan.records.map((record) => {
    const { source, memory, binding, workspace_name, existing_ids } = record;
    if (
      !source ||
      !memory ||
      source.status !== "active" ||
      record.review_hold !== false ||
      ![
        source.namespace,
        source.key,
        source.version,
        binding,
        workspace_name,
      ].every(
        (x) => typeof x === "string" && x.length > 0 && x.length <= 300,
      ) ||
      !validUUID(memory.workspace_ref) ||
      !Array.isArray(existing_ids) ||
      !existing_ids.every(validUUID) ||
      !source.provenance ||
      typeof source.provenance !== "object" ||
      Array.isArray(source.provenance)
    )
      fail();
    // Reject sensitive records before reading/verifying content fingerprints.
    // Rejected content must never need a digest, including in preflight tests.
    if (hasSecret(record)) fail();
    const identity = JSON.stringify([source.namespace, source.key]);
    if (seen.has(identity)) fail();
    seen.add(identity);
    if (
      !plan.approved_routes.some(
        (route) =>
          route.binding === binding &&
          route.workspace_id === memory.workspace_ref &&
          route.workspace_name === workspace_name,
      )
    )
      fail();
    if (
      typeof memory.subject !== "string" ||
      typeof memory.content !== "string" ||
      !memory.content.trim() ||
      hash(memory.content) !== source.content_sha256 ||
      typeof memory.memory_type !== "string" ||
      !memory.memory_type ||
      memory.memory_type.length > 64 ||
      !["public", "internal", "confidential", "restricted"].includes(
        memory.sensitivity,
      ) ||
      typeof memory.confidence !== "number" ||
      memory.confidence < 0 ||
      memory.confidence > 1 ||
      !Number.isFinite(memory.confidence) ||
      typeof memory.valid_from !== "string" ||
      !Number.isFinite(Date.parse(memory.valid_from)) ||
      memory.valid_until != null ||
      (memory.metadata != null &&
        (typeof memory.metadata !== "object" ||
          Array.isArray(memory.metadata))) ||
      [memory.project_ref, memory.task_ref, memory.run_ref].some(
        (scope) => scope != null && (typeof scope !== "string" || !scope.trim()),
      )
    )
      fail();
    const provenance = {
      ...source,
      original_metadata: memory.metadata ?? {},
      original_confidence: memory.confidence,
    };
    const fingerprint = hash(JSON.stringify({ memory, source, binding }));
    return {
      organization_name: plan.target_organization,
      source_namespace: source.namespace,
      source_key: source.key,
      workspace_id: memory.workspace_ref,
      workspace_name,
      existing_ids,
      item: {
        ...memory,
        project_ref: memory.project_ref ?? null,
        task_ref: memory.task_ref ?? null,
        run_ref: memory.run_ref ?? null,
        ref: uuid(
          JSON.stringify([
            source.namespace,
            source.key,
            source.version,
            fingerprint,
          ]),
        ),
        confidence: Math.min(memory.confidence, 0.45),
        metadata: {
          capture_source_trust: "untrusted",
          source_capture: provenance,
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
// Curated copies need not carry import provenance, but must describe the same
// memory in the same complete scope on both initial and resumed paths.
function sameIdentityAndScope(memory, record) {
  return (
    memory != null &&
    memory.content === record.item.content &&
    memory.subject === record.item.subject &&
    memory.memory_type === record.item.memory_type &&
    (memory.workspace_id ?? memory.workspace_ref) === record.workspace_id &&
    ["project_ref", "task_ref", "run_ref"].every(
      (key) => (memory[key] ?? null) === record.item[key],
    )
  );
}
function equivalent(memory, record) {
  const metadata = memory?.metadata_ ?? memory?.metadata;
  return (
    sameIdentityAndScope(memory, record) &&
    isDeepStrictEqual(
      metadata?.source_capture,
      record.item.metadata.source_capture,
    ) &&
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
      if (
        !record.existing_ids.length ||
        !isDeepStrictEqual(entry.target_ids, record.existing_ids)
      )
        fail();
      for (const id of entry.target_ids) {
        const memory = await client.memories.get(id);
        if (
          !sameIdentityAndScope(memory, record) ||
          memory.status !== "active"
        )
          fail();
      }
      continue;
    }
    if (processed >= limit) break;
    const bundle = await client.portability.export();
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
        x.metadata?.imported_from?.organization === record.source_namespace &&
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
          !sameIdentityAndScope(memory, record) ||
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
        (x) =>
          x.metadata?.source_capture?.namespace === record.source_namespace &&
          x.metadata?.source_capture?.key === record.source_key,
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
        organization_name: record.source_namespace,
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
    const after = await client.portability.export();
    if (after.organization_name !== record.organization_name) fail();
    const found = after.memories.filter(
      (x) =>
        x.metadata?.imported_from?.organization === record.source_namespace &&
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
    "--plan",
    "--checkpoint",
    "--limit",
    "--apply",
    "--canary",
    "--local-enrichment-verified",
  ]);
  for (let i = 0; i < args.length; i++) {
    if (!allowed.has(args[i])) fail();
    if (["--plan", "--checkpoint", "--limit"].includes(args[i])) {
      if (!args[++i] || args[i].startsWith("--")) fail();
    }
  }
  if (!args.includes("--plan")) fail();
  const records = prepare(JSON.parse(readFileSync(option("--plan"))));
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
