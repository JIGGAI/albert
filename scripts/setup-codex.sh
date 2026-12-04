#!/bin/bash
# Run from a reviewed Albert checkout, not curl | sh. No Python required.
set +x
set -eu
umask 077
fail() { printf '%s\n' "$*" >&2; exit 1; }
dev_wheel=
dev_digest=
if [ "$#" -ne 0 ]; then
 [ "$#" -eq 3 ] && [ "$1" = --development-wheel ] || fail 'Usage: setup-codex.sh [--development-wheel /absolute/package.whl REVIEWED_SHA256]. Never pass setup links.'
 dev_wheel=$2
 dev_digest=$3
 case "$dev_wheel" in /*.whl) ;; *) fail 'Development wheel must be an absolute wheel path.' ;; esac
 [[ "$dev_digest" =~ ^[a-f0-9]{64}$ ]] || fail 'Expected reviewed SHA-256 must be 64 lowercase hex characters.'
 [ -f "$dev_wheel" ] && [ ! -L "$dev_wheel" ] || fail 'Development wheel must be a regular non-symlink file.'
fi
[ "$(uname -s)" = Darwin ] || fail 'This bootstrap supports macOS only.'
case "$(uname -m)" in
 arm64) target=aarch64-apple-darwin; digest=9e859ab62a9ad9a37ad8f33bb6982fd1529f1d6cd166355b77eb30fec703a5e5 ;;
 x86_64) target=x86_64-apple-darwin; digest=3d03adbdd9f943190a6cc21042396d084f5389a2f2fdeea947616ed8f39d90f5 ;;
 *) fail 'Unsupported Mac architecture (arm64 and x86_64 only).' ;;
esac
major=$(sw_vers -productVersion | cut -d. -f1)
[ "$major" -ge 13 ] || fail 'Guided setup requires macOS 13 or later.'
for tool in curl shasum tar df awk mktemp; do
 command -v "$tool" >/dev/null || fail "Required macOS utility missing: $tool"
done
command -v codex >/dev/null || fail 'Install Codex CLI using its official instructions, then rerun in Terminal.'
version=$(codex --version 2>/dev/null) || fail 'Codex cannot run. Check Terminal permissions and PATH.'
printf '%s\n' "$version" | awk '
 /^(codex-cli |codex )?v?[0-9]+\.[0-9]+\.[0-9]+$/ {
 sub(/^(codex-cli |codex )?v?/, ""); split($0,v,".");
 if (v[1]>0 || v[2]>=166) ok=1
 } END {exit !ok}' || fail 'Codex >=0.166.0 required; unsupported version output.'
[ -n "$HOME" ] && [ "$HOME" != / ] || fail "A normal user home is required."
root="$HOME/.local/share/albert-codex-setup"
check=$root
while [ "$check" != / ]; do
 [ ! -L "$check" ] || fail 'Runtime path contains a symlink; choose a normal user home.'
 check=$(dirname "$check")
done
ancestor=$root
while [ ! -e "$ancestor" ]; do ancestor=$(dirname "$ancestor"); done
[ -d "$ancestor" ] && [ -w "$ancestor" ] || fail 'Runtime location is not writable.'
[ "$(df -Pk "$ancestor" | awk 'END {print $4}')" -ge 2097152 ] || fail 'At least 2 GiB free disk space required.'
probe() {
 code=0
 curl --disable --proto '=https' --proto-redir '=https' --silent --output /dev/null --location \
   --connect-timeout 10 --max-time 30 "$1" 2>/dev/null || code=$?
 case "$code" in
  0) ;;
  5) fail 'Proxy DNS resolution failed. Review your approved proxy configuration.' ;;
  6) fail 'DNS resolution failed. Check network/VPN/DNS in Terminal; no invitation consumed.' ;;
  35|60|77) fail 'TLS verification failed. Ask your administrator about approved CA/proxy settings; do not disable TLS.' ;;
  *) fail "HTTPS connectivity failed (curl code $code). Check offline/firewall/proxy or sandbox network permission; cause is not established." ;;
 esac
}
probe https://pypi.org/simple/albert-memory/
probe https://files.pythonhosted.org/
probe https://github.com/astral-sh/uv/releases/tag/0.13.13
probe https://release-assets.githubusercontent.com/
printf '%s\n' 'Prepare Albert for Codex:' \
 ' - Download SHA-256-pinned uv 0.13.13 (Astral); no remote installer script.' \
 ' - Use uv-managed Python 3.12 and an isolated Albert environment under:' "$root" \
 ' - Download albert-memory from PyPI; no pipx, Homebrew, sudo, or system Python changes.' \
 ' - Then validate your invitation and ask before standard connect changes Codex hooks.' \
 'Existing Codex config is preserved by the standard transactional installer.'
if [ -n "$dev_wheel" ]; then
 printf '%s\n' 'DEVELOPMENT ONLY: install your explicitly selected SHA-256-verified local wheel instead of the published Albert package.' \
 'Only proceed if this digest came from your trusted review/build process. Dependencies still come from PyPI.'
fi
printf 'Allow these downloads and user-owned runtime installation? [y/N] '
read -r consent
[ "$consent" = y ] || [ "$consent" = Y ] || fail 'Cancelled; no runtime installed or invitation consumed.'
mkdir -p "$root"
[ -O "$root" ] || fail 'Runtime directory must belong to this user.'
[ "$(stat -f %Lp "$root")" = 700 ] || fail 'Runtime directory must have mode 0700.'
mkdir "$root/lock" 2>/dev/null || fail 'Another setup is running or interrupted. Review and remove only the empty lock directory before retrying.'
stage=$(mktemp -d "$root/stage.XXXXXX")
trap 'rm -rf "$stage"; rmdir "$root/lock"' EXIT
archive="$stage/uv.tar.gz"
code=0
curl --disable --proto '=https' --proto-redir '=https' --fail --silent --location \
 --connect-timeout 10 --max-time 180 \
 "https://github.com/astral-sh/uv/releases/download/0.13.13/uv-$target.tar.gz" \
 --output "$archive" 2>/dev/null || code=$?
[ "$code" -eq 0 ] || fail "uv download failed (curl code $code); rerun after resolving connectivity."
printf '%s  %s\n' "$digest" "$archive" | shasum -a 256 -c - >/dev/null || fail 'uv integrity mismatch; nothing executed.'
tar -xzf "$archive" -C "$stage"
uv="$stage/uv-$target/uv"
# Clear ALL inherited uv settings, including explicit UV_CONFIG_FILE, named
# index credentials, Python mirrors, constraints, TLS bypass and future overrides.
# Keep standard HTTPS_PROXY/HTTP_PROXY/NO_PROXY and SSL_CERT_FILE/SSL_CERT_DIR:
# these are the supported approved corporate proxy/CA inputs; never print them.
for setting in ${!UV_@}; do unset "$setting"; done
export UV_PYTHON_INSTALL_DIR="$root/python"
export UV_CACHE_DIR="$root/cache"
export UV_PYTHON_PREFERENCE=only-managed
export UV_NO_CONFIG=1

source_dir=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
package_version=$(sed -n 's/^version = "\([0-9.]*\)"/\1/p' "$source_dir/pyproject.toml")
[ -n "$package_version" ] || fail 'Run the script from an intact reviewed Albert source checkout.'
requirement="albert-memory==$package_version"
envdir="$root/runtime-$package_version"
if [ -n "$dev_wheel" ]; then
 # Copy first, then verify the exact bytes uv will install (avoid source-file races).
 cp "$dev_wheel" "$stage/$(basename "$dev_wheel")"
 requirement="$stage/$(basename "$dev_wheel")"
 printf '%s  %s\n' "$dev_digest" "$requirement" | shasum -a 256 -c - >/dev/null || fail 'Development wheel integrity mismatch; nothing installed.'
 envdir="$root/development-$dev_digest"
fi
[ ! -L "$envdir" ] || fail "Runtime environment cannot be a symlink."
if [ ! -f "$envdir/.albert-prepared" ]; then
 [ ! -e "$envdir" ] || fail 'Incomplete runtime exists; rename it for inspection before retrying.'
 "$uv" venv --python 3.12 --managed-python "$envdir" >"$stage/install.log" 2>&1 && \
 "$uv" pip install --python "$envdir/bin/python" --index-url https://pypi.org/simple \
   "$requirement" >>"$stage/install.log" 2>&1 || {
   rm -rf "$envdir"
   fail 'Runtime preparation failed; no invitation consumed. Check package availability, approved proxy/CA, disk and network. Dependency output suppressed to protect proxy credentials.'
 }
 printf '%s\n' "$package_version" > "$envdir/.albert-prepared"
fi
[ -O "$envdir" ] && [ ! -L "$envdir/bin" ] && \
 [ -x "$envdir/bin/albert-codex-lifecycle" ] || fail "Prepared runtime ownership or executable is invalid."
# Keep the stable venv: hook wrappers reference its interpreter.
"$envdir/bin/albert-codex-lifecycle" connect --help 2>/dev/null | grep -q -- --guided || \
 fail "Published Albert package lacks guided setup. Operator: release this feature before distributing this bootstrap; no invitation consumed."
"$envdir/bin/albert-codex-lifecycle" connect --guided
