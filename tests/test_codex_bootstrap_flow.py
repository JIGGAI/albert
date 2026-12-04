"""Real shell, hashing and extraction; only copied test-script pins use fixture hashes."""

import hashlib
import os
import subprocess
import tarfile

import pytest

from tests.test_codex_setup import SCRIPT, mock_command


@pytest.fixture(params=["arm64", "x86_64"])
def machine(tmp_path, request):
    arch = request.param
    target = "aarch64-apple-darwin" if arch == "arm64" else "x86_64-apple-darwin"
    home, bin_dir = tmp_path / "home", tmp_path / "bin"
    home.mkdir()
    bin_dir.mkdir()
    source = tmp_path / "source"
    (source / "scripts").mkdir(parents=True)
    (source / "pyproject.toml").write_text('version = "0.4.6"\n')
    mock_command(bin_dir, "uname", f'if [ "$1" = -s ]; then echo Darwin; else echo {arch}; fi')
    mock_command(bin_dir, "sw_vers", "echo 13.0")
    mock_command(bin_dir, "codex", "echo codex-cli 0.167.0")
    mock_command(bin_dir, "df", "echo 'disk 9999999 0 9999999 0% /'")
    mock_command(bin_dir, "stat", "echo 700")
    payload = tmp_path / f"uv-{target}"
    payload.mkdir()
    mock_command(
        payload,
        "uv",
        r"""
set -eu
for name in ${!UV_@}; do
 case "$name" in UV_NO_CONFIG|UV_PYTHON_INSTALL_DIR|UV_CACHE_DIR|UV_PYTHON_PREFERENCE) ;;
 *) exit 90 ;; esac
done
[ "$HTTPS_PROXY" = 'http://user:secret@approved.invalid:8080' ]
[ "$SSL_CERT_FILE" = "$HOME/approved-ca.pem" ]
echo "$1" >> "$HOME/uv-calls"
if [ "$1" = venv ]; then
 envdir="${@: -1}"
 mkdir -p "$envdir/bin"
 touch "$envdir/bin/python"
 exit 0
fi
[ "$1 $2" = 'pip install' ]
[ ! -f "$HOME/fail-install" ] || exit 42
envdir=$(dirname "$(dirname "$4")")
cat > "$envdir/bin/albert-codex-lifecycle" <<'CLI'
#!/bin/bash
if [ "$1 $2" = 'connect --help' ]; then
 [ -f "$HOME/old-package" ] || echo --guided
 exit 0
fi
[ "$1 $2" = 'connect --guided' ] || exit 88
echo connected >> "$HOME/connect-calls"
CLI
chmod 700 "$envdir/bin/albert-codex-lifecycle"
""",
    )
    archive = tmp_path / "uv.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(payload, arcname=payload.name)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    script = source / "scripts/setup-codex.sh"
    text = SCRIPT.read_text()
    for pin in (
        "9e859ab62a9ad9a37ad8f33bb6982fd1529f1d6cd166355b77eb30fec703a5e5",
        "3d03adbdd9f943190a6cc21042396d084f5389a2f2fdeea947616ed8f39d90f5",
    ):
        text = text.replace(pin, digest)
    script.write_text(text)
    mock_command(
        bin_dir,
        "curl",
        f"""
while [ "$#" -gt 0 ]; do
 if [ "$1" = --output ]; then
  shift
  [ "$1" = /dev/null ] || cp '{archive}' "$1"
 fi
 shift
done
""",
    )
    env = {
        **os.environ,
        "HOME": str(home),
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "UV_CONFIG_FILE": str(tmp_path / "hostile.toml"),
        "UV_INSECURE_HOST": "*",
        "UV_CONSTRAINT": "hostile.txt",
        "UV_INDEX_EVIL_PASSWORD": "secret",
        "UV_PYTHON": "/evil/python",
        "UV_PYTHON_INSTALL_MIRROR": "http://evil.invalid",
        "UV_FUTURE_OVERRIDE": "hostile",
        "HTTPS_PROXY": "http://user:secret@approved.invalid:8080",
        "SSL_CERT_FILE": str(home / "approved-ca.pem"),
    }
    (tmp_path / "hostile.toml").write_text('allow-insecure-host = ["*"]\n')

    def run(*args):
        result = subprocess.run(
            ["/bin/bash", str(script), *args],
            input="y\n",
            text=True,
            capture_output=True,
            env=env,
            timeout=15,
        )
        assert "secret" not in result.stdout + result.stderr
        return result

    return home, run, tmp_path


def test_success_and_runtime_reuse_with_hostile_environment(machine):
    home, run, _ = machine
    assert run().returncode == 0
    assert run().returncode == 0
    assert (home / "uv-calls").read_text().splitlines() == ["venv", "pip"]
    assert (home / "connect-calls").read_text().splitlines() == ["connected", "connected"]


def test_failed_install_can_retry(machine):
    home, run, _ = machine
    (home / "fail-install").touch()
    assert run().returncode != 0
    assert not (home / "connect-calls").exists()
    (home / "fail-install").unlink()
    assert run().returncode == 0


def test_interrupted_lock_and_incomplete_environment(machine):
    home, run, _ = machine
    root = home / ".local/share/albert-codex-setup"
    (root / "lock").mkdir(parents=True)
    assert "interrupted" in run().stderr
    (root / "lock").rmdir()
    incomplete = root / "runtime-0.4.6"
    incomplete.mkdir()
    assert "Incomplete runtime" in run().stderr
    incomplete.rename(root / "inspected-incomplete")
    assert run().returncode == 0


def test_published_package_without_guided_is_refused(machine):
    home, run, _ = machine
    (home / "old-package").touch()
    result = run()
    assert result.returncode != 0
    assert "lacks guided" in result.stderr
    assert not (home / "connect-calls").exists()


def test_verified_development_wheel_and_tampering(machine):
    home, run, tmp_path = machine
    wheel = tmp_path / "albert_memory-0.4.6-py3-none-any.whl"
    wheel.write_bytes(b"mock-reviewed-wheel")
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    result = run("--development-wheel", str(wheel), digest)
    assert result.returncode == 0
    assert "DEVELOPMENT ONLY" in result.stdout
    root = home / ".local/share/albert-codex-setup"
    assert (root / f"development-{digest}/.albert-prepared").exists()
    assert not (root / "runtime-0.4.6").exists()
    wheel.write_bytes(b"tampered")
    result = run("--development-wheel", str(wheel), digest)
    assert result.returncode != 0
    assert "wheel integrity mismatch" in result.stderr
    assert (home / "connect-calls").read_text().splitlines() == ["connected"]
