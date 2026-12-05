"""Provision read-only sentinel_ro Postgres role

Revision ID: 0002_sentinel_ro_role
Revises: 0001_initial_schema
Create Date: 2026-12-05 17:48:30
"""
from __future__ import annotations

import os
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0002_sentinel_ro_role"
down_revision: Union[str, Sequence[str], None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    ro_pass = os.environ.get("SENTINEL_RO_PASSWORD", "sentinel_readonly_dev_pass").replace("'", "''")
    op.execute(
        sa.text(
            f"""
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sentinel_ro') THEN
                    CREATE ROLE sentinel_ro LOGIN PASSWORD '{ro_pass}';
                END IF;
            EXCEPTION
                WHEN insufficient_privilege THEN
                    RAISE NOTICE 'Insufficient privilege to create role sentinel_ro; apply manually as DBA.';
                WHEN duplicate_object THEN
                    NULL;
            END
            $$;
            """
        )
    )
    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sentinel_ro') THEN
                    REVOKE ALL ON SCHEMA public FROM sentinel_ro;
                    GRANT USAGE ON SCHEMA public TO sentinel_ro;
                    GRANT SELECT ON ALL TABLES IN SCHEMA public TO sentinel_ro;
                    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO sentinel_ro;
                END IF;
            EXCEPTION
                WHEN insufficient_privilege THEN
                    RAISE NOTICE 'Insufficient privilege to grant sentinel_ro permissions.';
            END
            $$;
            """
        )
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sentinel_ro') THEN
                    REVOKE ALL ON ALL TABLES IN SCHEMA public FROM sentinel_ro;
                    REVOKE USAGE ON SCHEMA public FROM sentinel_ro;
                END IF;
            EXCEPTION
                WHEN insufficient_privilege THEN
                    NULL;
            END
            $$;
            """
        )
    )
