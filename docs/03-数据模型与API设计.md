# EDA 数据模型与 API 设计

版本：V1.0（工程化落地版）
状态：待评审
配套文档：01 系统详细设计、02 Agent 与工具协议、04 工程结构与实现规范

---

## 1. 数据库总体设计

- 数据库：PostgreSQL 16，字符集 UTF-8，时区统一 `Asia/Shanghai`，时间字段统一 `TIMESTAMPTZ`。
- 主键：统一 UUID（`gen_random_uuid()`），对外暴露业务编号（`task_no` 等）。
- JSONB：仅用于结构化扩展与快照，禁止把执行过程整体塞入单个 JSON 字段（`D-10`）。
- 迁移：Alembic 管理，禁止手工改表；所有 DDL 变更必须可回滚。
- 表数量：原方案描述为 12 张核心表，实际清单为 13 项；本文档按 13 张核心表 + 1 张补充表（`project_members`）落地。

### 1.1 表清单

| 表 | 用途 | 增长特征 |
| --- | --- | --- |
| projects | 项目注册与配置 | 低 |
| project_members | 项目成员与角色（补充表） | 低 |
| project_docs | 项目文档元数据与版本 | 中 |
| users | 平台用户与钉钉身份映射 | 低 |
| tasks | 研发任务主表 | 中 |
| task_contexts | 任务上下文当前视图与历史版本 | 中 |
| task_events | 工作流事件流 | 高 |
| agent_runs | Agent 执行记录 | 高 |
| solutions | 技术方案版本 | 中 |
| approvals | 审批记录 | 中 |
| code_changes | Git 分支/Commit/Diff 记录 | 中 |
| test_results | 测试与构建报告 | 中 |
| deployments | 部署与回滚记录 | 低 |
| audit_logs | 审计日志（只增不改） | 很高 |

### 1.2 ER 关系

```mermaid
erDiagram
    projects ||--o{ project_members : has
    projects ||--o{ project_docs : owns
    projects ||--o{ tasks : contains
    users ||--o{ tasks : creates
    users ||--o{ approvals : decides
    users ||--o{ project_members : assigned
    tasks ||--o{ task_contexts : snapshots
    tasks ||--o{ task_events : emits
    tasks ||--o{ agent_runs : executes
    tasks ||--o{ solutions : produces
    tasks ||--o{ approvals : requires
    tasks ||--o{ code_changes : generates
    tasks ||--o{ test_results : validates
    tasks ||--o{ deployments : deploys
    solutions ||--o{ approvals : reviewed_by
    code_changes ||--o{ approvals : authorized_by
    code_changes ||--o{ test_results : verified_by
    agent_runs ||--o{ audit_logs : records
    tasks ||--o{ audit_logs : tracks
```

### 1.3 通用约定

| 项 | 约定 |
| --- | --- |
| 软删除 | 业务表使用 `status` 表达生命周期，不做物理删除；`audit_logs`、`task_events` 禁止删除 |
| 乐观锁 | 可并发更新的表带 `version INTEGER`，更新时 `WHERE version = :v` |
| 枚举 | 使用 `VARCHAR` + 应用层枚举 + `CHECK` 约束，避免 PG ENUM 迁移成本 |
| 索引 | 高频查询字段建复合索引；JSONB 字段按需建 GIN |
| 审计字段 | 业务表统一 `created_at`、`updated_at` |

---

## 2. 表结构

### 2.1 projects：项目注册表

```sql
CREATE TABLE projects (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_key      VARCHAR(64) UNIQUE NOT NULL,          -- 对应 project.yaml 的 id
    name             VARCHAR(128) NOT NULL,
    description      TEXT,
    repo_provider    VARCHAR(32) NOT NULL DEFAULT 'gitlab',
    repository_url   TEXT NOT NULL,
    default_branch   VARCHAR(128) NOT NULL DEFAULT 'develop',
    protected_branches JSONB NOT NULL DEFAULT '["main","master"]',
    local_path       TEXT,                                  -- 基线镜像路径
    tech_stack       JSONB NOT NULL DEFAULT '{}',
    commands         JSONB NOT NULL DEFAULT '{}',           -- 白名单命令
    context_config   JSONB NOT NULL DEFAULT '{}',           -- documents / code_include / ignore
    permissions      JSONB NOT NULL DEFAULT '{}',           -- allow_read/write/merge/deploy
    limits           JSONB NOT NULL DEFAULT '{}',           -- 并发、token 预算
    privacy_level    VARCHAR(32) NOT NULL DEFAULT 'standard',-- standard / no_egress
    config_version   INTEGER NOT NULL DEFAULT 1,
    config_status    VARCHAR(32) NOT NULL DEFAULT 'pending_review', -- pending_review / active / disabled
    status           VARCHAR(32) NOT NULL DEFAULT 'active',
    created_by       VARCHAR(128),
    reviewed_by      VARCHAR(128),
    reviewed_at      TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_projects_status ON projects(status, config_status);
CREATE INDEX idx_projects_privacy ON projects(privacy_level);
```

