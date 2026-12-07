"""Migration 0022 folds same-name entities of different types into one."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from uuid import uuid4


def _alembic(project_root: Path, database: Path, *arguments: str) -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "alembic", *arguments],
        cwd=project_root,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "ALBERT_DATABASE_URL": f"sqlite:///{database}",
            "ALBERT_API_KEY_PEPPER": "migration-test-pepper-longer-than-thirty-two-characters",
        },
    )
    assert completed.returncode == 0, completed.stderr[-2000:]


def _entity(org: str, ws: str | None, name: str, kind: str, created: str) -> tuple:
    return (uuid4().hex, org, ws, name.casefold(), name, kind, "", 0.7, "{}", created, created)


def _edge(org: str, ws: str | None, source: str, target: str, relation: str, created: str) -> tuple:
    return (uuid4().hex, org, ws, source, target, relation, "internal", None, 0.7, created, None,
            "{}", created, created)


def test_same_name_entities_are_merged_and_edges_follow(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    database = tmp_path / "entities.sqlite3"
    _alembic(root, database, "upgrade", "0021")

    org, ws, other_ws = uuid4().hex, uuid4().hex, uuid4().hex
    albert_concept = _entity(org, ws, "Albert", "concept", "2026-01-01 00:00:00")
    albert_product = _entity(org, ws, "Albert", "product", "2026-01-02 00:00:00")
    albert_person = _entity(org, ws, "Albert", "person", "2026-01-03 00:00:00")
    postgres = _entity(org, ws, "PostgreSQL", "database", "2026-01-01 00:00:00")
    # Same name in another workspace and organization-wide: separate scopes, kept apart.
    albert_elsewhere = _entity(org, other_ws, "Albert", "system", "2026-01-01 00:00:00")
    albert_shared = _entity(org, None, "Albert", "system", "2026-01-01 00:00:00")
    entities = [
        albert_concept, albert_product, albert_person, postgres, albert_elsewhere, albert_shared
    ]
    edges = [
        _edge(org, ws, albert_product[0], postgres[0], "uses", "2026-01-02 00:00:00"),
        _edge(org, ws, albert_person[0], postgres[0], "uses", "2026-01-03 00:00:00"),
        _edge(org, ws, postgres[0], albert_concept[0], "stores", "2026-01-01 00:00:00"),
        _edge(org, other_ws, albert_elsewhere[0], albert_elsewhere[0], "self", "2026-01-01"),
    ]
    with sqlite3.connect(database) as connection:
        connection.executemany(
            "INSERT INTO entities (id, organization_id, workspace_id, canonical_name, display_name,"
            " entity_type, description, confidence, metadata, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            entities,
        )
        connection.executemany(
            "INSERT INTO relationships (id, organization_id, workspace_id, source_entity_id,"
            " target_entity_id, relation_type, sensitivity, source_memory_id, confidence,"
            " valid_from, valid_until, metadata, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            edges,
        )

    _alembic(root, database, "upgrade", "head")

    with sqlite3.connect(database) as connection:
        rows = connection.execute(
            "SELECT id, workspace_id, entity_type FROM entities WHERE canonical_name = 'albert'"
        ).fetchall()
        by_workspace = {row[1]: (row[0], row[2]) for row in rows}
        assert len(rows) == 3 and set(by_workspace) == {ws, other_ws, None}
        # The oldest row survives and sheds its "concept" placeholder for a specific type.
        assert by_workspace[ws] == (albert_concept[0], "person")
        assert by_workspace[other_ws] == (albert_elsewhere[0], "system")
        assert by_workspace[None] == (albert_shared[0], "system")
        survivor = albert_concept[0]
        remaining = connection.execute(
            "SELECT source_entity_id, target_entity_id, relation_type FROM relationships"
            " WHERE workspace_id = ? ORDER BY relation_type",
            (ws,),
        ).fetchall()
        # Both "uses" edges now leave the survivor; the identical open pair collapsed to one.
        assert remaining == [
            (postgres[0], survivor, "stores"),
            (survivor, postgres[0], "uses"),
        ]
        indexes = {
            row[1]: row[2]
            for row in connection.execute("PRAGMA index_list(entities)")
        }
        assert indexes.get("uq_entities_scope_name") == 1
        assert "uq_entities_scope_name_type" not in indexes
        assert connection.execute(
            "SELECT count(*) FROM relationships WHERE workspace_id = ?", (other_ws,)
        ).fetchone()[0] == 1

    _alembic(root, database, "check")
    _alembic(root, database, "downgrade", "0021")
    _alembic(root, database, "upgrade", "head")
