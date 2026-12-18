import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, statSync, writeFileSync, symlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import {
  prepare,
  run,
  hash,
  hasSecret,
  guardedFetch,
  protectedJSON,
} from "../tools/tenhost-import.mjs";
const workspace = "11111111-1111-4111-a111-111111111111";
function fixture() {
  const s = {
    id: 1,
    subject: "Synthetic procedure",
    content: "Keep full text.\nSecond line — Unicode.",
    archived: 0,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-02-01T00:00:00Z",
    memory_type: "procedure",
    account_id: 2,
    agent_login_id: 3,
    scope: "domain",
    scope_ref: "example.test",
    source_action: "synthetic",
    source_task_id: null,
    supersedes_id: null,
    confidence: "0.90",
    expires_at: null,
  };
  const r = {
    ...s,
    source_status: "active",
    secret_review_hold: false,
    mapped_account_id: 2,
    destination_proposal: workspace,
    destination_workspace_name: "synthetic",
    mapping_evidence: "authoritative_domain_account",
    proposed_project_ref: "site:example.test",
    existing_full_copy_target_ids: [],
    content_sha256: hash(s.content),
  };
  const m = {
    organization_name: "synthetic",
    active_clear: 1,
    active_secret_holds: 0,
    source_active_qualified: 1,
    records: [r],
    approved_routes: [
      {
        account_id: 2,
        workspace_id: workspace,
        workspace_name: "synthetic",
        project_ref: r.proposed_project_ref,
      },
    ],
  };
  return { s, r, m, records: () => prepare(m, [s]) };
}
function server({ uncertain = false, denied = false } = {}) {
  const data = [];
  let calls = 0;
  const client = {
    portability: {
      export: async () => {
        if (denied) throw Error("403");
        return {
          organization_name: "synthetic",
          memories: data.map((x) => ({
            ...x,
            ref: x.id,
            metadata: x.metadata_,
          })),
        };
      },
      import: async (bundle) => {
        calls++;
        const item = structuredClone(bundle.memories[0]);
        data.push({
          ...item,
          id: "22222222-2222-4222-a222-222222222222",
          workspace_id: item.workspace_ref,
          status: "active",
          metadata_: {
            ...item.metadata,
            imported_from: {
              organization: bundle.organization_name,
              memory_ref: item.ref,
            },
          },
        });
        if (uncertain) throw Error("lost response");
        return {
          memories_created: 1,
          memories_skipped: 0,
          workspaces_created: 0,
        };
      },
    },
    memories: { get: async (id) => data.find((x) => x.id === id) },
  };
  return { client, data, calls: () => calls };
}
test("full text, type, original provenance and active validity survive conversion", () => {
  const f = fixture(),
    r = f.records()[0];
  assert.equal(r.item.content, f.s.content);
  assert.equal(r.item.memory_type, "procedure");
  assert.equal(r.item.valid_from, f.s.created_at);
  assert.equal(r.item.metadata.capture_source_trust, "untrusted");
  assert.equal(r.item.metadata.tenhost.source_status, "active");
  assert.equal(r.item.metadata.tenhost.source_confidence, "0.90");
  assert.deepEqual(f.records(), f.records());
});
for (const [name, mutate] of Object.entries({
  archive: (f) => (f.r.archived = 1),
  held: (f) => (f.r.secret_review_hold = true),
  unmapped: (f) => (f.r.mapped_account_id = null),
  workspace: (f) =>
    (f.r.destination_proposal = "33333333-3333-4333-a333-333333333333"),
  counts: (f) => (f.m.active_clear = 2),
  hash: (f) => (f.r.content_sha256 = "bad"),
  stale: (f) => (f.s.updated_at = "2026-03-01T00:00:00Z"),
  author: (f) => (f.s.agent_login_id = 9),
  type: (f) => delete f.r.memory_type,
  expiry: (f) => {
    f.s.expires_at = f.r.expires_at = "2027-01-01";
  },
  secret: (f) => {
    f.s.content = "password: synthetic-long-secret";
    f.r.content_sha256 = hash(f.s.content);
  },
  duplicate: (f) => {
    f.m.records.push(f.r);
    f.m.active_clear = 2;
    f.m.source_active_qualified = 2;
  },
}))
  test("fail closed: " + name, () => {
    const f = fixture();
    mutate(f);
    assert.throws(() => f.records());
  });