说明：`commands` 与 `permissions` 变更必须递增 `config_version` 并重新走审核（`D-11`）。

### 2.2 project_members：项目成员与角色（补充表）

```sql
CREATE TABLE project_members (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id  UUID NOT NULL REFERENCES projects(id),
    user_id     UUID NOT NULL REFERENCES users(id),
    role        VARCHAR(32) NOT NULL,   -- maintainer / approver / developer / viewer
    scopes      JSONB NOT NULL DEFAULT '{}',  -- 例如 {"environments": ["staging","prod"]}
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(project_id, user_id, role)
);

CREATE INDEX idx_members_user ON project_members(user_id);
```

### 2.3 users：用户表

```sql
CREATE TABLE users (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    external_id    VARCHAR(128) UNIQUE NOT NULL,   -- 钉钉 unionid / userid
    name           VARCHAR(128) NOT NULL,
    email          VARCHAR(128),
    department     VARCHAR(128),
    platform_role  VARCHAR(32) NOT NULL DEFAULT 'developer', -- platform_admin / developer / viewer
    status         VARCHAR(32) NOT NULL DEFAULT 'active',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_users_role ON users(platform_role);
```

### 2.4 project_docs：项目文档元数据

```sql
CREATE TABLE project_docs (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id    UUID NOT NULL REFERENCES projects(id),
    path          TEXT NOT NULL,
    title         VARCHAR(256),
    doc_type      VARCHAR(32),                 -- markdown / text / api_spec
    blob_hash     VARCHAR(128) NOT NULL,       -- Git blob hash，作为版本标识
    commit_sha    VARCHAR(64) NOT NULL,
    chunk_count   INTEGER NOT NULL DEFAULT 0,
    vector_status VARCHAR(32) NOT NULL DEFAULT 'pending', -- pending / indexed / failed / skipped
    indexed_at    TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(project_id, path, blob_hash)
);

CREATE INDEX idx_docs_project ON project_docs(project_id, vector_status);
```

### 2.5 tasks：研发任务表

```sql
CREATE TABLE tasks (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    task_no          VARCHAR(32) UNIQUE NOT NULL,     -- TASK-1001
    project_id       UUID REFERENCES projects(id),
    title            VARCHAR(256) NOT NULL,
    description      TEXT,
    raw_input        TEXT NOT NULL,                   -- 用户原始输入
    task_type        VARCHAR(32),                     -- bug_locate / feature_design / refactor / question
    priority         VARCHAR(16) NOT NULL DEFAULT 'normal',
    status           VARCHAR(32) NOT NULL,
    creator_id       UUID REFERENCES users(id),
    source_channel   VARCHAR(32) NOT NULL DEFAULT 'dingtalk', -- dingtalk / web / api
    source_event_id  VARCHAR(128),                    -- 钉钉消息/事件 ID，用于去重
    current_version  INTEGER NOT NULL DEFAULT 1,      -- 任务版本（失败重试 +1）
    solution_version INTEGER NOT NULL DEFAULT 0,      -- 当前方案版本
    snapshot_id      UUID,                            -- 当前上下文快照
    token_budget     INTEGER,
    token_used       INTEGER NOT NULL DEFAULT 0,
    cost_amount      NUMERIC(12,4) NOT NULL DEFAULT 0,
    error_message    TEXT,
    version          INTEGER NOT NULL DEFAULT 1,      -- 乐观锁
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at     TIMESTAMPTZ
);

CREATE INDEX idx_tasks_project_status ON tasks(project_id, status);
CREATE INDEX idx_tasks_created_at ON tasks(created_at DESC);
CREATE INDEX idx_tasks_creator ON tasks(creator_id, status);
CREATE UNIQUE INDEX uq_tasks_source_event ON tasks(source_channel, source_event_id)
    WHERE source_event_id IS NOT NULL;
```

说明：唯一索引 `uq_tasks_source_event` 是钉钉消息去重的数据库兜底（`D-05` 关联的幂等要求）。

### 2.6 task_contexts：任务上下文快照

