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
[ "$status" -ne 0 ] || { echo "::error::Bootstrap unexpectedly succeeded without an invitation"; exit 1; }
runtime="$work/home/.local/share/albert-codex-setup/development-$digest"
[ -f "$runtime/.albert-prepared" ] || {
 while IFS= read -r line; do printf '::error::%s\n' "$line"; done < "$work/result.log"
 exit 1
}
NO_COLOR=1 TERM=dumb "$runtime/bin/albert-codex-lifecycle" connect --help > "$work/help.txt"
grep -q -- --guided "$work/help.txt" || { echo "::error::Prepared CLI help does not expose plain guided option"; exit 1; }
[ ! -e "$work/home/.codex/albert/credentials.json" ] || { echo "::error::Unexpected credential file"; exit 1; }
[ ! -e "$work/home/.codex/hooks.json" ] || { echo "::error::Unexpected hook configuration"; exit 1; }
echo 'Native managed runtime prepared; invitation EOF failed safely without credentials/hooks.'