test("credential scanner detects typed credentials", () => {
  assert.ok(hasSecret("password: synthetic-long-secret"));
  assert.ok(hasSecret("ghp_" + "x".repeat(30)));
  assert.ok(!hasSecret("rotate credentials safely"));
});
test("single canary readback then idempotent resume", async () => {
  const f = fixture(),
    s = server(),
    cp = {};
  await run(f.records(), s.client, cp, () => {});
  assert.equal(s.calls(), 1);
  assert.equal(cp.rollback_ids.length, 1);
  await run(f.records(), s.client, cp, () => {});
  assert.equal(s.calls(), 1);
  s.data[0].content = "changed";
  await assert.rejects(run(f.records(), s.client, cp, () => {}));
});
test("uncertain committed write reconciles without retry or rollback ownership", async () => {
  const f = fixture(),
    s = server({ uncertain: true }),
    cp = {};
  await assert.rejects(run(f.records(), s.client, cp, () => {}));
  assert.equal(Object.values(cp.entries)[0].state, "pending");
  await run(f.records(), s.client, cp, () => {});
  assert.equal(s.calls(), 1);
  assert.deepEqual(cp.rollback_ids, []);
});
test("uncertain absent write stops rather than recreates", async () => {
  const f = fixture(),
    s = server(),
    cp = { entries: { [f.records()[0].item.ref]: { state: "pending" } } };
  await assert.rejects(
    run(f.records(), s.client, cp, () => {}),
    /Uncertain/,
  );
  assert.equal(s.calls(), 0);
});
test("unauthorized export prevents import", async () => {
  const s = server({ denied: true });
  await assert.rejects(run(fixture().records(), s.client, {}, () => {}));
  assert.equal(s.calls(), 0);
});
test("changed source version stops without overwriting curated record", async () => {
  const s = server();
  s.data.push({
    id: "other",
    metadata_: { tenhost: { source_id: 1, version_hash: "old" } },
  });
  await assert.rejects(
    run(fixture().records(), s.client, {}, () => {}),
    /Changed/,
  );
  assert.equal(s.calls(), 0);
});
test("existing curated copy excluded from rollback", async () => {
  const f = fixture(),
    s = server();
  f.r.existing_full_copy_target_ids = ["22222222-2222-4222-a222-222222222222"];
  s.data.push({
    id: f.r.existing_full_copy_target_ids[0],
    content: f.s.content,
    workspace_id: workspace,
    status: "active",
    metadata_: {},
  });
  const cp = {};
  await run(f.records(), s.client, cp, () => {});
  assert.equal(s.calls(), 0);
  assert.deepEqual(cp.rollback_ids, []);
});
test("wrong existing-copy workspace fails closed", async () => {
  const f = fixture(),
    s = server();
  f.r.existing_full_copy_target_ids = ["22222222-2222-4222-a222-222222222222"];
  s.data.push({
    id: f.r.existing_full_copy_target_ids[0],
    content: f.s.content,
    workspace_id: "wrong",
    status: "active",
    metadata_: {},
  });
  await assert.rejects(run(f.records(), s.client, {}, () => {}));
  assert.equal(s.calls(), 0);
});
test("batch bounds and changed checkpoint reject before network", async () => {
  for (const limit of [0, 11, -1, 1.5])
    await assert.rejects(run(fixture().records(), {}, {}, () => {}, { limit }));
  await assert.rejects(
    run(fixture().records(), {}, { digest: "wrong" }, () => {}),
  );
});
test("429 honors Retry-After without retry", async () => {
  let wait = 0,
    calls = 0;
  const fetch = guardedFetch(
    async () => {
      calls++;
      return new Response("", { status: 429, headers: { "Retry-After": "7" } });
    },
    async (ms) => (wait = ms),
  );
  await fetch("http://unused");
  assert.equal(wait, 7000);
  assert.equal(calls, 1);
});
test("checkpoint mode0600 and unsafe targets rejected", () => {
  const dir = mkdtempSync(join(tmpdir(), "albert-synthetic-"));
  const p = join(dir, "checkpoint");
  protectedJSON(p, { entries: {} });
  assert.equal(statSync(p).mode & 0o777, 0o600);
  const unsafe = join(dir, "unsafe");
  writeFileSync(unsafe, "{}", { mode: 0o644 });
  assert.throws(() => protectedJSON(unsafe, {}));
  const link = join(dir, "link");
  symlinkSync(p, link);
  assert.throws(() => protectedJSON(link, {}));
});

