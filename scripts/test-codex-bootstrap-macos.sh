#!/bin/bash
# Native CI only: prepare real managed runtime, never supply/redeem an invitation.
set -eu
[ "$(uname -s)" = Darwin ]
wheel=$1
digest=$(shasum -a 256 "$wheel" | awk '{print $1}')
work=$(mktemp -d "$RUNNER_TEMP/albert-native.XXXXXX")
# macOS /var can be a symlink; give the installer a canonical private home.
work=$(cd "$work" && pwd -P)
mkdir "$work/home" "$work/bin"
cat > "$work/bin/codex" <<'CODEX'
#!/bin/bash
[ "$1" = --version ] || exit 1
echo 'codex-cli 0.167.0'
CODEX
chmod 700 "$work/bin/codex"
# EOF at the private invitation prompt must fail after preparing the runtime.
# No real Codex config, token, invitation or network redemption is supplied.
status=0
printf 'y\n' | HOME="$work/home" PATH="$work/bin:/usr/bin:/bin:/usr/sbin:/sbin" \
 bash scripts/setup-codex.sh --development-wheel "$wheel" "$digest" \
 > "$work/result.log" 2>&1 || status=$?
[ "$status" -ne 0 ]
runtime="$work/home/.local/share/albert-codex-setup/development-$digest"
[ -f "$runtime/.albert-prepared" ] || {
 while IFS= read -r line; do printf '::error::%s\n' "$line"; done < "$work/result.log"
 exit 1
}
"$runtime/bin/albert-codex-lifecycle" connect --help | grep -q -- --guided
[ ! -e "$work/home/.codex/albert/credentials.json" ]
[ ! -e "$work/home/.codex/hooks.json" ]
echo 'Native managed runtime prepared; invitation EOF failed safely without credentials/hooks.'
