# Native agent setup links on a self-hosted Albert

A self-hosted Albert issues the same signed, single-use setup links as Albert
Cloud, so Codex, Claude Code and OpenClaw connect with the same command either
way:

| Agent | Connect | Check |
| --- | --- | --- |
| Codex | `albert-codex-lifecycle connect` | `albert-codex-lifecycle doctor --smoke` |
| Claude Code | `albert-claude-lifecycle connect` | `albert-claude-lifecycle doctor --smoke` |
| OpenClaw | `albert-capture connect` | `albert-capture doctor --smoke` |

## Before the first link

- `ALBERT_API_KEY_PEPPER` must be set (not the development default). Albert
  derives its manifest signing key from it, so every Albert process of the
  deployment signs with the same key and no new secret is stored. Rotating the
  pepper rotates the key, and (as before) invalidates every API key and open link.
- `ALBERT_PUBLIC_BASE_URL` must be what the agents' computers reach: an HTTPS
  URL, or plain HTTP to a private-network host such as a Tailscale address
  (`http://100.x.y.z:8080`), a MagicDNS name (`http://arthur:8080`,
  `http://arthur.tailnet-name.ts.net:8080`), or an RFC 1918 address. Albert
  refuses to issue a native link for a public plain-HTTP address. Tailscale
  encrypts tailnet traffic; on an ordinary LAN prefer HTTPS (for example
  `tailscale serve`).

## Connect a computer

1. In the console, open **Settings → Connect an agent**. Choose the agent, name
   the computer, choose the workspace, and create the link. The default
   capabilities are `capture.write` and `memory.read`.
2. On that computer, run the three commands the console shows: install the
   albert-memory release the server runs (the client and server versions must
   match exactly), `connect`, then `doctor --smoke`. Paste the link at the hidden
   prompt; automation may use `--link-stdin` or `--link-fd`.
3. Repeat with a new link for each computer. Every redemption creates its own
   agent principal and key (named `<agent> (<computer>)`), so each computer is
   revoked on its own under **Settings → API keys**.

Links are single-use and expire within an hour. A native link cannot be redeemed
through the plain `/onboard/{token}/redeem` route, and a plain connection link
cannot be redeemed through the native routes, so existing v1 consumers (Albert
Cloud's **Connect external Albert**, MCP and REST clients) are unchanged.

## What `connect` checks

The setup link carries the server's Ed25519 public key (`?issuer_key=`). The
client accepts the manifest only if it is signed by exactly that key, declares
`identity.issuer = "albert-self-hosted"`, names this agent family and this
computer's albert-memory release, and binds the redemption, compensation and
REST endpoints to the link's own origin. A Cloud link (with `adapter_context`)
is still verified only against the Cloud keys shipped in the wheel, so a
self-hosted server can never pass as Cloud.

The link is the secret that mints the credential, so pinning the key in it adds
tamper detection for the manifest fetch without trusting anything a link holder
could not already do. Keep the link private and short-lived, as before.

## Failure and recovery

- If the install or smoke test fails after redemption, the previous
  installation is restored and the new credential is revoked through a signed
  compensation receipt (valid ten minutes). The link stays used; create a new
  one to retry.
- If `connect` is killed outright between redemption and commit, its receipt
  stays in a private file next to the install root
  (`.<root>-connect-pending.json`, mode `0600`). The next `connect` revokes that
  credential before redeeming anything new. If the receipt has expired, it names
  the credential so you can revoke it in the console.
- Expired, reused, revoked and tampered links, links signed by another key, and
  version mismatches fail before any configuration changes.
