"""P1 项目接入与上下文引擎：配置版本、索引版本与符号索引

Revision ID: 0002_p1_context
Revises: 0001_initial
Create Date: 2026-12-29

新增三张表：project_config_versions（配置版本化与审核记录）、
project_indexes（索引版本管理）、project_symbols（Tree-sitter 符号定义索引）。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0002_p1_context"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE_STATEMENTS: list[str] = [
    # ------------------------------------------------- project_config_versions
    """
    CREATE TABLE project_config_versions (
        id              UUID NOT NULL DEFAULT gen_random_uuid(),
        project_id      UUID NOT NULL,
        version         INTEGER NOT NULL,
        config          JSONB NOT NULL DEFAULT '{}'::jsonb,
        raw_yaml        TEXT NOT NULL,
        submitted_by    VARCHAR(128),
        review_decision VARCHAR(16) NOT NULL DEFAULT 'pending',
        reviewed_by     VARCHAR(128),
        review_comment  TEXT,
        reviewed_at     TIMESTAMPTZ,
        created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        CONSTRAINT pk_project_config_versions PRIMARY KEY (id),
        CONSTRAINT fk_project_config_versions_project_id_projects
            FOREIGN KEY (project_id) REFERENCES projects (id),
        CONSTRAINT uq_config_versions_project_version UNIQUE (project_id, version)
    )
    """,
    """
    CREATE INDEX idx_config_versions_project
        ON project_config_versions (project_id, review_decision)
    """,
    # ---------------------------------------------------------- project_indexes
    """
    CREATE TABLE project_indexes (
        id            UUID NOT NULL DEFAULT gen_random_uuid(),
        project_id    UUID NOT NULL,
        index_type    VARCHAR(32) NOT NULL,
        version       VARCHAR(64) NOT NULL,
        branch        VARCHAR(128) NOT NULL,
        commit_sha    VARCHAR(64) NOT NULL,
        status        VARCHAR(32) NOT NULL DEFAULT 'pending',
        stats         JSONB NOT NULL DEFAULT '{}'::jsonb,
        error_message TEXT,
        attempt       INTEGER NOT NULL DEFAULT 1,
        started_at    TIMESTAMPTZ,
        finished_at   TIMESTAMPTZ,
        created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        CONSTRAINT pk_project_indexes PRIMARY KEY (id),
        CONSTRAINT fk_project_indexes_project_id_projects
            FOREIGN KEY (project_id) REFERENCES projects (id),
        CONSTRAINT uq_project_indexes_version UNIQUE (project_id, index_type, version)
    )
    """,
    "CREATE INDEX idx_indexes_project_type ON project_indexes (project_id, index_type, status)",
    # ---------------------------------------------------------- project_symbols
    """
    CREATE TABLE project_symbols (
        id         BIGSERIAL NOT NULL,
        project_id UUID NOT NULL,
        commit_sha VARCHAR(64) NOT NULL,
        path       TEXT NOT NULL,
        name       VARCHAR(256) NOT NULL,
        kind       VARCHAR(32) NOT NULL,
        line_start INTEGER NOT NULL,
        line_end   INTEGER NOT NULL,
        CONSTRAINT pk_project_symbols PRIMARY KEY (id),
        CONSTRAINT fk_project_symbols_project_id_projects
            FOREIGN KEY (project_id) REFERENCES projects (id)
    )
    """,
    "CREATE INDEX idx_symbols_lookup ON project_symbols (project_id, commit_sha, name)",
    "CREATE INDEX idx_symbols_path ON project_symbols (project_id, commit_sha, path)",
]

DOWNGRADE_STATEMENTS: list[str] = [
    "DROP TABLE IF EXISTS project_symbols",
    "DROP TABLE IF EXISTS project_indexes",
    "DROP TABLE IF EXISTS project_config_versions",
]


def upgrade() -> None:
    for statement in UPGRADE_STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE_STATEMENTS:
        op.execute(statement)
