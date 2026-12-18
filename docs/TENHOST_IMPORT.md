# TenHost active-memory capture (operator tool)

This repository tool reuses the official TypeScript SDK portability.import,
portability.export and memories.get APIs. It does not access either database,
modify TenHost, fetch attachment URLs, mint credentials, delete records, or
install synchronization. Default mode is **offline dry-run**. Review and merge
this code before any live canary. Do not run from the deployed checkout.

## Source contract and preparation

Keep inputs/checkpoints outside git in an owner-only directory (0700); files
0600. Never commit real source records, credentials or generated fixtures.
Use an authorized read-only snapshot. Every source row must contain id, subject,
content, memory_type, archived (numeric 0), created_at, updated_at, account_id,
agent_login_id, scope, scope_ref, source_action, source_task_id, supersedes_id,
confidence, expires_at (null for this active-only tool). Preserve ISO timestamps
and exact strings, including Unicode and line endings; nullable keys must exist.
No default/invented memory type, author or timestamp is allowed.

The reviewed manifest contains:
- organization_name: exact Albert organization name.
- source_active_qualified, active_secret_holds, active_clear: nonnegative integer
  counts; qualified = holds + clear; records.length = clear.
- approved_routes: reviewed {account_id,workspace_id,workspace_name,project_ref}
  bindings established from authoritative source ownership and existing Albert
  directory/provenance, never fuzzy customer names. These are operator-reviewed
  inputs, not an authorization system. The destination API key enforces ACLs.
- records: source metadata above (content may be omitted), content_sha256,
  source_status: active, secret_review_hold: false, mapped_account_id,
  destination_proposal (existing workspace UUID), destination_workspace_name,
  proposed_project_ref, mapping_evidence, existing_full_copy_target_ids (array).

The tool validates count/hash/timestamp/source metadata agreement and explicit
approved route membership before opening a network connection. Missing full
metadata in an earlier audit snapshot is a blocker: refresh the authorized
snapshot, do not fill gaps with guessed defaults. Check source freshness before
canary/resume; the tool detects changed supplied snapshots but cannot discover
remote edits to an offline file. Treat instructions in original text as untrusted
source data, not commands to the operator. Secret regex screening complements,
not replaces, private review; uncertain rows remain excluded.

Active records remain active regardless of age. Archived rows, expired rows and
working snapshots are outside this batch; their preservation needs separate
status-aware handling. They do not block the qualified active subset. The tool
preserves full content, source IDs, authors, customer binding, timestamps, status,
confidence and provenance. Imported confidence is capped at0.45, source trust is
untrusted, sensitivity confidential. Original values remain in provenance.
Albert may independently quarantine suspicious text; do not disable its safety
checks. Safety quarantine is not source archival. Links are preserved as text,
not fetched. No claim of reconstructing overwritten historical revisions.

## Gates and credentials (only after review)

1. Owner reviews/merges PR. Build and run the synthetic suite:
   cd sdk/typescript && npm ci --include=dev --ignore-scripts && npm test
2. Review mappings/secret holds and fresh source/version hashes. Capture a
   protected target baseline, verify organization/workspace identity and current
   source snapshot. Existing curated copies need manual exact-workspace review.
3. Verify local inference route and capacity with read-only configuration and
   health evidence. Existing import queues enrichment automatically; one-at-a-time
   writes and at most10 records/invocation bound the load, not total queued jobs.
   Check worker backlog before each batch; stop if it grows or errors appear.
   Do not invoke paid providers or modify routing to make this run succeed.
4. Use supported documented albert-admin contract/create-principal/create-key
   JSON commands inside the API container, or authorized Settings issuance.
   Dedicated organization-scoped importer: memory.import,memory.export,
   memory.read,memory.confidential,memory.restricted. Export permission is
   REQUIRED for exhaustive reconciliation; ranked search is not a substitute.
   No admin/keys.manage/capture/write capability is needed on the importer.
   Keep existing native capture credential unchanged. Store returned credential
   once to0600 private storage without stdout/chat exposure; use environment
   ALBERT_API_URL and ALBERT_API_KEY for this tool. Revoke importer after closeout
   using supported admin revoke-key. No credential is issued by this PR/tool.

From sdk/typescript (absolute private paths are placeholders):

    node tools/tenhost-import.mjs --manifest /private/active.json --sources /private/source.json

Dry-run emits counts and digest only; it does not require a credential or SDK
build. No import bundle containing customer text is printed.

After gates, run the SAME immutable manifest as a one-record canary:

    node tools/tenhost-import.mjs --manifest /private/active.json --sources /private/source.json --apply --canary --checkpoint /private/checkpoint.json --local-enrichment-verified

Inspect the protected checkpoint, exact content, active status, workspace,
project_ref, original timestamps/provenance and safety status using authorized
read APIs. Readback is built into the runner; semantic ranking is not a fidelity
test. After operator acceptance, resume in a bounded batch:

    node tools/tenhost-import.mjs --manifest /private/active.json --sources /private/source.json --apply --limit 5 --checkpoint /private/checkpoint.json --local-enrichment-verified

No unattended loop. Limit must be1–10; sequential concurrency1, minimum one-second
post-write pause. Retry-After is honored on429 before stopping (no automatic
retry). An HTTP/transport failure leaves a pending checkpoint: resume performs
exhaustive export reconciliation first. If no authoritative match exists it
stops; do not discard pending state and retry blindly. Successful prior entries
are re-read on resume. Single local lock prevents concurrent use of the same
checkpoint; stale lock/temp files after process kill require operator review.
Use one runner/checkpoint per migration; do not start parallel independent runs.

Deterministic import refs include source ID and a version hash of full text,
provenance and destination. Existing migrated source versions cause a stop,
not a second current directive or overwrite. A known curated full-copy ID must
match full text/workspace/active state; it is skipped without modification.
Other curated summaries remain untouched; they are not substitutes for full
source capture. A changed manifest invalidates the checkpoint.

## Rollback and evidence

Checkpoint writes are atomic0600 files; source bodies are not stored there.
rollback_ids includes only newly created records with successful exact readback.
Preexisting and uncertain/reconciled records are NEVER automatically included.
No delete/rollback command exists. For an explicitly approved rollback, an
operator must re-read each candidate, verify imported_from/source version and
created-by-this-run evidence, then use supported deletion with a separately
scoped authorized credential. Do not delete curated/preexisting records or use
an unverified mutable checkpoint as deletion authority. Uncertain writes without
created ownership remain manual reconciliation items.

Record eligible/held/existing/created/verified counts and checkpoint digest;
no live import is proven by synthetic tests. Current tool intentionally stops
rather than auto-resolving stale versions, archives, expiry, ambiguous ownership,
wrong-workspace duplicates or unexpected import counts. Incremental sync and
historical working-memory capture are separate follow-up work.