```sql
CREATE TABLE task_contexts (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id       UUID NOT NULL REFERENCES tasks(id),
    task_version  INTEGER NOT NULL DEFAULT 1,
    snapshot_id   UUID NOT NULL,                  -- 对外可引用的快照标识
    stage         VARCHAR(32) NOT NULL,           -- context / analysis / solution / execution
    git_context   JSONB NOT NULL DEFAULT '{}',    -- branch / commit / tree_hash / dirty
    doc_versions  JSONB NOT NULL DEFAULT '[]',    -- [{path, blob_hash, version}]
    index_versions JSONB NOT NULL DEFAULT '{}',   -- code / symbol / embedding 索引版本
    tool_versions JSONB NOT NULL DEFAULT '{}',
    payload       JSONB NOT NULL DEFAULT '{}',    -- 该阶段产物（证据引用、结论摘要）
    artifact_refs JSONB NOT NULL DEFAULT '[]',    -- 大体积内容落文件存储的引用
    is_current    BOOLEAN NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(task_id, task_version, snapshot_id, stage)
);

CREATE INDEX idx_contexts_task ON task_contexts(task_id, is_current);
CREATE INDEX idx_contexts_payload ON task_contexts USING GIN (payload);
```

说明：`payload` 只存摘要与引用，禁止存放大段代码与日志正文。

### 2.7 task_events：工作流事件

```sql
CREATE TABLE task_events (
    id            BIGSERIAL PRIMARY KEY,
    task_id       UUID NOT NULL REFERENCES tasks(id),
    event_type    VARCHAR(64) NOT NULL,     -- task.created / status.changed / agent.started / gate.waiting / approval.received ...
    from_status   VARCHAR(32),
    to_status     VARCHAR(32),
    actor_type    VARCHAR(16) NOT NULL,     -- system / user / agent
    actor_id      VARCHAR(128),
    agent_run_id  UUID,
    payload       JSONB NOT NULL DEFAULT '{}',
    trace_id      VARCHAR(64),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_events_task ON task_events(task_id, id);
CREATE INDEX idx_events_type ON task_events(event_type, created_at DESC);
```

说明：只增不改；前端任务详情与钉钉进度卡片均由该表驱动。

### 2.8 agent_runs：Agent 执行记录

```sql
CREATE TABLE agent_runs (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id       UUID NOT NULL REFERENCES tasks(id),
    task_version  INTEGER NOT NULL DEFAULT 1,
    agent_type    VARCHAR(64) NOT NULL,     -- supervisor / project / analysis / architect / developer / test / reviewer / devops
    stage         VARCHAR(32) NOT NULL,
    model_name    VARCHAR(128),
    model_provider VARCHAR(32),
    prompt_version VARCHAR(32),
    snapshot_id   UUID,
    status        VARCHAR(32) NOT NULL,     -- running / succeeded / failed / skipped
    attempt       INTEGER NOT NULL DEFAULT 1,
    input         JSONB NOT NULL DEFAULT '{}',
    output        JSONB,
    token_usage   JSONB NOT NULL DEFAULT '{}',  -- {prompt, completion, total, cost}
    tool_calls    INTEGER NOT NULL DEFAULT 0,
    error_code    VARCHAR(64),
    error_message TEXT,
    started_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at   TIMESTAMPTZ
);

CREATE INDEX idx_runs_task ON agent_runs(task_id, started_at);
CREATE INDEX idx_runs_agent ON agent_runs(agent_type, status);
CREATE INDEX idx_runs_model ON agent_runs(model_name, started_at DESC);
```

说明：一次任务的多轮执行对应多条记录（项目识别 → 代码定位 → 架构分析 → 方案生成 → 返工 → 开发 → 测试），支撑恢复、追踪、成本统计与排障（`D-10`）。

### 2.9 solutions：技术方案版本

```sql
CREATE TABLE solutions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id         UUID NOT NULL REFERENCES tasks(id),
    version         INTEGER NOT NULL,
    agent_run_id    UUID REFERENCES agent_runs(id),
    content         JSONB NOT NULL,           -- 方案正文（结构同 Architect 输出 Schema）
    context_snapshot JSONB NOT NULL,          -- 方案所依据的快照（commit/doc/index 版本）
    snapshot_id     UUID NOT NULL,
    confidence      NUMERIC(4,3),
    risk_level      VARCHAR(16),
    status          VARCHAR(32) NOT NULL DEFAULT 'draft', -- draft / pending / approved / rejected / superseded
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(task_id, version)
);

CREATE INDEX idx_solutions_task ON solutions(task_id, version DESC);
```

### 2.10 approvals：审批记录