test("real SDK uses only export, import, read endpoints", async () => {
  const { AlbertClient } = await import("../dist/esm/client.js");
  const f = fixture(),
    s = server(),
    seen = [];
  const client = new AlbertClient({
    baseUrl: "http://127.0.0.1:9999",
    retries: 0,
    fetch: async (url, options) => {
      const path = new URL(url).pathname;
      seen.push([options.method, path]);
      let result;
      if (path === "/v1/export") result = await s.client.portability.export();
      else if (path === "/v1/import")
        result = await s.client.portability.import(
          JSON.parse(options.body).bundle,
        );
      else if (path.startsWith("/v1/memories/"))
        result = await s.client.memories.get(path.split("/").pop());
      else throw Error("unauthorized endpoint");
      return new Response(JSON.stringify(result), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    },
  });
  await run(f.records(), client, {}, () => {});
  assert.equal(seen.filter((x) => x[0] === "POST").length, 1);
  assert.ok(seen.every((x) => x[0] !== "DELETE" && x[0] !== "PATCH"));
});
test("CLI dry run needs no token, makes no network request and emits no source text", async () => {
  const { spawnSync } = await import("node:child_process");
  const f = fixture(),
    dir = mkdtempSync(join(tmpdir(), "albert-dry-"));
  const m = join(dir, "manifest"),
    s = join(dir, "source");
  protectedJSON(m, f.m);
  protectedJSON(s, [f.s]);
  const result = spawnSync(
    process.execPath,
    ["tools/tenhost-import.mjs", "--manifest", m, "--sources", s],
    {
      cwd: new URL("..", import.meta.url),
      encoding: "utf8",
      env: { PATH: process.env.PATH, ALBERT_API_URL: "http://127.0.0.1:1" },
    },
  );
  assert.equal(result.status, 0);
  assert.equal(JSON.parse(result.stdout).mode, "dry-run");
  assert.ok(!result.stdout.includes(f.s.subject));
});
test("wrong organization and malformed rollback manifest cannot write", async () => {
  const f = fixture(),
    s = server();
  s.client.portability.export = async () => ({
    organization_name: "other",
    memories: [],
  });
  await assert.rejects(run(f.records(), s.client, {}, () => {}));
  assert.equal(s.calls(), 0);
  await assert.rejects(
    run(f.records(), {}, { rollback_ids: ["unowned"] }, () => {}),
  );
});
test("readback preserves all provenance despite JSON key order", async () => {
  const f = fixture(),
    s = server(),
    get = s.client.memories.get;
  s.client.memories.get = async (id) => {
    const m = await get(id);
    m.metadata_.tenhost = Object.fromEntries(
      Object.entries(m.metadata_.tenhost).reverse(),
    );
    return m;
  };
  await run(f.records(), s.client, {}, () => {});
});

test("bounded batch does not start second source record", async () => {
  const f = fixture(),
    s = server();
  const records = f.records();
  records.push({
    ...records[0],
    source_id: 2,
    item: { ...records[0].item, ref: "33333333-3333-4333-a333-333333333333" },
  });
  const cp = {};
  await run(records, s.client, cp, () => {}, { limit: 1 });
  assert.equal(s.calls(), 1);
  assert.equal(Object.keys(cp.entries).length, 1);
});
test("unauthorized import leaves pending state and never retries", async () => {
  const f = fixture(),
    s = server(),
    cp = {};
  let writes = 0;
  s.client.portability.import = async () => {
    writes++;
    throw Error("403");
  };
  await assert.rejects(run(f.records(), s.client, cp, () => {}));
  assert.equal(writes, 1);
  assert.equal(Object.values(cp.entries)[0].state, "pending");
  assert.deepEqual(cp.rollback_ids, []);
});
test("inactive or provenance-corrupt readback cannot verify", async () => {
  for (const mutate of [
    (m) => (m.status = "archived"),
    (m) => (m.metadata_.tenhost.source_author_id = 999),
  ]) {
    const f = fixture(),
      s = server(),
      cp = {},
      get = s.client.memories.get;
    s.client.memories.get = async (id) => {
      const m = await get(id);
      mutate(m);
      return m;
    };
    await assert.rejects(run(f.records(), s.client, cp, () => {}));
    assert.deepEqual(cp.rollback_ids, []);
  }
});
