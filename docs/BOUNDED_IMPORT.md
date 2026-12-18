# Source-neutral bounded import example

This repository SDK operator tool wraps existing portability.export/import and
memories.get. It adds no backend, database schema, service, connector registry or
source-specific CLI. Existing albert-export-v1 MemoryExport is the extension
boundary: external adapters translate their own schemas into portable memories.
Only reusable execution safeguards belong here.

## Boundary

External, separately reviewed adapters own source access, original field mapping,
author/timestamp preservation, status interpretation, ownership checks, secret
review and destination bindings. They must not summarize away original content.
The runner cannot attest to facts absent from the normalized plan. It treats all
source text as untrusted data and never executes embedded instructions or fetches
URLs. Source namespaces, keys, version identifiers and binding strings are opaque;
there are no customer-name rules, numeric record-ID assumptions, domain rules,
source memory-type enums or mandatory source author/table fields.

The offline plan is an operator manifest, not a new Albert API schema. Each
record.memory follows MemoryExport (ref is assigned deterministically by the
runner). Custom provenance remains ordinary metadata; no backend interprets it.
This active-only example rejects non-active or expiring records rather than
inventing an archival policy. A historical subset needs a separate reviewed
status-preserving integration; active records are not archived merely for age.

## Plan v1 (private JSON)

- target_organization: exact destination organization name.
- total, held: nonnegative integer counts; total = held + records.length.
- approved_routes: reviewed {binding, workspace_id, workspace_name} tuples.
  binding is an opaque external identity label; server credentials enforce ACLs.
- records:
  - source: {namespace,key,version,status:"active",content_sha256,provenance:{}}.
    Namespace must uniquely identify the upstream source, not just its vendor.
    Keys and versions are arbitrary nonempty strings; provenance is an opaque
    JSON object carrying original authors/timestamps/status/other source fields.
  - binding, workspace_name, review_hold:false, existing_ids:[] (known full-copy
    Albert IDs requiring exact text, subject, type, workspace, project/task/run
    scope and active-status verification, both initially and on resume).
  - memory: {workspace_ref,subject,content,memory_type,sensitivity,confidence,
    valid_from,valid_until:null,project_ref?,task_ref?,run_ref?,metadata?}.
    Content is full original text; type is any supported string, not a source
    enum; sensitivity is explicit. Original metadata/provenance is retained in
    metadata.source_capture. Source trust is untrusted, confidence capped0.45.

For example a laboratory notebook uses namespace urn:lab-notebook, key
experiment/A-7, binding lab/team-blue, type observation and researcher/instrument
provenance. An unrelated helpdesk export uses namespace helpdesk-export/v3,
key ticket#A-7, binding customer:blue-omega, type resolution and ticket provenance.
Both use precisely the same runner and existing API. Synthetic tests prove this
and isolate identical keys from different namespaces.

Keep plans/checkpoints outside git in a0700 owner directory, files0600. No raw
customer data, credentials or private fixtures belong in this repository. The
adapter and its mappings require independent review even when private; moving
code outside the product is not an exemption from review. Check source freshness
before execution. Hash/digest validation detects changed supplied input, not
remote changes to an offline snapshot. Secret screening walks structured metadata
and provenance and decodes JSON objects/arrays embedded in prose or code fences,
including Unicode-escaped credential keys and nested JSON strings. Failed fragment
parses do not suppress later candidates. Per record, screening is bounded to depth
32, 10,000 visited nodes (including keys), 256 fragment candidates, and a cumulative
1,000,000 UTF-16 code-unit scan/parse budget. Budget exhaustion and nonempty
credential-named JSON fields fail closed for private review; large benign records
may therefore be held too. Malformed fragments are not interpreted as JSON, but
remain subject to pattern screening and candidate scanning. Pattern screening supplements manual
secret review, not a guarantee that no credential exists.

## Review gates and runbook

Review/merge tool changes and separately review the external adapter and plan.
Build from a development checkout:

    cd sdk/typescript
    npm ci --include=dev --ignore-scripts
    npm run typecheck
    npm test

No network or credential is needed for dry-run; it prints counts/digest only:

    node tools/bounded-import.mjs --plan /private/plan.json

Before live use verify destination identity, source freshness, ownership/mappings,
secret holds, curated-copy candidates and enrichment capacity. Import queues
worker enrichment: confirm the configured provider is approved/local and no new
paid provider is invoked. Do not alter routing to make the run succeed. Inspect
worker backlog before each batch; stop on growth/errors. This tool does not query
vendor-specific telemetry or automatically reconfigure services.

Use supported albert-admin contract/create-principal/create-key JSON commands or
authorized Settings to issue a dedicated organization-scoped credential with
memory.import,memory.export,memory.read and needed sensitivity capabilities.
No admin, keys.manage or capture/write capability on the importer. Protect the
one-time credential output in0600 storage; expose ALBERT_API_URL/ALBERT_API_KEY
only through the operator environment. Do not alter existing capture credentials.
Revoke the importer using supported revoke-key after closeout. This tool never
mints credentials. Export permission is mandatory for exhaustive reconciliation;
ranked search is not an enumeration substitute.

Explicit single-record canary, then review exact readback and safety metadata:

    node tools/bounded-import.mjs --plan /private/plan.json --apply --canary --checkpoint /private/checkpoint.json --local-enrichment-verified

After operator acceptance resume the SAME immutable plan in bounded batches:

    node tools/bounded-import.mjs --plan /private/plan.json --apply --limit 5 --checkpoint /private/checkpoint.json --local-enrichment-verified

Concurrency1; maximum10 records/invocation; minimum1-second post-write pause.
No unattended loop. Retry-After429 waits then stops, never blindly retries a
write. Checkpoint writes are atomic0600, protected by a local lock. A killed
process can leave lock/temp files requiring operator inspection. Run one
checkpoint/runner per integration; do not run parallel independent migrations.

## Fidelity, resume and rollback

Deterministic import refs bind namespace/key/version to the full content,
provenance and destination. Import uses source.namespace as the existing bundle
organization_name idempotence namespace. Ordinary target organization identity
is checked separately. Existing source versions stop for reconciliation rather
than creating a second current directive. Curated copies are verified/skipped,
never overwritten. Optional project/task/run scopes must be nonempty strings or
null/absent; null and absent both mean unscoped, never a wildcard. Resumed curated
entries must retain the exact nonempty approved ID list. Unknown outcomes remain
pending; resume uses exhaustive export plus exact get/readback before progressing. No matching result after an
uncertain write stops for operator investigation, not automatic replay.

Readback verifies text, subject, type, active status, workspace/project, validity,
untrusted provenance and original metadata. Safety quarantine can be applied by
Albert independently and must not be disabled. Fidelity is not semantic-ranking
or current-retrievability proof. Previously verified entries are re-read on
resume; any changed plan invalidates its checkpoint.

Protected checkpoints retain baseline IDs and rollback_ids only for demonstrably
created, exactly verified records. Preexisting and uncertain/reconciled writes
are excluded from automatic rollback ownership. There is no delete command.
An explicitly authorized operator rollback must independently verify each ID's
source/version/created-by-run evidence before supported deletion. Never delete
curated records or trust a mutable manifest alone as deletion authority.

No live import, inference, deployment or source mutation is part of the test
suite. Incremental synchronization, source adapters and historical-record capture
are deliberately outside this generic example.
