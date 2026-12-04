"""No network, real invitations, or user-home writes in bootstrap tests."""

import os
import subprocess
from pathlib import Path

import httpx
import pytest

from albert.capture_installer import InstallError
from albert.codex_lifecycle import connect_codex
from tests.test_capture_installer import cloud_contract
from tests.test_codex_lifecycle import CodexRunner, _paths

SCRIPT = Path(__file__).parents[1] / "scripts/setup-codex.sh"


def mock_command(folder, name, body):
    path = folder / name
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(0o755)


@pytest.mark.parametrize(
    "code,message",
    [(6, "DNS"), (5, "Proxy DNS"), (60, "TLS"), (7, "connectivity"), (28, "connectivity")],
)
def test_network_failure_never_bootstraps(tmp_path, code, message):
    result = bootstrap(tmp_path, curl_code=code)
    assert result.returncode != 0
    assert message in result.stderr
    assert not (tmp_path / "home/.local").exists()
    assert "secret" not in result.stdout + result.stderr


def bootstrap(
    tmp_path,
    *,
    curl_code=0,
    os_name="Darwin",
    arch="arm64",
    version="0.167.0",
    mac="13.0",
    consent="n",
    tools=False,
):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    mock_command(bin_dir, "uname", f'if [ "$1" = -s ]; then echo {os_name}; else echo {arch}; fi')
    mock_command(bin_dir, "sw_vers", f"echo {mac}")
    mock_command(bin_dir, "codex", f"echo codex-cli {version}")
    mock_command(bin_dir, "curl", f"echo secret >&2; exit {curl_code}")
    mock_command(bin_dir, "df", "echo 'disk 9999999 0 9999999 0% /'")
    mock_command(bin_dir, "stat", "echo 700")
    if tools:
        for name in ("python", "python3", "pipx", "uv"):
            mock_command(bin_dir, name, "echo should-not-run >&2; exit 99")
    return subprocess.run(
        ["/bin/bash", str(SCRIPT)],
        input=consent + "\n",
        text=True,
        capture_output=True,
        env={**os.environ, "HOME": str(home), "PATH": f"{bin_dir}:/usr/bin:/bin"},
        timeout=10,
    )


def test_checksum_failure_never_executes_download(tmp_path):
    result = bootstrap(tmp_path, consent="y")
    assert result.returncode != 0
    assert "integrity mismatch" in result.stderr
    root = tmp_path / "home/.local/share/albert-codex-setup"
    assert not (root / "lock").exists()
    assert not list(root.glob("runtime-*"))


@pytest.mark.parametrize("tools", [True, False])
def test_denied_consent_ignores_system_python_and_pipx(tmp_path, tools):
    result = bootstrap(tmp_path, tools=tools)
    assert result.returncode != 0
    assert "Cancelled" in result.stderr
    assert "should-not-run" not in result.stderr
    assert not (tmp_path / "home/.local").exists()


@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({"os_name": "Linux"}, "macOS only"),
        ({"arch": "i386"}, "architecture"),
        ({"version": "0.165.0"}, "Codex >="),
        ({"mac": "12.7"}, "macOS 13"),
    ],
)
def test_unsupported_host(tmp_path, kwargs, message):
    result = bootstrap(tmp_path, **kwargs)
    assert result.returncode != 0
    assert message in result.stderr
    assert not (tmp_path / "home/.local").exists()


@pytest.mark.parametrize("status", [200, 410])
def test_validation_before_consent_and_no_redemption(tmp_path, status):
    link, manifest, trust = cloud_contract(family="codex")
    methods = []
    confirmed = []

    def handler(request):
        methods.append(request.method)
        assert request.method == "GET"
        return httpx.Response(status, json=manifest)

    def deny():
        confirmed.append(True)
        raise InstallError("cancelled")

    with pytest.raises(InstallError):
        connect_codex(
            link_url=link,
            paths=_paths(tmp_path),
            runner=CodexRunner(),
            trust=trust,
            package_version="0.4.8",
            before_redeem=deny,
            http=httpx.Client(transport=httpx.MockTransport(handler)),
        )
    assert methods == ["GET"]
    assert confirmed == ([True] if status == 200 else [])
    assert not _paths(tmp_path).root.exists()


def test_guided_preflight_preserves_configuration(tmp_path, monkeypatch):
    import albert.codex_lifecycle as lifecycle

    paths = _paths(tmp_path)
    paths.hooks_config.parent.mkdir()
    original = '{"unrelated": true, "hooks": {}}'
    paths.hooks_config.write_text(original)
    monkeypatch.setattr(lifecycle, "_run", CodexRunner())
    lifecycle.guided_preflight(paths)
    lifecycle.guided_preflight(paths)
    assert paths.hooks_config.read_text() == original
    assert not paths.root.exists()
