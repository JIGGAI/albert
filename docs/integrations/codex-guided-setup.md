# Guided Codex setup (development feature)

## User entrypoint

From an operator-provided, reviewed Albert source checkout containing this feature:

```bash
bash scripts/setup-codex.sh
```

Requires macOS 13+ (Apple Silicon arm64 or Intel x86_64), Codex CLI >=0.166.0,
a normal writable user home and 2 GiB free disk. Codex 0.167.0 is the verified
hook target; newer versions retain the standard lifecycle warning. This is a
terminal bootstrap, not a signed/notarized Mac application. Do not pipe a remote
script into a shell. Obtain the source archive from your operator and verify its
reviewed revision before running. No Git, Python, pipx or Homebrew is needed to
execute the downloaded and extracted source archive.

The bootstrap checks platform, Codex, disk, destination and HTTPS connectivity
before asking permission. It installs a checksum-pinned Astral uv binary, uses
uv-managed Python 3.12, and installs the exact source-declared Albert version
from PyPI into a private environment. It does not touch system Python, shell
startup files or global package installations. Existing pipx/Python/uv are not
required or modified: the isolated path is deliberately identical either way.

After preparation it runs the STANDARD command:

```bash
albert-codex-lifecycle connect --guided
```

The bootstrap invokes its absolute runtime path; it does not add it to PATH.
Already-installed customers can use the command directly. The hidden setup-link
prompt comes only after prerequisite preparation. GET manifest validation checks
signature, expiry, package and target without redeeming the invitation; a second
explicit consent precedes redemption. Invalid/expired links or denied consent do
not consume an invitation. Runtime preparation happens before validation because
the signed verifier needs the package; no unverified shell implementation of the
signed protocol is used. An invitation may expire during downloads: request a
new one after preparation if necessary.

Standard connect retains private credential storage, atomic config merge, smoke
test, compensation and interrupted-connect recovery. Review hooks using Codex
normal trust UI. Never bypass hook trust. Keep the runtime directory: installed
hook wrappers reference its interpreter. Reruns reuse the versioned environment,
not a system package. Rerunning a consumed link fails safely; use doctor to check
a successful connection, or obtain a separate replacement invitation.

## Recovery and redacted diagnostics

- DNS failure (curl 6) means name resolution failed; proxy DNS (5) is distinct.
  Check network/VPN/DNS or approved proxy configuration in your normal Terminal.
  Do not assume a missing package or pipx caused a network error.
- TLS failures (35/60/77) require approved CA/proxy configuration from your
  administrator. Never disable certificate verification.
- Connection refusal/timeouts/offline/firewall errors are reported as connectivity
  errors with a numeric curl code; the installer cannot establish the root cause.
- In a Codex sandbox, request the normal network/terminal permission approval, or
  run this reviewed command yourself in Terminal. Do not bypass sandbox controls.
- HTTP responses prove transport reachability, not package availability. Download
  and package installation failures stop before any invitation is requested.
- Package dependency output is suppressed and temporary logs deleted, because
  proxy URLs can contain credentials. Share only the sanitized stage/error code,
  platform, and Codex version; never links, credentials, environment dumps or raw
  network logs. Avoid shell tracing.
- Offline fresh installation is not supported. Ask an operator for approved
  connectivity; this bootstrap does not silently use unverified local artifacts.
- Concurrent bootstrap uses an empty lock directory under
  ~/.local/share/albert-codex-setup. After an interrupted process, verify it is no
  longer running before removing only that empty lock. Incomplete environments
  are refused; rename the incomplete versioned directory for inspection, then
  rerun. Do not remove a working runtime referenced by hooks.

## Operator release checklist

The existing PyPI GitHub OIDC publication and signed setup-manifest contract are
reused. No Cloud/backend protocol change is required. Publish a new package
version containing --guided via the normal reviewed release workflow BEFORE
distributing this source bootstrap. Current source version 0.4.6 may already be
published without this option: the bootstrap detects that case and stops without
requesting an invitation. Do not overwrite a released version. Version bumping
continues through scripts/bump-package-version.py and publish-package.yml.

uv 0.13.13 archive SHA-256 pins were obtained from Astral GitHub release asset
digests (aarch64-apple-darwin and x86_64-apple-darwin). Review both upstream asset
digests when updating pins. uv supplies managed Python and verifies its managed
downloads; Albert packages use the existing PyPI/TLS distribution trust model.
The shell bootstrap does not claim independent DSSE verification of every Python
dependency. Maintained uv avoids a custom Python downloader or compulsory
Homebrew; see https://docs.astral.sh/uv/concepts/python-versions/.

### Pre-publication clean-Mac acceptance