```sql
CREATE TABLE approvals (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id           UUID NOT NULL REFERENCES tasks(id),
    approval_type     VARCHAR(32) NOT NULL,   -- solution / code / deploy
    solution_id       UUID REFERENCES solutions(id),
    code_change_id    UUID REFERENCES code_changes(id),
    approver_id       UUID REFERENCES users(id),
    decision          VARCHAR(32),            -- pending / approved / rejected / feedback
    comment           TEXT,
    scope             JSONB NOT NULL DEFAULT '{}', -- {environment, commit, diff_hash, files, valid_until}
    approved_diff_hash VARCHAR(128),
    idempotency_key   VARCHAR(128) UNIQUE NOT NULL,  -- 钉钉事件 ID 或 API 幂等键
    source_channel    VARCHAR(32) NOT NULL DEFAULT 'dingtalk',
    expires_at        TIMESTAMPTZ,
    decided_at        TIMESTAMPTZ,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_approvals_task ON approvals(task_id, approval_type, decision);
CREATE INDEX idx_approvals_pending ON approvals(decision, created_at) WHERE decision = 'pending';
CREATE INDEX idx_approvals_approver ON approvals(approver_id, created_at DESC);
```

说明：

- `idempotency_key` 唯一约束是审批幂等的数据库兜底。
- `scope` 是部署授权范围校验的依据（`D-07`）：`environment`、`commit`、`diff_hash`、`files`、`valid_until`。
- 同一任务同一类型可存在多条审批记录（历史 + 当前），当前有效记录由 `decision = 'approved'` 且未过期判定。

### 2.11 code_changes：代码变更

```sql
CREATE TABLE code_changes (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id         UUID NOT NULL REFERENCES tasks(id),
    project_id      UUID NOT NULL REFERENCES projects(id),
    worktree_path   TEXT,
    base_commit     VARCHAR(64) NOT NULL,
    head_commit     VARCHAR(64),
    branch_name     VARCHAR(128),
    changed_files   JSONB NOT NULL DEFAULT '[]',  -- [{path, change_type, additions, deletions}]
    diff_hash       VARCHAR(128),
    diff_ref        TEXT,                          -- Diff 正文存储引用
    diff_size_bytes INTEGER,
    mr_url          TEXT,
    mr_id           VARCHAR(64),
    mr_state        VARCHAR(32),
    status          VARCHAR(32) NOT NULL DEFAULT 'created', -- created / patched / tested / reviewed / merged / abandoned
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_changes_task ON code_changes(task_id, status);
CREATE UNIQUE INDEX uq_changes_task_branch ON code_changes(task_id, branch_name);
```

### 2.12 test_results：测试与构建报告

```sql
CREATE TABLE test_results (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id         UUID NOT NULL REFERENCES tasks(id),
    code_change_id  UUID REFERENCES code_changes(id),
    agent_run_id    UUID REFERENCES agent_runs(id),
    result_type     VARCHAR(32) NOT NULL,   -- unit / integration / lint / build / e2e
    command         TEXT NOT NULL,
    exit_code       INTEGER,
    status          VARCHAR(32) NOT NULL,   -- passed / failed / error / skipped
    total_count     INTEGER,
    passed_count    INTEGER,
    failed_count    INTEGER,
    skipped_count   INTEGER,
    coverage        NUMERIC(5,2),
    report_ref      TEXT,                    -- 完整报告存储引用
    failure_summary JSONB NOT NULL DEFAULT '[]',
    executed        BOOLEAN NOT NULL DEFAULT TRUE,  -- 未执行必须为 FALSE
    started_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at     TIMESTAMPTZ
);

CREATE INDEX idx_tests_task ON test_results(task_id, result_type, status);
```

说明：`executed = FALSE` 的记录不得计入通过（对应 Test Agent 约束）。

### 2.13 deployments：部署记录

```sql
CREATE TABLE deployments (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id         UUID NOT NULL REFERENCES tasks(id),
    project_id      UUID NOT NULL REFERENCES projects(id),
    approval_id     UUID NOT NULL REFERENCES approvals(id),
    environment     VARCHAR(32) NOT NULL,   -- dev / staging / prod
    commit_sha      VARCHAR(64) NOT NULL,
    pipeline_provider VARCHAR(32) NOT NULL DEFAULT 'jenkins',
    pipeline_run_id VARCHAR(128),
    status          VARCHAR(32) NOT NULL,   -- requested / running / succeeded / failed / rolled_back
    rollback_of     UUID REFERENCES deployments(id),
    result          JSONB NOT NULL DEFAULT '{}',
    error_message   TEXT,
    requested_by    UUID REFERENCES users(id),
    started_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at     TIMESTAMPTZ
);

CREATE INDEX idx_deployments_task ON deployments(task_id, environment);
CREATE INDEX idx_deployments_status ON deployments(status, started_at DESC);
```

说明：`approval_id` 非空，部署必须绑定有效审批（`D-07`）；回滚记录通过 `rollback_of` 关联原部署。

