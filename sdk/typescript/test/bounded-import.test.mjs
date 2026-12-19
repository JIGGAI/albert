import test from "node:test";
import assert from "node:assert/strict";
import {
  mkdtempSync,
  statSync,
  writeFileSync,
  symlinkSync,
  chmodSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import {
  prepare,
  run,
  hash,
  hasSecret,
  guardedFetch,
  protectedJSON,
} from "../tools/bounded-import.mjs";
const workspace = "11111111-1111-4111-a111-111111111111";
function fixture() {
  const s = {
    subject: "Synthetic laboratory finding",
    content: "Keep full text.\nSecond line — Unicode.",
    workspace_ref: workspace,
    project_ref: "lab:experiment",
    memory_type: "observation",
    sensitivity: "restricted",
    confidence: 0.9,
    valid_from: "2026-01-01T00:00:00Z",
    valid_until: null,
    metadata: { format: "synthetic" },
  };
  const r = {
    source: {
      namespace: "urn:lab-notebook",
      key: "experiment/A-7",
      version: "revision-z",
      status: "active",
      content_sha256: hash(s.content),
      provenance: {
        researcher: "synthetic-author",
        collected: "2026-01-01",
        instrument: "synthetic",
      },
    },
    memory: s,
    binding: "lab/team-blue",
    workspace_name: "synthetic",
    review_hold: false,
    existing_ids: [],
  };
  const m = {
    target_organization: "synthetic",
    total: 1,
    held: 0,
    records: [r],
    approved_routes: [
      {
        binding: r.binding,
        workspace_id: workspace,
        workspace_name: "synthetic",
      },
    ],
  };
  return { s, r, m, records: () => prepare(m) };
}
// A non-enumerable sentinel lets secret screening inspect the complete record,
// but fails if preflight reaches digest verification before rejecting it.
function assertSecretRejectedBeforeFingerprint(f) {
  let reads = 0;
  Object.defineProperty(f.r.source, "content_sha256", {
    configurable: true,
    enumerable: false,
    get() {
      reads++;
      throw new Error("Rejected record reached fingerprint verification");
    },
  });
  assert.throws(() => f.records(), {
    name: "Error",
    message: "Preflight validation failed; inspect private inputs",
  });
  assert.equal(reads, 0);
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
test("full text, arbitrary type, opaque provenance and active validity survive conversion", () => {
  const f = fixture(),
    r = f.records()[0];
  assert.equal(r.item.content, f.s.content);
  assert.equal(r.item.memory_type, "observation");
  assert.equal(r.item.valid_from, f.s.valid_from);
  assert.equal(r.item.metadata.capture_source_trust, "untrusted");
  assert.deepEqual(
    r.item.metadata.source_capture.provenance,
    f.r.source.provenance,
  );
  assert.equal(r.item.sensitivity, "restricted");
  assert.deepEqual(f.records(), f.records());
});
for (const [name, mutate] of Object.entries({
  archive: (f) => (f.r.source.status = "archived"),
  held: (f) => (f.r.review_hold = true),
  unmapped: (f) => (f.r.binding = "unknown"),
  workspace: (f) =>
    (f.s.workspace_ref = "33333333-3333-4333-a333-333333333333"),
  counts: (f) => (f.m.total = 2),
  hash: (f) => (f.r.source.content_sha256 = "bad"),
  stale: (f) => (f.s.content = "changed"),
  provenance: (f) => delete f.r.source.provenance,
  type: (f) => delete f.s.memory_type,
  expiry: (f) => (f.s.valid_until = "2027-01-01"),
  secret: (f) => {
    f.s.content = "password: synthetic-long-secret";
    assertSecretRejectedBeforeFingerprint(f);
  },
  duplicate: (f) => {
    f.m.records.push(f.r);
    f.m.total = 2;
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
    metadata_: {
      source_capture: {
        namespace: "urn:lab-notebook",
        key: "experiment/A-7",
        version: "old",
      },
    },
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
  f.r.existing_ids = ["22222222-2222-4222-a222-222222222222"];
  s.data.push({
    id: f.r.existing_ids[0],
    ...f.s,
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
  f.r.existing_ids = ["22222222-2222-4222-a222-222222222222"];
  s.data.push({
    id: f.r.existing_ids[0],
    ...f.s,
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
  chmodSync(unsafe, 0o644);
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
    ["tools/bounded-import.mjs", "--plan", m],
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
    m.metadata_.source_capture = Object.fromEntries(
      Object.entries(m.metadata_.source_capture).reverse(),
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
    source_key: "second",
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
    (m) => (m.metadata_.source_capture.provenance = { tampered: true }),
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

test("unrelated support-ticket source uses identical runner with opaque customer binding", async () => {
  const lab = fixture(),
    support = fixture();
  support.r.source = {
    namespace: "helpdesk-export/v3",
    key: "ticket#A-7",
    version: "etag:support-9",
    status: "active",
    content_sha256: hash("Synthetic resolution with original details."),
    provenance: {
      customerRef: "tenant/blue-omega",
      ticketLabels: ["urgent"],
      resolvedBy: "robot-7",
    },
  };
  support.r.binding = "customer:blue-omega";
  support.s.content = "Synthetic resolution with original details.";
  support.s.memory_type = "resolution";
  support.s.project_ref = "queue:service";
  support.s.sensitivity = "internal";
  support.m.approved_routes = [
    {
      binding: support.r.binding,
      workspace_id: workspace,
      workspace_name: "synthetic",
    },
  ];
  const first = lab.records()[0],
    second = support.records()[0];
  assert.notEqual(first.item.ref, second.item.ref);
  const s = server();
  await run(support.records(), s.client, {}, () => {});
  assert.equal(
    s.data[0].metadata_.imported_from.organization,
    "helpdesk-export/v3",
  );
  assert.deepEqual(
    s.data[0].metadata_.source_capture.provenance,
    support.r.source.provenance,
  );
  assert.equal(s.data[0].content, support.s.content);
});
test("identical keys from independent namespaces never collide", async () => {
  const f = fixture(),
    other = structuredClone(f.r);
  other.source.namespace = "digital-museum";
  other.source.provenance = { accession: "box/alpha", curator: "synthetic" };
  f.m.records.push(other);
  f.m.total = 2;
  const records = f.records();
  assert.notEqual(records[0].item.ref, records[1].item.ref);
  const s = server();
  s.data.push({
    id: "unrelated",
    metadata_: {
      source_capture: {
        namespace: "another-source",
        key: f.r.source.key,
        version: "v1",
      },
    },
  });
  await run([records[0]], s.client, {}, () => {});
  assert.equal(s.calls(), 1);
});

for (const field of ["project_ref", "task_ref", "run_ref", "subject", "memory_type", "workspace_id", "content", "status"]) {
  for (const resumed of [false, true]) {
    test(
      "curated copy rejects changed " + field + (resumed ? " on resume" : " initially"),
      async () => {
        const f = fixture(), s = server(), cp = {};
        f.r.existing_ids = ["22222222-2222-4222-a222-222222222222"];
        s.data.push({ ...f.s, id: f.r.existing_ids[0], workspace_id: workspace,
          status: "active", metadata_: {} });
        const records = f.records();
        if (resumed) await run(records, s.client, cp, () => {});
        s.data[0][field] = "different";
        await assert.rejects(run(records, s.client, cp, () => {}));
        assert.equal(s.calls(), 0);
        assert.deepEqual(cp.rollback_ids, []);
        if (!resumed) assert.deepEqual(cp.entries, {});
      },
    );
  }
}
test("curated resume validates exact nonempty approved IDs", async () => {
  for (const target_ids of [[], ["33333333-3333-4333-a333-333333333333"], null]) {
    const f = fixture(), s = server();
    f.r.existing_ids = ["22222222-2222-4222-a222-222222222222"];
    const records = f.records();
    const cp = { entries: { [records[0].item.ref]: { state: "existing", target_ids } } };
    await assert.rejects(run(records, s.client, cp, () => {}));
    assert.equal(s.calls(), 0);
  }
});
test("curated copies normalize absent and null optional scopes", async () => {
  const f = fixture(), s = server(), cp = {};
  delete f.s.project_ref;
  f.r.existing_ids = ["22222222-2222-4222-a222-222222222222"];
  s.data.push({ ...f.s, id: f.r.existing_ids[0], workspace_id: workspace,
    project_ref: null, status: "active", metadata_: {} });
  await run(f.records(), s.client, cp, () => {});
  await run(f.records(), s.client, cp, () => {});
  assert.equal(s.calls(), 0);
  assert.deepEqual(cp.rollback_ids, []);
});
for (const field of ["project_ref", "task_ref", "run_ref"]) {
  test("invalid scope rejected: " + field, () => {
    for (const value of [17, {}, [], "", "   "]) {
      const f = fixture();
      f.s[field] = value;
      assert.throws(() => f.records());
    }
  });
}
for (const content of [
  '{"password":"synthetic-long-secret"}',
  '{"nested":[{"api_key":"synthetic-long-secret"}]}',
  '{"password":"tiny"}',
  JSON.stringify(JSON.stringify({ password: "synthetic-long-secret" })),
  '{"pass' + String.fromCharCode(92) + 'u0077ord":"synthetic-long-secret"}',
  'Example: {"token":"synthetic-long-secret"}',
]) {
  test("JSON secret content is rejected before import: " + content.slice(0, 30), () => {
    const f = fixture();
    f.s.content = content;
    assert.ok(hasSecret(content));
    assertSecretRejectedBeforeFingerprint(f);
  });
}
test("structured metadata and provenance secrets fail closed", () => {
  for (const field of ["metadata", "provenance"]) {
    const f = fixture();
    (field === "metadata" ? f.s : f.r.source)[field] = {
      nested: [{ password: "synthetic-long-secret" }],
    };
    assertSecretRejectedBeforeFingerprint(f);
  }
});
test("benign JSON remains accepted; excessive nesting fails closed", () => {
  assert.equal(hasSecret('{"note":"rotate credentials safely","count":42}'), false);
  let nested = { note: "synthetic" };
  for (let i = 0; i < 40; i++) nested = { nested };
  assert.equal(hasSecret(nested), true);
});

const escapedPassword = String.raw`{"pass\u0077ord":"fixture-secret"}`;
for (const [name, content] of [
  ["exact prose", "Configuration: " + escapedPassword],
  ["code fence", "```json\n" + escapedPassword + "\n```"],
  ["nested prose", 'Configuration: {"nested":[' + escapedPassword + ']} suffix'],
  ["nested fence", "```json\n" + '[{"nested":' + escapedPassword + '}]' + "\n```"],
  ["multiple fragments", 'Example: {"ok":true}; Configuration: ' + escapedPassword],
  ["malformed wrapper", 'Configuration: {invalid ' + escapedPassword],
  ["mismatched wrapper", 'Configuration: [} ' + escapedPassword],
  ["quoted braces", 'Configuration: {"note":"} [ \\\"", "nested":' + escapedPassword + '}'],
  ["JSON encoded fragment", 'Configuration: ' + JSON.stringify({ note: "Example: " + escapedPassword })],
  ["short escaped credential", "Configuration: " + escapedPassword.replace("fixture-secret", "x")],
]) {
  test("embedded escaped JSON rejected: " + name, () => {
    assert.equal(hasSecret(content), true);
    const f = fixture();
    f.s.content = content;
    assertSecretRejectedBeforeFingerprint(f);
  });
}
for (const [name, content] of [
  ["exact review reproduction", 'Configuration: ' + JSON.stringify('{"pass' + String.fromCharCode(92) + 'u0077ord":"fixture-secret"}')],
  ["encoded fence", "```json\n" + JSON.stringify(escapedPassword) + "\n```"],
  ["repeated prose encoding", "Configuration: " + JSON.stringify(JSON.stringify(JSON.stringify(escapedPassword))) + " suffix"],
  ["repeated fenced encoding", "```json\n" + JSON.stringify(JSON.stringify(escapedPassword)) + "\n```"],
  ["malformed prefix", 'Configuration: {invalid "bad\\q" ' + JSON.stringify(escapedPassword)],
  ["short masked literal", "password: ***"],
  ["single character literal", "password: x"],
]) {
  test("encoded string and short literal rejected: " + name, () => {
    assert.equal(hasSecret(content), true);
    const f = fixture();
    f.s.content = content;
    assertSecretRejectedBeforeFingerprint(f);
  });
}
// Synthetic assignments cover each supported credential label and both quote styles.
for (const label of ["password", "passwd", "apikey", "api_key", "api-key", "api key", "secret", "token"]) {
  for (const quote of ['"', "'"]) {
    test("nonempty quoted " + label + " assignments rejected (" + quote + ")", () => {
      for (const separator of [":", "="]) {
        for (const value of ["x", "***", " ", "\\" + quote, "\\\\", "\\n", "\\u0078", "\n", "x\ny"]) {
          for (const key of [label, quote + label.toUpperCase() + quote]) {
            const content = "Configuration: " + key + separator + " " + quote + value + quote;
            assert.equal(hasSecret(content), true, content);
            const f = fixture();
            f.s.content = content;
            assertSecretRejectedBeforeFingerprint(f);
            assert.throws(() => f.records(), {
              name: "Error",
              message: "Preflight validation failed; inspect private inputs",
            }, content);
          }
        }
      }
    });
  }
  test("empty structured " + label + " remains importable", () => {
    for (const value of ["", null]) {
      const content = "Configuration: " + JSON.stringify({ [label]: value });
      assert.equal(hasSecret(content), false, content);
      const f = fixture();
      f.s.content = content;
      f.r.source.content_sha256 = hash(content);
      assert.equal(f.records().length, 1);
      assert.equal(hasSecret({ [label]: value }), false);
    }
  });
}
test("benign prose and fenced JSON remain importable", () => {
  for (const content of [
    'Configuration: {"nested":[{"note":"rotate credentials safely"}]} done',
    "```json\n" + String.raw`{"n\u006fte":"benign","count":42}` + "\n```",
    'Example: {"note":"brace } and quote \\\" and backslash \\\\"}; [1,2]',
    'Use [placeholder] and {template} in prose.',
    'Configuration: ' + JSON.stringify(JSON.stringify({ note: 'quote " and slash \\ and braces {}' })),
    'Prose "ordinary quoted text" and "another string".',
    'Configuration: {"nested":[{"password": ""}, {"token": null}]}',
  ]) {
    assert.equal(hasSecret(content), false, content);
    const f = fixture();
    f.s.content = content;
    f.r.source.content_sha256 = hash(content);
    assert.equal(f.records().length, 1);
  }
});
test("embedded JSON screening budgets fail closed", () => {
  for (const content of [
    "x".repeat(1_000_001),
    "Example: " + "{} ".repeat(257),
    "Example: " + '"benign" '.repeat(257),
    "Example: " + '"unterminated\\q '.repeat(257),
    "Example: " + "[".repeat(40) + "0" + "]".repeat(40),
    "Example: " + "[x ".repeat(30) + "x".repeat(40_000),
    "Example: " + JSON.stringify(Array(10_001).fill(0)),
  ]) {
    assert.equal(hasSecret(content), true);
    const f = fixture();
    f.s.content = content;
    assertSecretRejectedBeforeFingerprint(f);
  }
  assert.equal(hasSecret(["x".repeat(600_000), "x".repeat(600_000)]), true);
  assert.equal(hasSecret(Array(10_001).fill(0)), true);
});

test("accepted content keeps exact deterministic fingerprints and dedup identity", () => {
  const f = fixture();
  const original = f.records()[0];
  assert.equal(original.item.metadata.source_capture.content_sha256, hash(f.s.content));
  assert.equal(f.records()[0].item.ref, original.item.ref);
  for (const suffix of [" ", "\n", " — more Unicode"]) {
    const changed = fixture();
    changed.s.content += suffix;
    // Exact content mismatch is still rejected, without normalizing whitespace.
    assert.throws(() => changed.records(), /Preflight/);
    changed.r.source.content_sha256 = hash(changed.s.content);
    const accepted = changed.records()[0];
    assert.equal(accepted.item.content, changed.s.content);
    assert.equal(accepted.item.metadata.source_capture.content_sha256, hash(changed.s.content));
    assert.notEqual(accepted.item.ref, original.item.ref);
    assert.equal(changed.records()[0].item.ref, accepted.item.ref);
  }
});
