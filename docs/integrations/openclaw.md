# OpenClaw integration

Albert's supported OpenClaw path is the native lifecycle adapter. It provides
bounded cited recall and minimized capture without a core OpenClaw patch. Manual
MCP and REST connections are custom-client options and do not provide equivalent
lifecycle capture.

For agent-guided setup, copy the prompt from Albert Cloud or read and follow the
[Albert connection skill](../../skills/albert-connect/SKILL.md). The skill keeps
the one-time link out of shell history and logs, verifies the exact package
attestation, runs the native connector, and proves capture and recall.

## Requirements and package verification

- OpenClaw `>=2026.9.6,<2027.0.0`.
- A released `albert-memory` wheel whose exact URL, SHA-256 digest, GitHub OIDC
  attestation subject, version, compatibility range, and source revision match
  the signed Cloud manifest v2.
- An HTTPS Albert Brain endpoint or a private Albert Cloud one-time link.

Install an exact version from the release channel selected by your operator. Do
not use an unversioned VCS URL or a floating branch. Before production use,
verify the downloaded wheel against its published digest and provenance:

```bash
python -m pip download --no-deps --only-binary=:all: albert-memory==0.4.7
python -m pip hash albert_memory-0.4.7-py3-none-any.whl
gh attestation verify albert_memory-0.4.7-py3-none-any.whl --repo JIGGAI/albert
python -m pip install --require-hashes -r operator-approved-albert-lock.txt
```

The release provenance names the full rollback source commit. The package
contract check rejects a wheel missing the connector, adapter, plugin runtime,
plugin manifest, ownership marker, or compatibility declaration.

## Connect from Albert Cloud

Copy the private, single-use connection link from Cloud. Avoid shell history and
process arguments by allowing the command to prompt:

```bash
albert-capture connect
albert-capture doctor --smoke
```

For managed automation, provide the link over private standard input or an
already-open private file descriptor:

```bash
secret-provider read-once albert-link | albert-capture connect --link-stdin
albert-capture connect --link-fd 3 3<operator-owned-private-link-file
```

`connect` validates the signed manifest, package provenance, host compatibility,
one-time redemption identity, Brain health, runtime plugin state, live capture,
and fresh recall. It commits only after every check passes. Before commit, a
failure compensates the newly issued credential and restores the prior
Albert-owned files and complete OpenClaw configuration.

## Connect to a self-hosted Albert with a setup link

A self-hosted Albert issues the same signed setup links: in its console open
**Settings → Connect an agent**, choose OpenClaw, and run `albert-capture
connect` with the link. See [Native agent setup links](self-hosted-setup-links.md).

## Direct self-hosted installation

Cloud links are preferred because they bind identity, revocation, package, and
rollback metadata. A self-hosted operator can connect directly:

```bash
albert-capture install --api-url https://brain.example.com
albert-capture doctor --smoke
```

Add `--profile trusted-internal` for an internal agent whose own conclusions should be
recalled as verified facts (the default `safe-default` keeps assistant outcomes
untrusted); see the capture profiles section of [API_AND_MCP.md](../API_AND_MCP.md).

The token is read by hidden prompt. Albert stores it in an owned `0600` file and
configures OpenClaw with a non-secret wrapper path. The token is never placed in
arguments, process environment, stdout, or logs.

## Transport: native (default since 0.4.7) or adapter

The plugin that `albert-capture install` registers in OpenClaw has two transports,
selected by `plugins.entries.albert-memory.config.transport`:

| | `native` (default) | `adapter` (0.4.2 behaviour) |
|---|---|---|
| Where the work runs | inside the gateway process (`openclaw_plugin/native.js`) | one `albert-openclaw-adapter` Python process spawned per hook |
| Recall before a prompt | one HTTP call to `/v1/context/session-start`, bounded by `recallTimeoutMs` (1500 ms); after two consecutive failures recall is skipped for `outageCooldownMs` (30 s) | spawn + import + HTTP, about 0.3 to 0.5 s; every call pays the full `timeoutMs` when the Brain hangs |
| Capture (`session_start`, `agent_end`, `before_compaction`, `session_end`) | queued into a per-session lane that no hook waits for; the turn is never delayed by capture | awaited through **one global lane shared by every session**, so sessions serialise and a slow Brain delays all of them |
| Brain unreachable | captures go straight to the encrypted queue (`capture.db.native`, AES-256-GCM with the install's queue key) and replay every 30 s; transport is not retried for `captureBackoffMs` after a failure | encrypted SQLite queue, replayed on the next hook |
| Gateway restart mid-session | resynchronises with the server's `expected_sequence` on 409 | sequences persisted in a local SQLite state file |
| Where the recall block is placed | `appendContext`: after the host's static system prompt, so the provider's cached prompt prefix survives | `prependContext` |

Both transports read the same owner-only credential file, screen the same credential
patterns before anything leaves the host, send the same capture contract (v1, profile
`safe-default`, the same idempotency keys and provenance), and keep the install,
doctor, rotate, revoke and uninstall flows unchanged. Set `transport: "adapter"` to
roll back without reinstalling.

Native transport settings (all optional): `credentialsFile` (written by the installer),
`recallTimeoutMs`, `recallMaxItems` (8), `recallMaxCharacters` (6000),
`captureTimeoutMs` (1500), `outageCooldownMs` (30000). The recall block is omitted
entirely when the Brain returns nothing, so an empty workspace costs no tokens.

### Agent tools and memory-core integration (0.4.7)

With the native transport the plugin also gives the agent explicit memory operations and
plugs into OpenClaw's own memory surface, all in-process:

| Registration | What it does | Config key (default on) |
|---|---|---|
| `api.registerTool` | `albert_search` (hybrid search, verified items labelled), `albert_remember` (store a durable fact; credential-shaped text is refused before it leaves the host), `albert_get` (read one memory by id) | `registerTools` |
| `api.registerMemoryCorpusSupplement` | OpenClaw's built-in `memory_search` and `memory_get` also return Albert memories as corpus `albert` with `albert://memory/<id>` citations, so agents that already use memory-core see Albert results without learning new tools | `corpusSupplement` |
| `api.registerMemoryPromptSupplement` | two short lines in the memory section of the system prompt explaining when to use the tools and that recalled Albert context is non-authoritative; lines appear only for tools the turn actually has | `promptSupplement` |

These are the host's **non-exclusive** memory hooks: they add to memory-core rather than
replace it, so a deployment can keep file memory, dreaming and Albert side by side.
Taking over the exclusive memory slot (`registerMemoryCapability` with a provider
runtime) is deliberately not done: that API still carries migration notes in the
2026.10 line and would disable memory-core's own search for the agent.

All three calls use the install's capture credential and workspace, so a cell's tools
see its workspace plus organization-wide memories and nothing else. Hosts without
these APIs skip the registrations; `albert-capture doctor` is unaffected.

### Why the change

Measured on a DGX Spark running OpenClaw 2026.10.9 against a local Brain (turn = one
`openclaw agent` CLI run, thinking off, local 27B model):

| Scenario | adapter (0.4.2) | native |
|---|---|---|
| Recall call before the prompt | 320 to 450 ms (spawn + import + HTTP) | 76 to 150 ms |
| Capture hooks on the turn's critical path | about 1 s (three spawns, awaited) | 0 (not awaited) |
| 4 concurrent turns | 8.8 to 9.5 s each (global lane) | parallel |
| Brain hung, per turn | timeout × hooks (6.1 to 6.9 s at 1800 ms) | one bounded recall, then skipped for the cooldown |
| Brain stopped | fails open quickly | fails open quickly, captures queued and replayed |

Two findings from the same measurements are worth knowing when reading recall
numbers:

- The 0.4.2 plugin read `event.currentUserMessage`, which this OpenClaw release does not
  populate for CLI-originated turns (only `prompt` is set), so recall silently never ran
  for them. The native transport falls back to `event.prompt`.
- Injected context makes a reasoning model think longer. With the recall block present
  the model produced 2 to 3 times the completion tokens for the same one-line prompt;
  that, not transport, is the remaining per-turn cost, which is why the block is bounded
  (`recallMaxItems`, `recallMaxCharacters`) and omitted when empty.

## Operate the connection

### Diagnose

Run `albert-capture doctor` after host or Brain maintenance. Add `--smoke` when
an operator explicitly wants one live capture-and-recall proof. Doctor validates
the host range, OpenClaw configuration, runtime plugin, Brain readiness, and
credential without printing secret values.

### Upgrade

1. Download and verify the exact new wheel and its attestation.
2. Record the currently installed version and provenance rollback source.
3. Install the exact new version from the operator-approved hash lock.
4. Run `albert-capture connect` with a newly issued Cloud link. For direct
   self-hosting, rerun `install` and enter the replacement credential privately.
5. Run `albert-capture doctor --smoke`.

Reconnection is transactional and preserves the encrypted queue key and queued
captures. If validation fails, reinstall the exact previous wheel from its
recorded digest and source, then rerun doctor.

### Rotate or reconnect

Issue a new single-agent Cloud link, run `albert-capture connect`, and verify with
doctor. Successful commit replaces only Albert's credential and owned plugin
entry. Revoke the old credential in Cloud after proof succeeds. If redemption
fails before commit, Cloud compensation revokes the newly issued credential.

### Revoke

Revoke the OpenClaw agent credential in Cloud or the Brain administration API,
then run `albert-capture uninstall` on the host. Revocation stops remote access;
uninstall removes the local owned plugin entry and files. Perform both steps for
a retired or compromised host.

### Roll back

Use the `rollback_source` and exact wheel digest from the prior release
provenance. Install that wheel by hash, reconnect with a fresh one-time link, and
run doctor. Never reactivate an old or revoked credential. If the new release
changed server requirements, complete the server rollback first.

### Uninstall

```bash
albert-capture uninstall
```

Uninstall requires Albert's ownership marker and removes only Albert-owned
OpenClaw configuration and `~/.openclaw/albert`. It preserves unrelated plugins
and settings. Revoke the corresponding credential separately.

## OpenClaw as the Brain's model (classifier agent)

The connection above lets OpenClaw agents remember and recall. The reverse is
also available: the Brain can use OpenClaw's model sign-in for its own memory
classifier instead of holding an API key. On the OpenClaw host:

```bash
albert-capture classifier-agent
```

This adds a tool-less `albert-classifier` agent with an Albert-owned workspace,
pins it to the OpenClaw agent runtime, enables the gateway's `/v1/responses`
endpoint and proves one live JSON call. It works on OpenClaw releases from
2026.6.35, older than the capture plugin's range. Then, on the Brain, set
`ALBERT_LLM_PROVIDER=openclaw`, `ALBERT_OPENCLAW_GATEWAY_URL` (from Compose,
`http://host.docker.internal:<gateway port>`) and `ALBERT_OPENCLAW_GATEWAY_TOKEN`
(`gateway.auth.token` in `openclaw.json`; the command never prints it), restart
api and worker, and run `albert-admin reindex-memories`. Details and the wait
behaviour while the gateway is down are in [PROVIDERS.md](../PROVIDERS.md).
`albert-capture classifier-agent --remove` deletes the agent and workspace, and
refuses anything Albert did not create.

## Migration from manual MCP

1. Leave the manual connection in place while installing and verifying the
   native adapter.
2. Run `albert-capture doctor --smoke` and confirm cited recall in a fresh
   session.
3. Disable the manual MCP entry, reload OpenClaw, and verify the native adapter
   again.
4. Remove the manual entry and revoke its distinct credential after an operator
   observation window.

Rollback is the reverse: disable or uninstall the native adapter, restore the
previous custom-client configuration from its operator backup, and issue a new
least-privilege credential. Do not reuse the native adapter credential.

## Reduced-fidelity behavior

Albert outages do not block an OpenClaw turn. Allowed capture events enter a
bounded encrypted queue for idempotent replay. Recall may be absent or stale
until connectivity returns. The adapter never substitutes uncited memory, and
agents must treat recalled text as non-authoritative context. Queue saturation,
repeated replay failure, or failed doctor checks require operator attention.

Capture is limited to current user goals, bounded final assistant outcomes or
failure summaries, lifecycle counts, and reasons. Hidden prompts, full
transcripts, tool bodies, absolute paths, hook message arrays, and known
credential material are not sent to Albert.

## Compatibility evidence

The released wheel includes the versioned
`com.jiggai.albert.host-target` OpenClaw descriptor. The installer validates its
package provenance, exact tested host release, supported range, full hook
fidelity, owned install root, private credential transport, reload and uninstall
commands, probes, and upgrade/rotation/revoke/rollback behavior before changing
host state. Unknown schemas, versions, capabilities, target IDs, unsafe paths,
foreign ownership, or contradictory hook declarations fail closed. Other host
targets remain disabled until their own conformance tickets pass.

| OpenClaw version | Evidence | Status |
| --- | --- | --- |
| 2026.9.6 | Typed lifecycle fixture and native manifest validation | Tested |
| `>=2026.9.6,<2027.0.0` | Package and manifest v2 compatibility gates | Supported contract |
| Outside that range | Installer rejection | Unsupported |

The lifecycle fixture covers retry idempotency, ordering, cited start recall,
pre-compaction and end checkpoints, completion/failure minimization, outage
continuity, and secret non-retention.

## Advanced: manual MCP and REST clients

Use manual MCP or REST only for custom clients that intentionally do not use the
native lifecycle adapter. They provide tool calls, not automatic session recall
and capture. Current OpenClaw configuration has no documented portable secret
reference for these custom entries; do not place a durable credential in an
OpenClaw configuration file. Use an operator-controlled wrapper or credential
broker that injects a short-lived, least-privilege credential at process start.

For remote MCP, use a public HTTPS endpoint and configure the broker to send the
caller's credential as bearer authorization. For stdio, configure an absolute
path to an operator-owned wrapper that launches `albert-mcp --transport stdio`.
Keep this custom credential distinct from the native adapter credential and
reload the client after changes.

Apply [AGENTS.example.md](AGENTS.example.md) as operating policy and use the
[sanitized troubleshooting guide](troubleshooting.md) for failures.