### 2.14 audit_logs：审计日志

```sql
CREATE TABLE audit_logs (
    id              BIGSERIAL PRIMARY KEY,
    task_id         UUID,
    project_id      UUID,
    agent_run_id    UUID,
    actor_type      VARCHAR(16) NOT NULL,   -- user / agent / system
    actor_id        VARCHAR(128),
    action          VARCHAR(64) NOT NULL,   -- tool.call / approval.decide / status.change / config.update / deploy.execute
    resource_type   VARCHAR(64),
    resource_id     VARCHAR(128),
    permission_level VARCHAR(32),
    decision        VARCHAR(16),            -- allow / deny
    arguments       JSONB NOT NULL DEFAULT '{}',  -- 脱敏后参数
    result_summary  JSONB NOT NULL DEFAULT '{}',
    error_code      VARCHAR(64),
    execution_time_ms INTEGER,
    ip_address      VARCHAR(64),
    trace_id        VARCHAR(64),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_audit_task ON audit_logs(task_id, created_at DESC);
CREATE INDEX idx_audit_action ON audit_logs(action, created_at DESC);
CREATE INDEX idx_audit_actor ON audit_logs(actor_type, actor_id, created_at DESC);
```

说明：只增不改，禁止 UPDATE/DELETE（通过数据库角色权限限制）；按月分区（`created_at`）以控制单表体积。

### 2.15 关键约束汇总

| 约束 | 实现 |
| --- | --- |
| 审批幂等 | `approvals.idempotency_key` 唯一索引 |
| 消息去重 | `tasks(source_channel, source_event_id)` 部分唯一索引 |
| 方案版本唯一 | `solutions(task_id, version)` 唯一约束 |
| 状态并发安全 | `tasks.version` 乐观锁 |
| 部署必须凭审批 | `deployments.approval_id` NOT NULL + 服务层范围校验 |
| 审计不可篡改 | 应用层只提供 INSERT；数据库角色回收 UPDATE/DELETE |

---

## 3. API 设计

### 3.1 通用规范

| 项 | 规范 |
| --- | --- |
| 前缀 | `/api/v1` |
| 协议 | HTTPS + JSON（UTF-8） |
| 鉴权 | `Authorization: Bearer <JWT>`；服务间调用使用服务凭证；钉钉回调使用签名校验 |
| 幂等 | 写接口支持 `Idempotency-Key` 请求头，服务端以该键做去重（24 小时有效） |
| 分页 | `page`、`page_size`（默认 20，最大 100），响应返回 `total`、`items` |
| 排序 | `sort=field:asc|desc`，仅白名单字段可排序 |
| 错误 | 统一错误体，见下 |
| 追踪 | 请求头 `X-Request-Id`，响应回传；日志与审计携带 `trace_id` |
| 审计 | 所有写接口与敏感读接口均写 `audit_logs` |
| 版本 | 破坏性变更通过 `/api/v2` 并行提供，v1 至少维护 6 个月 |

统一错误体：

```json
{
  "error": {
    "code": "APPROVAL_REQUIRED",
    "message": "部署需要有效的部署审批",
    "details": { "task_id": "TASK-1001", "environment": "prod" },
    "request_id": "req_91ab",
    "retryable": false
  }
}
```

错误码（业务层，HTTP 状态码配合使用）：

| HTTP | code 示例 | 含义 |
| --- | --- | --- |
| 400 | `INVALID_ARGUMENT` | 参数校验失败 |
| 401 | `UNAUTHORIZED` | 未认证 |
| 403 | `PERMISSION_DENIED` | 权限不足 |
| 404 | `NOT_FOUND` | 资源不存在 |
| 409 | `STATE_CONFLICT` / `DUPLICATE_REQUEST` | 状态不允许该操作 / 重复请求 |
| 422 | `SNAPSHOT_MISMATCH` / `APPROVAL_EXPIRED` | 业务校验失败 |
| 429 | `RATE_LIMITED` | 限流 |
| 500 | `INTERNAL_ERROR` | 内部错误 |
| 502 | `UPSTREAM_ERROR` | 外部系统错误 |

### 3.2 项目管理

