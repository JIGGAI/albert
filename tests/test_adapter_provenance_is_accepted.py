"""What an adapter sends as provenance, the server accepts.

The Claude Code adapter reports the branch of the directory it runs in. The
server refuses VCS state without the VCS type, so a hook that ran inside a
Git checkout was rejected with 422 on every call: no recall, no capture.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from uuid import uuid4

import pytest

from albert.claude_adapter import ClaudeAdapter
from albert.openclaw_adapter import OpenClawAdapter
from albert.provenance import normalize_provenance
from albert.schemas import CaptureProvenance


def _git_checkout(path: Path) -> None:
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    (path / "README").write_text("x")
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    subprocess.run(["git", "-C", str(path), "add", "README"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-q", "-m", "init"], check=True, env=env)


def _accepted(provenance: dict) -> dict:
    return normalize_provenance(
        CaptureProvenance(**provenance), organization_id=uuid4(), allow_absolute_path=False
    )


def test_claude_hook_in_a_git_checkout_names_its_vcs(tmp_path: Path) -> None:
    _git_checkout(tmp_path)
    event = {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": str(tmp_path)}

    provenance = ClaudeAdapter._provenance(event, "UserPromptSubmit")

    assert provenance["vcs"] == "git"
    assert provenance["branch"] == "main"
    assert _accepted(provenance)["branch"] == "main"


def test_claude_hook_outside_a_checkout_has_no_vcs_state(tmp_path: Path) -> None:
    event = {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": str(tmp_path)}

    provenance = ClaudeAdapter._provenance(event, "UserPromptSubmit")

    assert provenance["vcs"] == "none"
    assert provenance["branch"] is None
    _accepted(provenance)


@pytest.mark.parametrize("branch_ref", ["main", None])
def test_openclaw_branch_comes_with_its_vcs(branch_ref: str | None) -> None:
    event = {"session_key": "agent:main", "agent_id": "main", "branch_ref": branch_ref}

    provenance = OpenClawAdapter._provenance(event, "before_prompt_build")

    assert provenance["vcs"] == ("git" if branch_ref else None)
    assert _accepted(provenance).get("branch") == branch_ref
