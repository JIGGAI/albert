"""One entity per name in a scope; the type is an attribute, not identity.

The classifier labelled the same name with a different type from one memory
to the next ("Albert" as product, system, person and project), and each became
its own entity. Duplicates are folded into the oldest one: their edges are
re-pointed, a placeholder "concept" type gives way to a specific one, and open
edges that became identical are collapsed.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-07
"""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

# The oldest entity of each (organization, workspace, name) survives.
_RETAINED = """
    SELECT id,
           first_value(id) OVER (
               PARTITION BY organization_id, workspace_id, canonical_name
               ORDER BY created_at, id
           ) AS retained_id
    FROM entities
"""


def upgrade() -> None:
    connection = op.get_bind()
    # The old key still forbids two types under one name while the survivor takes
    # a duplicate's type, so it goes first.
    op.drop_index("uq_entities_scope_name_type", table_name="entities")
    for column in ("source_entity_id", "target_entity_id"):
        connection.execute(
            sa.text(
                f"""
                UPDATE relationships
                SET {column} = (
                    SELECT retained_id FROM ({_RETAINED}) AS ranked
                    WHERE ranked.id = relationships.{column}
                )
                WHERE {column} IN (
                    SELECT id FROM ({_RETAINED}) AS ranked WHERE ranked.id <> ranked.retained_id
                )
                """
            )
        )
    # A surviving placeholder takes the most specific type among its duplicates.
    connection.execute(
        sa.text(
            f"""
            UPDATE entities
            SET entity_type = (
                SELECT min(other.entity_type) FROM entities AS other
                JOIN ({_RETAINED}) AS ranked ON ranked.id = other.id
                WHERE ranked.retained_id = entities.id
                  AND other.entity_type <> 'concept'
            )
            WHERE entity_type = 'concept'
              AND EXISTS (
                SELECT 1 FROM entities AS other
                JOIN ({_RETAINED}) AS ranked ON ranked.id = other.id
                WHERE ranked.retained_id = entities.id
                  AND other.entity_type <> 'concept'
              )
            """
        )
    )
    connection.execute(
        sa.text(
            f"""
            DELETE FROM entities
            WHERE id IN (
                SELECT id FROM ({_RETAINED}) AS ranked WHERE ranked.id <> ranked.retained_id
            )
            """
        )
    )
    # Re-pointing can leave one memory with the same open edge twice.
    connection.execute(
        sa.text(
            """
            DELETE FROM relationships
            WHERE id IN (
                SELECT id FROM (
                    SELECT id,
                           row_number() OVER (
                               PARTITION BY organization_id, workspace_id, source_entity_id,
                                            target_entity_id, relation_type, sensitivity,
                                            source_memory_id
                               ORDER BY created_at, id
                           ) AS duplicate_number
                    FROM relationships
                    WHERE valid_until IS NULL
                ) AS ranked
                WHERE duplicate_number > 1
            )
            """
        )
    )
    op.create_index(
        "uq_entities_scope_name",
        "entities",
        ["organization_id", "workspace_id", "canonical_name"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )


def downgrade() -> None:
    # Merged entities are not split again; the wider key still admits them.
    op.drop_index("uq_entities_scope_name", table_name="entities")
    op.create_index(
        "uq_entities_scope_name_type",
        "entities",
        ["organization_id", "workspace_id", "canonical_name", "entity_type"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