| Method | Path | 功能 | 权限 |
| --- | --- | --- | --- |
| POST | `/projects` | 注册项目（进入待审核） | platform_admin / developer（提交） |
| GET | `/projects` | 项目列表（支持按状态、关键字筛选） | 登录用户（按可见性过滤） |
| GET | `/projects/{project_id}` | 项目详情 | 项目成员 |
| PUT | `/projects/{project_id}` | 更新项目配置（生成新 `config_version`，需重新审核） | maintainer |
| POST | `/projects/{project_id}/review` | 审核项目配置（通过/驳回） | platform_admin |
| POST | `/projects/{project_id}/sync` | 触发 Git 同步与索引更新 | maintainer |
| GET | `/projects/{project_id}/context` | 查看上下文与索引状态（各索引版本、文档数、最后同步时间） | 项目成员 |
| POST | `/projects/{project_id}/context/reindex` | 触发全量重建索引 | maintainer |
| GET | `/projects/{project_id}/members` | 项目成员列表 | 项目成员 |
| POST | `/projects/{project_id}/members` | 添加成员与角色 | maintainer |

`sync` 响应示例：

```json
{
  "project_id": "project-a",
  "sync_id": "sync_20261229_01",
  "branch": "develop",
  "commit": "abc123def456",
  "changed_files": 12,
  "index": {
    "code_index_version": "idx_20261229_095500",
    "symbol_index_version": "sym_20261229_095500",
    "embedding_version": "emb_20261229_095500",
    "status": "running"
  }
}
```

### 3.3 任务管理

| Method | Path | 功能 | 权限 |
| --- | --- | --- | --- |
| POST | `/tasks` | 创建任务（钉钉 Adapter 或控制台） | developer |
| GET | `/tasks` | 任务列表（按项目、状态、创建人、时间筛选） | 登录用户 |
| GET | `/tasks/{task_id}` | 任务详情（含状态、当前方案版本、快照、成本） | 项目成员 |
| POST | `/tasks/{task_id}/start` | 启动任务（进入上下文加载） | 创建者 / maintainer |
| POST | `/tasks/{task_id}/cancel` | 取消任务 | 创建者 / maintainer |
| POST | `/tasks/{task_id}/resume` | 补充信息后恢复 `blocked` 任务 | 创建者 / maintainer |
| GET | `/tasks/{task_id}/events` | 任务事件（SSE 流或分页查询） | 项目成员 |
| GET | `/tasks/{task_id}/runs` | Agent 执行记录列表 | 项目成员 |
| GET | `/tasks/{task_id}/runs/{run_id}` | 单次 Agent Run 详情（含输入输出、token、工具调用） | 项目成员 |
| GET | `/tasks/{task_id}/context` | 任务上下文快照（当前版本） | 项目成员 |
| GET | `/tasks/{task_id}/report` | 研发分析报告（结构化 + Markdown 渲染） | 项目成员 |

创建任务请求：

```json
{
  "project_key": "project-a",
  "title": "用户编辑时角色无法正确回显",
  "description": "用户管理页面编辑用户时，角色权限无法正确回显",
  "raw_input": "@研发助手 项目：运营管理平台\n问题：...",
  "task_type": "bug_locate",
  "priority": "normal",
  "source_channel": "dingtalk",
  "source_event_id": "ding_msg_8837",
  "constraints": ["暂时不要修改代码"]
}
```

任务详情响应（关键字段）：

```json
{
  "task_no": "TASK-1001",
  "project": { "key": "project-a", "name": "运营管理平台" },
  "status": "pending_solution_approval",
  "task_type": "bug_locate",
  "current_version": 1,
  "solution_version": 1,
  "snapshot": { "snapshot_id": "snap_9f2c", "commit": "abc123def456", "branch": "develop" },
  "progress": [
    { "step": "project_resolve", "state": "done" },
    { "step": "context_load", "state": "done" },
    { "step": "analyze", "state": "done" },
    { "step": "design", "state": "done" },
    { "step": "approval", "state": "waiting" }
  ],
  "cost": { "token_used": 48213, "cost_amount": 1.2840 },
  "created_at": "2026-12-29T10:00:00+08:00"
}
```

`/tasks/{task_id}/events` 支持 `Accept: text/event-stream` 实时推送，事件结构与 `task_events` 一致；不支持 SSE 的客户端可分页轮询。

### 3.4 审批管理

| Method | Path | 功能 | 权限 |
| --- | --- | --- | --- |
| POST | `/approvals` | 创建审批单（通常由 orchestrator 调用） | 系统 |
| GET | `/approvals` | 审批列表（按任务、类型、决策、审批人筛选） | 项目成员 |
| GET | `/approvals/{approval_id}` | 审批详情 | 项目成员 |
| POST | `/approvals/{approval_id}/approve` | 审批通过 | approver |
| POST | `/approvals/{approval_id}/reject` | 审批驳回 | approver |
| POST | `/approvals/{approval_id}/feedback` | 补充意见（不改变待审批状态） | approver / 创建者 |
| GET | `/approvals/pending` | 我的待审批 | approver |

审批动作请求：

