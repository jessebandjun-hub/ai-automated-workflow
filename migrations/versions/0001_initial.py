"""初始表结构：14 张核心表

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-29

与 docs/03-数据模型与API设计.md 第 2 节一一对应。约束与索引名称遵循
packages/db/base.py 中的命名约定，便于后续 autogenerate 对比。
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE_STATEMENTS: list[str] = [
    # ------------------------------------------------------------------ users
    """
    CREATE TABLE users (
        id            UUID NOT NULL DEFAULT gen_random_uuid(),
        external_id   VARCHAR(128) NOT NULL,
        name          VARCHAR(128) NOT NULL,
        email         VARCHAR(128),
        department    VARCHAR(128),
        platform_role VARCHAR(32) NOT NULL DEFAULT 'developer',
        status        VARCHAR(32) NOT NULL DEFAULT 'active',
        created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        CONSTRAINT pk_users PRIMARY KEY (id),
        CONSTRAINT uq_users_external_id UNIQUE (external_id)
    )
    """,
    "CREATE INDEX idx_users_role ON users (platform_role)",
    # --------------------------------------------------------------- projects
    """
    CREATE TABLE projects (
        id                 UUID NOT NULL DEFAULT gen_random_uuid(),
        project_key        VARCHAR(64) NOT NULL,
        name               VARCHAR(128) NOT NULL,
        description        TEXT,
        repo_provider      VARCHAR(32) NOT NULL DEFAULT 'gitlab',
        repository_url     TEXT NOT NULL,
        default_branch     VARCHAR(128) NOT NULL DEFAULT 'develop',
        protected_branches JSONB NOT NULL DEFAULT '["main","master"]'::jsonb,
        local_path         TEXT,
        tech_stack         JSONB NOT NULL DEFAULT '{}'::jsonb,
        commands           JSONB NOT NULL DEFAULT '{}'::jsonb,
        context_config     JSONB NOT NULL DEFAULT '{}'::jsonb,
        permissions        JSONB NOT NULL DEFAULT '{}'::jsonb,
        limits             JSONB NOT NULL DEFAULT '{}'::jsonb,
        privacy_level      VARCHAR(32) NOT NULL DEFAULT 'standard',
        config_version     INTEGER NOT NULL DEFAULT 1,
        config_status      VARCHAR(32) NOT NULL DEFAULT 'pending_review',
        status             VARCHAR(32) NOT NULL DEFAULT 'active',
        created_by         VARCHAR(128),
        reviewed_by        VARCHAR(128),
        reviewed_at        TIMESTAMPTZ,
        created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        CONSTRAINT pk_projects PRIMARY KEY (id),
        CONSTRAINT uq_projects_project_key UNIQUE (project_key)
    )
    """,
    "CREATE INDEX idx_projects_status ON projects (status, config_status)",
    "CREATE INDEX idx_projects_privacy ON projects (privacy_level)",
    # -------------------------------------------------------- project_members
    """
    CREATE TABLE project_members (
        id         UUID NOT NULL DEFAULT gen_random_uuid(),
        project_id UUID NOT NULL,
        user_id    UUID NOT NULL,
        role       VARCHAR(32) NOT NULL,
        scopes     JSONB NOT NULL DEFAULT '{}'::jsonb,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        CONSTRAINT pk_project_members PRIMARY KEY (id),
        CONSTRAINT fk_project_members_project_id_projects
            FOREIGN KEY (project_id) REFERENCES projects (id),
        CONSTRAINT fk_project_members_user_id_users
            FOREIGN KEY (user_id) REFERENCES users (id),
        CONSTRAINT uq_project_members_scope UNIQUE (project_id, user_id, role)
    )
    """,
    "CREATE INDEX idx_members_user ON project_members (user_id)",
    # ----------------------------------------------------------- project_docs
    """
    CREATE TABLE project_docs (
        id            UUID NOT NULL DEFAULT gen_random_uuid(),
        project_id    UUID NOT NULL,
        path          TEXT NOT NULL,
        title         VARCHAR(256),
        doc_type      VARCHAR(32),
        blob_hash     VARCHAR(128) NOT NULL,
        commit_sha    VARCHAR(64) NOT NULL,
        chunk_count   INTEGER NOT NULL DEFAULT 0,
        vector_status VARCHAR(32) NOT NULL DEFAULT 'pending',
        indexed_at    TIMESTAMPTZ,
        created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        CONSTRAINT pk_project_docs PRIMARY KEY (id),
        CONSTRAINT fk_project_docs_project_id_projects
            FOREIGN KEY (project_id) REFERENCES projects (id),
        CONSTRAINT uq_project_docs_version UNIQUE (project_id, path, blob_hash)
    )
    """,
    "CREATE INDEX idx_docs_project ON project_docs (project_id, vector_status)",
    # ------------------------------------------------------------------ tasks
    """
    CREATE TABLE tasks (
        id              UUID NOT NULL DEFAULT gen_random_uuid(),
        task_no         VARCHAR(32) NOT NULL,
        project_id      UUID,
        title           VARCHAR(256) NOT NULL,
        description     TEXT,
        raw_input       TEXT NOT NULL,
        task_type       VARCHAR(32),
        priority        VARCHAR(16) NOT NULL DEFAULT 'normal',
        status          VARCHAR(32) NOT NULL,
        creator_id      UUID,
        source_channel  VARCHAR(32) NOT NULL DEFAULT 'dingtalk',
        source_event_id VARCHAR(128),
        current_version INTEGER NOT NULL DEFAULT 1,
        solution_version INTEGER NOT NULL DEFAULT 0,
        snapshot_id     UUID,
        token_budget    INTEGER,
        token_used      INTEGER NOT NULL DEFAULT 0,
        cost_amount     NUMERIC(12, 4) NOT NULL DEFAULT 0,
        error_message   TEXT,
        version         INTEGER NOT NULL DEFAULT 1,
        created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        completed_at    TIMESTAMPTZ,
        CONSTRAINT pk_tasks PRIMARY KEY (id),
        CONSTRAINT uq_tasks_task_no UNIQUE (task_no),
        CONSTRAINT fk_tasks_project_id_projects
            FOREIGN KEY (project_id) REFERENCES projects (id),
        CONSTRAINT fk_tasks_creator_id_users
            FOREIGN KEY (creator_id) REFERENCES users (id)
    )
    """,
    "CREATE INDEX idx_tasks_project_status ON tasks (project_id, status)",
    "CREATE INDEX idx_tasks_created_at ON tasks (created_at DESC)",
    "CREATE INDEX idx_tasks_creator ON tasks (creator_id, status)",
    """
    CREATE UNIQUE INDEX uq_tasks_source_event
        ON tasks (source_channel, source_event_id)
        WHERE source_event_id IS NOT NULL
    """,
    # ---------------------------------------------------------- task_contexts
    """
    CREATE TABLE task_contexts (
        id             UUID NOT NULL DEFAULT gen_random_uuid(),
        task_id        UUID NOT NULL,
        task_version   INTEGER NOT NULL DEFAULT 1,
        snapshot_id    UUID NOT NULL,
        stage          VARCHAR(32) NOT NULL,
        git_context    JSONB NOT NULL DEFAULT '{}'::jsonb,
        doc_versions   JSONB NOT NULL DEFAULT '[]'::jsonb,
        index_versions JSONB NOT NULL DEFAULT '{}'::jsonb,
        tool_versions  JSONB NOT NULL DEFAULT '{}'::jsonb,
        payload        JSONB NOT NULL DEFAULT '{}'::jsonb,
        artifact_refs  JSONB NOT NULL DEFAULT '[]'::jsonb,
        is_current     BOOLEAN NOT NULL DEFAULT TRUE,
        created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        CONSTRAINT pk_task_contexts PRIMARY KEY (id),
        CONSTRAINT fk_task_contexts_task_id_tasks
            FOREIGN KEY (task_id) REFERENCES tasks (id),
        CONSTRAINT uq_task_contexts_snapshot
            UNIQUE (task_id, task_version, snapshot_id, stage)
    )
    """,
    "CREATE INDEX idx_contexts_task ON task_contexts (task_id, is_current)",
    "CREATE INDEX idx_contexts_payload ON task_contexts USING GIN (payload)",
    # ------------------------------------------------------------ task_events
    """
    CREATE TABLE task_events (
        id           BIGSERIAL NOT NULL,
        task_id      UUID NOT NULL,
        event_type   VARCHAR(64) NOT NULL,
        from_status  VARCHAR(32),
        to_status    VARCHAR(32),
        actor_type   VARCHAR(16) NOT NULL,
        actor_id     VARCHAR(128),
        agent_run_id UUID,
        payload      JSONB NOT NULL DEFAULT '{}'::jsonb,
        trace_id     VARCHAR(64),
        created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        CONSTRAINT pk_task_events PRIMARY KEY (id),
        CONSTRAINT fk_task_events_task_id_tasks
            FOREIGN KEY (task_id) REFERENCES tasks (id)
    )
    """,
    "CREATE INDEX idx_events_task ON task_events (task_id, id)",
    "CREATE INDEX idx_events_type ON task_events (event_type, created_at DESC)",
    # ------------------------------------------------------------- agent_runs
    """
    CREATE TABLE agent_runs (
        id              UUID NOT NULL DEFAULT gen_random_uuid(),
        task_id         UUID NOT NULL,
        task_version    INTEGER NOT NULL DEFAULT 1,
        agent_type      VARCHAR(64) NOT NULL,
        stage           VARCHAR(32) NOT NULL,
        model_name      VARCHAR(128),
        model_provider  VARCHAR(32),
        prompt_version  VARCHAR(32),
        snapshot_id     UUID,
        status          VARCHAR(32) NOT NULL,
        attempt         INTEGER NOT NULL DEFAULT 1,
        input           JSONB NOT NULL DEFAULT '{}'::jsonb,
        output          JSONB,
        token_usage     JSONB NOT NULL DEFAULT '{}'::jsonb,
        tool_calls      INTEGER NOT NULL DEFAULT 0,
        error_code      VARCHAR(64),
        error_message   TEXT,
        started_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        finished_at     TIMESTAMPTZ,
        CONSTRAINT pk_agent_runs PRIMARY KEY (id),
        CONSTRAINT fk_agent_runs_task_id_tasks
            FOREIGN KEY (task_id) REFERENCES tasks (id)
    )
    """,
    "CREATE INDEX idx_runs_task ON agent_runs (task_id, started_at)",
    "CREATE INDEX idx_runs_agent ON agent_runs (agent_type, status)",
    "CREATE INDEX idx_runs_model ON agent_runs (model_name, started_at DESC)",
    # -------------------------------------------------------------- solutions
    """
    CREATE TABLE solutions (
        id               UUID NOT NULL DEFAULT gen_random_uuid(),
        task_id          UUID NOT NULL,
        version          INTEGER NOT NULL,
        agent_run_id     UUID,
        content          JSONB NOT NULL,
        context_snapshot JSONB NOT NULL,
        snapshot_id      UUID NOT NULL,
        confidence       NUMERIC(4, 3),
        risk_level       VARCHAR(16),
        status           VARCHAR(32) NOT NULL DEFAULT 'draft',
        created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        CONSTRAINT pk_solutions PRIMARY KEY (id),
        CONSTRAINT fk_solutions_task_id_tasks
            FOREIGN KEY (task_id) REFERENCES tasks (id),
        CONSTRAINT fk_solutions_agent_run_id_agent_runs
            FOREIGN KEY (agent_run_id) REFERENCES agent_runs (id),
        CONSTRAINT uq_solutions_task_version UNIQUE (task_id, version)
    )
    """,
    "CREATE INDEX idx_solutions_task ON solutions (task_id, version DESC)",
    # ----------------------------------------------------------- code_changes
    """
    CREATE TABLE code_changes (
        id              UUID NOT NULL DEFAULT gen_random_uuid(),
        task_id         UUID NOT NULL,
        project_id      UUID NOT NULL,
        worktree_path   TEXT,
        base_commit     VARCHAR(64) NOT NULL,
        head_commit     VARCHAR(64),
        branch_name     VARCHAR(128),
        changed_files   JSONB NOT NULL DEFAULT '[]'::jsonb,
        diff_hash       VARCHAR(128),
        diff_ref        TEXT,
        diff_size_bytes INTEGER,
        mr_url          TEXT,
        mr_id           VARCHAR(64),
        mr_state        VARCHAR(32),
        status          VARCHAR(32) NOT NULL DEFAULT 'created',
        created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        CONSTRAINT pk_code_changes PRIMARY KEY (id),
        CONSTRAINT fk_code_changes_task_id_tasks
            FOREIGN KEY (task_id) REFERENCES tasks (id),
        CONSTRAINT fk_code_changes_project_id_projects
            FOREIGN KEY (project_id) REFERENCES projects (id),
        CONSTRAINT uq_changes_task_branch UNIQUE (task_id, branch_name)
    )
    """,
    "CREATE INDEX idx_changes_task ON code_changes (task_id, status)",
    # -------------------------------------------------------------- approvals
    """
    CREATE TABLE approvals (
        id                 UUID NOT NULL DEFAULT gen_random_uuid(),
        task_id            UUID NOT NULL,
        approval_type      VARCHAR(32) NOT NULL,
        solution_id        UUID,
        code_change_id     UUID,
        approver_id        UUID,
        decision           VARCHAR(32),
        comment            TEXT,
        scope              JSONB NOT NULL DEFAULT '{}'::jsonb,
        approved_diff_hash VARCHAR(128),
        idempotency_key    VARCHAR(128) NOT NULL,
        source_channel     VARCHAR(32) NOT NULL DEFAULT 'dingtalk',
        expires_at         TIMESTAMPTZ,
        decided_at         TIMESTAMPTZ,
        created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        CONSTRAINT pk_approvals PRIMARY KEY (id),
        CONSTRAINT uq_approvals_idempotency_key UNIQUE (idempotency_key),
        CONSTRAINT fk_approvals_task_id_tasks
            FOREIGN KEY (task_id) REFERENCES tasks (id),
        CONSTRAINT fk_approvals_solution_id_solutions
            FOREIGN KEY (solution_id) REFERENCES solutions (id),
        CONSTRAINT fk_approvals_code_change_id_code_changes
            FOREIGN KEY (code_change_id) REFERENCES code_changes (id),
        CONSTRAINT fk_approvals_approver_id_users
            FOREIGN KEY (approver_id) REFERENCES users (id)
    )
    """,
    "CREATE INDEX idx_approvals_task ON approvals (task_id, approval_type, decision)",
    """
    CREATE INDEX idx_approvals_pending
        ON approvals (decision, created_at)
        WHERE decision = 'pending'
    """,
    "CREATE INDEX idx_approvals_approver ON approvals (approver_id, created_at DESC)",
    # ----------------------------------------------------------- test_results
    """
    CREATE TABLE test_results (
        id             UUID NOT NULL DEFAULT gen_random_uuid(),
        task_id        UUID NOT NULL,
        code_change_id UUID,
        agent_run_id   UUID,
        result_type    VARCHAR(32) NOT NULL,
        command        TEXT NOT NULL,
        exit_code      INTEGER,
        status         VARCHAR(32) NOT NULL,
        total_count    INTEGER,
        passed_count   INTEGER,
        failed_count   INTEGER,
        skipped_count  INTEGER,
        coverage       NUMERIC(5, 2),
        report_ref     TEXT,
        failure_summary JSONB NOT NULL DEFAULT '[]'::jsonb,
        executed       BOOLEAN NOT NULL DEFAULT TRUE,
        started_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        finished_at    TIMESTAMPTZ,
        CONSTRAINT pk_test_results PRIMARY KEY (id),
        CONSTRAINT fk_test_results_task_id_tasks
            FOREIGN KEY (task_id) REFERENCES tasks (id),
        CONSTRAINT fk_test_results_code_change_id_code_changes
            FOREIGN KEY (code_change_id) REFERENCES code_changes (id),
        CONSTRAINT fk_test_results_agent_run_id_agent_runs
            FOREIGN KEY (agent_run_id) REFERENCES agent_runs (id)
    )
    """,
    "CREATE INDEX idx_tests_task ON test_results (task_id, result_type, status)",
    # ------------------------------------------------------------ deployments
    """
    CREATE TABLE deployments (
        id                UUID NOT NULL DEFAULT gen_random_uuid(),
        task_id           UUID NOT NULL,
        project_id        UUID NOT NULL,
        approval_id       UUID NOT NULL,
        environment       VARCHAR(32) NOT NULL,
        commit_sha        VARCHAR(64) NOT NULL,
        pipeline_provider VARCHAR(32) NOT NULL DEFAULT 'jenkins',
        pipeline_run_id   VARCHAR(128),
        status            VARCHAR(32) NOT NULL,
        rollback_of       UUID,
        result            JSONB NOT NULL DEFAULT '{}'::jsonb,
        error_message     TEXT,
        requested_by      UUID,
        started_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        finished_at       TIMESTAMPTZ,
        CONSTRAINT pk_deployments PRIMARY KEY (id),
        CONSTRAINT fk_deployments_task_id_tasks
            FOREIGN KEY (task_id) REFERENCES tasks (id),
        CONSTRAINT fk_deployments_project_id_projects
            FOREIGN KEY (project_id) REFERENCES projects (id),
        CONSTRAINT fk_deployments_approval_id_approvals
            FOREIGN KEY (approval_id) REFERENCES approvals (id),
        CONSTRAINT fk_deployments_rollback_of_deployments
            FOREIGN KEY (rollback_of) REFERENCES deployments (id),
        CONSTRAINT fk_deployments_requested_by_users
            FOREIGN KEY (requested_by) REFERENCES users (id)
    )
    """,
    "CREATE INDEX idx_deployments_task ON deployments (task_id, environment)",
    "CREATE INDEX idx_deployments_status ON deployments (status, started_at DESC)",
    # ------------------------------------------------------------- audit_logs
    """
    CREATE TABLE audit_logs (
        id                BIGSERIAL NOT NULL,
        task_id           UUID,
        project_id        UUID,
        agent_run_id      UUID,
        actor_type        VARCHAR(16) NOT NULL,
        actor_id          VARCHAR(128),
        action            VARCHAR(64) NOT NULL,
        resource_type     VARCHAR(64),
        resource_id       VARCHAR(128),
        permission_level  VARCHAR(32),
        decision          VARCHAR(16),
        arguments         JSONB NOT NULL DEFAULT '{}'::jsonb,
        result_summary    JSONB NOT NULL DEFAULT '{}'::jsonb,
        error_code        VARCHAR(64),
        execution_time_ms INTEGER,
        ip_address        VARCHAR(64),
        trace_id          VARCHAR(64),
        created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        CONSTRAINT pk_audit_logs PRIMARY KEY (id)
    )
    """,
    "CREATE INDEX idx_audit_task ON audit_logs (task_id, created_at DESC)",
    "CREATE INDEX idx_audit_action ON audit_logs (action, created_at DESC)",
    "CREATE INDEX idx_audit_actor ON audit_logs (actor_type, actor_id, created_at DESC)",
]

DOWNGRADE_STATEMENTS: list[str] = [
    "DROP TABLE IF EXISTS audit_logs",
    "DROP TABLE IF EXISTS deployments",
    "DROP TABLE IF EXISTS test_results",
    "DROP TABLE IF EXISTS approvals",
    "DROP TABLE IF EXISTS code_changes",
    "DROP TABLE IF EXISTS solutions",
    "DROP TABLE IF EXISTS agent_runs",
    "DROP TABLE IF EXISTS task_events",
    "DROP TABLE IF EXISTS task_contexts",
    "DROP TABLE IF EXISTS tasks",
    "DROP TABLE IF EXISTS project_docs",
    "DROP TABLE IF EXISTS project_members",
    "DROP TABLE IF EXISTS projects",
    "DROP TABLE IF EXISTS users",
]


def upgrade() -> None:
    for statement in UPGRADE_STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE_STATEMENTS:
        op.execute(statement)
