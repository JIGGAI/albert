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

Run the automated mocks on Linux or macOS:

```bash
python -m pytest tests/test_codex_setup.py tests/test_codex_lifecycle.py tests/test_capture_installer.py
bash -n scripts/setup-codex.sh
```

If a development venv has stale installed distribution metadata, build a wheel
and install it with `pip install --no-deps --target /tmp/albert-guided-package
<your-built-wheel>`, then prefix pytest with
`PYTHONPATH=/tmp/albert-guided-package`. This tests the built package and avoids
changing the existing development environment. In this checkout the venv reported
0.4.7 while source fixtures required 0.4.6; the isolated built-wheel run passed.

Before customer rollout, run real clean-Mac acceptance on BOTH architectures:
missing Python/pipx, approved proxy/CA, denied consent, download interruption,
expired invitation, fresh connect, rerun, existing hooks, doctor and uninstall.
Linux mock tests are not evidence of macOS execution. Existing release workflows
have no Apple signing/notarization job. A future GUI/pkg requires an Apple
Developer account, Developer ID Application/Installer certificates, notarization
credentials, macOS build runners and signed-artifact distribution/revocation
policy. No signed artifact is generated by this feature.