```json
{
  "comment": "方案可行，注意兼容老数据",
  "scope": {
    "environment": "staging",
    "commit": "abc123def456",
    "diff_hash": "sha256:1c2d...",
    "files": ["src/views/user/UserEdit.vue"],
    "valid_until": "2026-12-30T10:00:00+08:00"
  }
}
```

服务端校验（缺一即拒绝）：

1. 审批单存在且 `decision = pending`。
2. 审批人具备该项目对应类型审批权限（部署审批还需目标环境授权）。
3. `Idempotency-Key` 未被使用；已使用则返回首次结果，不产生状态变更。
4. 方案审批：目标 `solution_id` 版本与任务当前 `solution_version` 一致，且快照未失效。
5. 代码审批：`diff_hash` 与当前 Worktree 一致，变更文件未超出方案清单。
6. 部署审批：`environment`、`commit` 与请求一致，`valid_until` 未过期。
7. 审批人不得为任务创建者本人（平台策略可配置，默认对部署审批启用）。

### 3.5 Git 与执行

| Method | Path | 功能 | 权限 |
| --- | --- | --- | --- |
| POST | `/tasks/{task_id}/worktree` | 创建任务工作区（基于快照 Commit） | 系统 / maintainer |
| GET | `/tasks/{task_id}/diff` | 获取 Diff（支持按文件、按范围） | 项目成员 |
| POST | `/tasks/{task_id}/test` | 执行测试（`command_key` 白名单） | 系统 / maintainer |
| POST | `/tasks/{task_id}/build` | 执行构建 | 系统 / maintainer |
| POST | `/tasks/{task_id}/merge-request` | 创建 MR | 需代码审批 |
| POST | `/tasks/{task_id}/deploy` | 请求部署 | 需部署审批 |
| POST | `/tasks/{task_id}/rollback` | 回滚部署 | 需回滚授权 |
| GET | `/tasks/{task_id}/test-results` | 测试报告列表 | 项目成员 |
| GET | `/tasks/{task_id}/deployments` | 部署记录 | 项目成员 |

部署请求：

```json
{
  "environment": "prod",
  "commit": "abc123def456",
  "approval_id": "apr_7712",
  "reason": "修复角色回显问题"
}
```

部署校验（`D-07`，任一不满足返回 422）：

- 审批存在、类型为 `deploy`、`decision = approved`、未过期。
- 审批 `scope.environment == environment` 且 `scope.commit == commit`。
- 目标 Commit 已合入目标分支（避免部署未合入代码）。
- 项目 `permissions.allow_deploy = true` 且平台策略允许。
- 同一环境同一 Commit 无进行中的部署。

### 3.6 Agent 与模型管理

| Method | Path | 功能 | 权限 |
| --- | --- | --- | --- |
| GET | `/agents` | Agent 配置列表（Prompt 版本、工具白名单、模型档位） | 登录用户 |
| GET | `/agents/{agent_type}` | Agent 配置详情 | 登录用户 |
| PUT | `/agents/{agent_type}/config` | 更新 Agent 配置（工具白名单、模型、阈值，需审核） | platform_admin |
| GET | `/agents/{agent_type}/prompts` | Prompt 版本列表 | 登录用户 |
| POST | `/agents/{agent_type}/prompts` | 提交新 Prompt 版本（灰度） | platform_admin |
| GET | `/models` | 模型列表与状态（可用性、单价、隐私级别） | 登录用户 |
| PUT | `/models/routing` | 路由策略配置 | platform_admin |
| GET | `/models/usage` | 用量与成本（按项目/任务/模型） | maintainer / admin |
| PUT | `/projects/{project_id}/budget` | 项目预算设置 | platform_admin |

### 3.7 审计与可观测

| Method | Path | 功能 | 权限 |
| --- | --- | --- | --- |
| GET | `/audit-logs` | 审计查询（按任务、项目、动作、操作者、时间） | platform_admin / maintainer |
| GET | `/metrics/tasks` | 任务指标（状态分布、阶段耗时、失败率） | maintainer |
| GET | `/metrics/costs` | 成本指标（按项目/Agent/模型） | maintainer |
| GET | `/metrics/quality` | 质量指标（定位命中、方案采纳、驳回原因、返工次数） | maintainer |
| GET | `/health` | 健康检查 | 公开（内网） |
| GET | `/ready` | 就绪检查（依赖可用性） | 公开（内网） |

### 3.8 钉钉回调接口

| Method | Path | 功能 |
| --- | --- | --- |
| POST | `/webhooks/dingtalk/messages` | 消息事件接收（群消息、私聊） |
| POST | `/webhooks/dingtalk/cards` | 卡片交互回调（按钮动作） |
| POST | `/webhooks/dingtalk/approvals` | 审批动作回调 |

