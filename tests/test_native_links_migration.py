"""The native setup link migration upgrades, matches the models, and downgrades."""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path


def _alembic(project_root: Path, database: Path, *arguments: str) -> None:
    environment = {
        **os.environ,
        "ALBERT_DATABASE_URL": f"sqlite:///{database}",
        "ALBERT_API_KEY_PEPPER": "migration-test-pepper-longer-than-thirty-two-characters",
    }
    subprocess.run(
        [sys.executable, "-m", "alembic", *arguments],
        cwd=project_root,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )


def _columns(database: Path) -> set[str]:
    with sqlite3.connect(database) as connection:
        return {row[1] for row in connection.execute("PRAGMA table_info('connection_links')")}


def test_native_links_migration_round_trip(tmp_path: Path) -> None:
    project_root = Path(__file__).resolve().parents[1]
    database = tmp_path / "native-links-migration.sqlite3"
    # `check` compares the models with the schema, so it only holds at head.
    _alembic(project_root, database, "upgrade", "head")
    _alembic(project_root, database, "check")
    assert "adapter_family" in _columns(database)
    _alembic(project_root, database, "downgrade", "0020")
    assert "adapter_family" not in _columns(database)