Build a wheel from the reviewed commit using the normal Python build tooling.
Record its SHA-256 in your trusted build/review handoff. Transfer that wheel and
reviewed source archive to the Mac. Do not trust a hash obtained only from the
same untrusted download as the wheel. Then explicitly opt into development mode:

```bash
bash scripts/setup-codex.sh --development-wheel /absolute/albert_memory-0.4.6-py3-none-any.whl REVIEWED_64_HEX_SHA256
```

Replace the filename/version and digest with the reviewed artifact. This mode is
announced before consent. It copies then verifies the exact wheel bytes installed,
uses a separate digest-keyed development runtime, and still requires the guided
CLI and normal signed invitation/package validation. It never silently falls back
from the published package or bypasses the production release gate. Dependencies
still require approved network access. No wheel is trusted solely because it is
local. Keep the development runtime while any test hooks reference it.

All inherited UV_* settings are removed (including explicit UV_CONFIG_FILE,
mirrors, constraints and named indexes); only installer-owned settings are set.
Standard HTTP_PROXY/HTTPS_PROXY/NO_PROXY and SSL_CERT_FILE/SSL_CERT_DIR survive for
approved proxy/CA configuration. They are never printed. curl ignores .curlrc.

### Reproducible built-wheel regression run

From a development environment with project dependencies, pytest and build installed,
run the following from the repository root. A fresh temporary target avoids stale
installed distribution metadata without modifying the development environment:

```bash
builddir=$(mktemp -d /tmp/albert-guided-review.XXXXXX)
.venv/bin/python -m build --wheel --outdir "$builddir/dist"
.venv/bin/python -m pip install --no-deps --target "$builddir/package" "$builddir"/dist/*.whl
PYTHONPATH="$builddir/package" .venv/bin/python -m pytest -o addopts= \
  tests/test_codex_bootstrap_flow.py tests/test_codex_setup.py \
  tests/test_codex_lifecycle.py tests/test_capture_installer.py \
  tests/test_claude_lifecycle.py tests/test_codex_adapter.py -q
bash -n scripts/setup-codex.sh
```

This exact six-file built-wheel command passed **81 tests** on Linux (including
10 new full shell-flow cases). The earlier three-file command covered 48 tests,
not the broader 71-test suite that also included Claude lifecycle and Codex adapter.

The shell-flow tests use actual hashing and tar extraction of a fake uv binary,
replacing pins only in a temporary copy of the script. Both architecture branches,
hostile inherited uv configuration, approved proxy/CA preservation, runtime reuse,
failed-install retry, interrupted lock/incomplete-runtime recovery, unsupported
published package rejection and verified/tampered development wheels are covered.
No network, real invitations or real user homes are used in these tests.

### CI and publication handoff

The main CI workflow now includes standard macos-15 (arm64) and macos-15-intel
runners. It runs the six regression files and scripts/test-codex-bootstrap-macos.sh,
which downloads verified uv, prepares managed Python and the freshly built wheel
in a temporary home, then stops at invitation EOF. Codex version detection is
stubbed; no real invitation, credentials, hooks or customer home are used. The
existing publish-package.yml requires successful main CI, so these jobs participate
in the publication gate. Native CI must actually pass; adding jobs is not proof.
Standard hosted runners are free for public repositories; do not substitute paid
larger runners without approval.

Release through the existing workflow, not manual PyPI upload. For this delivery,
the user owns every PR merge: automation must leave PRs open, never enable
auto-merge, never push main, and never publish before the user merges and explicitly
requests the release step.
1. Integrate the feature commits into current main through a reviewed PR; do not
   publish from this older feature branch or overwrite an existing PyPI version.
2. Choose the next unpublished package version. Run the existing
   publish-package.yml workflow from main with that version to prepare its version
   bump PR, or use scripts/bump-package-version.py in a reviewed preparation PR.
3. Merge the version PR, require green main CI (including both macOS jobs), then
   run publish-package.yml again from main with the matching version. Its release
   job uses the pypi environment and OIDC trusted publishing and creates an immutable
   tag plus GitHub release. This external publication needs explicit authorization.
4. Distribute the source archive from that reviewed release; its pyproject version
   selects the matching published package. No Apple signing account is needed for
   this terminal installer. GUI/pkg signing is a separate future product decision.

Before customer rollout, run real clean-Mac acceptance on BOTH architectures:
missing Python/pipx, approved proxy/CA, denied consent, download interruption,
expired invitation, fresh connect, rerun, existing hooks, doctor and uninstall.
Linux mock tests are not evidence of macOS execution. Existing release workflows
have no Apple signing/notarization job. A future GUI/pkg requires an Apple
Developer account, Developer ID Application/Installer certificates, notarization
credentials, macOS build runners and signed-artifact distribution/revocation
policy. No signed artifact is generated by this feature.