统一要求：

1. 验签（钉钉签名算法）+ 时间戳防重放（5 分钟窗口）。
2. 以钉钉 `event_id`/`msg_id` 作为幂等键，先查 Redis，再落数据库唯一约束。
3. 回调必须在 3 秒内返回响应；耗时逻辑异步化（入 Redis Streams）。
4. 重复事件返回 `200` + 已处理标记，不产生二次状态变更。

---

## 4. 钉钉适配器接口

### 4.1 结构

```plaintext
DingTalk Adapter
├── Message Handler      接收群消息/私聊、解析 @提及、去重、创建任务
├── Card Handler         发送任务卡片、更新进度、展示分析报告、审批按钮
├── Approval Handler     接收审批动作、校验审批人、回调 approval-service
└── Notification Handler 任务开始/方案待审/任务异常/任务完成 通知
```

### 4.2 消息解析规则

| 项 | 规则 |
| --- | --- |
| 触发 | 群内 @研发助手 或私聊 |
| 项目识别 | 优先解析 `项目：xxx` 显式字段；否则交由 Project Agent 匹配 |
| 约束识别 | 识别「不要修改代码」「只做分析」「不要部署」等约束词，写入任务 `constraints` |
| 附件 | 图片/文件作为附件引用存入任务，不入模型上下文（一期） |
| 去重 | `msg_id` 唯一；同一用户 10 秒内重复内容合并 |

### 4.3 卡片类型

| 卡片 | 触发 | 内容 | 交互 |
| --- | --- | --- | --- |
| 任务已创建 | 任务创建成功 | 任务号、项目、类型、进度列表 | 查看详情 |
| 进度更新 | 状态变更 | 步骤进度（✓ / ● / ○）、当前阶段说明 | 查看详情、取消任务 |
| 方案待审批 | 进入闸门 1 | 方案摘要、影响范围、风险等级、报告链接 | 通过、驳回、补充意见 |
| 代码待审批 | 进入闸门 2 | Diff 摘要、变更文件、测试结论 | 通过、驳回、查看 Diff |
| 部署待审批 | 进入闸门 3 | 环境、Commit、变更摘要、回滚方式 | 通过、驳回 |
| 任务完成 | 终态 | 结论摘要、产物链接（报告/Diff/MR/部署记录） | 查看报告 |
| 任务异常 | 失败/阻塞 | 原因、建议动作 | 补充信息、查看详情 |

卡片更新策略：进度卡片按状态变更推送（同一任务卡片更新而非新建，避免刷屏）；高频状态变化做节流（同一任务最小更新间隔 5 秒）。

### 4.4 审批动作幂等

```mermaid
sequenceDiagram
    participant DT as 钉钉
    participant AD as Adapter
    participant RD as Redis
    participant AP as approval-service
    participant PG as PostgreSQL

    DT->>AD: 审批动作（event_id）
    AD->>AD: 验签 + 时间戳校验
    AD->>RD: SETNX ding:evt:{event_id}
    alt 已存在
        AD-->>DT: 200（已处理）
    else 首次
        AD->>AP: 调用审批 API（Idempotency-Key=event_id）
        AP->>PG: 插入 approvals（唯一键兜底）
        PG-->>AP: 成功 / 唯一冲突
        AP-->>AD: 结果
        AD-->>DT: 200（处理成功）
    end
```

---

## 5. 数据保留与清理

| 数据 | 保留期 | 清理方式 |
| --- | --- | --- |
| 任务、方案、审批、部署记录 | 长期 | 不清理 |
| 审计日志、任务事件 | ≥ 1 年 | 按月分区，超期分区归档后卸载 |
| Agent Run 输入输出 | 180 天 | 超期后仅保留摘要与成本字段 |
| Worktree 与产物 | 7 天（可配置） | 定时任务清理，清理前确认任务已终态 |
| 索引缓存、向量数据 | 随项目生命周期 | 项目禁用或分支删除时清理 |
| 钉钉原始事件 | 30 天 | 超期清理，保留去重键至 7 天 |

---

## 6. 待补充设计

| 项 | 说明 | 计划 |
| --- | --- | --- |
| 评测数据集表 | 存储历史问题样本、期望结论、评测结果 | 与 05 计划 P7 质量基线一并设计 |
| 通知与订阅表 | 多渠道通知配置（钉钉/邮件） | 二期 |
| 项目级 Prompt 覆盖表 | 项目级 Prompt 版本与审核 | 二期（一期用配置文件 + 审核流程） |
| 细粒度环境授权表 | 环境级部署授权矩阵 | 一期用 `project_members.scopes`，规模扩大后独立建表 |
