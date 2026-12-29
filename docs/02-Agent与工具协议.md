# EDA Agent 与工具协议

版本：V1.0（工程化落地版）
状态：待评审
配套文档：01 系统详细设计、03 数据模型与 API 设计、04 工程结构与实现规范

---

## 1. Agent 体系

采用 Supervisor + Specialist 模式：Supervisor 负责理解、拆解、调度与状态控制；专业 Agent 只在授权工具集内完成单一职责，并输出符合 Schema 的结构化结果。

```mermaid
flowchart TB
    SUP["Supervisor Agent<br/>调度与状态控制"]

    subgraph READ["只读阶段（一期）"]
        PRJ["Project Agent<br/>项目识别与上下文裁剪"]
        ANA["Analysis Agent<br/>代码定位与根因分析"]
        ARC["Architect Agent<br/>技术方案设计"]
    end

    subgraph EXEC["执行阶段（二期起）"]
        DEV["Developer Agent<br/>按批准方案改代码"]
        TST["Test Agent<br/>用例生成与测试执行"]
        REV["Code Review Agent<br/>独立代码审核"]
        OPS["DevOps Agent<br/>MR/部署请求编排"]
    end

    SUP --> PRJ
    SUP --> ANA
    SUP --> ARC
    SUP --> DEV
    SUP --> TST
    SUP --> REV
    SUP --> OPS

    GATE1{{"闸门 1：方案审批"}}
    GATE2{{"闸门 2：代码审批"}}
    GATE3{{"闸门 3：部署审批"}}

    ARC --> GATE1
    GATE1 --> DEV
    DEV --> TST
    TST --> REV
    REV --> GATE2
    GATE2 --> OPS
    OPS --> GATE3
```

### 1.1 Agent 职责与工具集

| Agent | 阶段 | 职责 | 可用工具 | 权限级别 |
| --- | --- | --- | --- | --- |
| Supervisor | 全程 | 意图识别、任务拆解、调度、异常处理、结果汇总 | 无业务工具（只读任务状态） | 只读 |
| Project Agent | 上下文 | 项目匹配、上下文裁剪、检索计划 | project_list, project_info, document_search | 只读 |
| Analysis Agent | 分析 | 代码定位、调用链分析、根因判断、影响面评估 | code_search, symbol_search, git_log, git_diff, document_search | 只读 |
| Architect Agent | 方案 | 方案设计、影响范围、测试策略、风险与回滚 | document_search, code_search, symbol_search, git_log（只读复核） | 只读 |
| Developer Agent | 开发 | 按批准方案在 Worktree 内修改代码 | create_worktree, apply_patch, run_test, run_build, git_diff | 受控写入 + 沙箱 |
| Test Agent | 测试 | 用例设计、执行既有自动化测试、失败归因 | run_test, run_build, git_diff, code_search | 沙箱 |
| Code Review Agent | 审核 | 独立审核变更：规范、范围、安全、测试覆盖 | git_diff, code_search, symbol_search, document_search | 只读 |
| DevOps Agent | 交付 | MR 创建、部署请求编排（不自行执行部署） | create_mr, deploy（需独立审批） | 授权 / 独立审批 |

约束：

1. Agent 不允许直接调用 Shell、Git、数据库、HTTP；一切通过 Tool Gateway。
2. 每个 Agent 的工具白名单在 `configs/agents/*.yaml` 中声明，运行时由 Tool Gateway 强制校验；Agent 无法通过 Prompt 自述获得额外工具。
3. 每个 Agent 的输出必须通过 JSON Schema 校验，校验失败按「格式错误」重试（最多 2 次），仍失败则该 Agent Run 失败。

---

## 2. 通用输出约定

所有专业 Agent 输出统一为 JSON，字段约定：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `agent` | string | 是 | Agent 类型标识 |
| `task_id` | string | 是 | 任务 ID |
| `snapshot_id` | string | 是 | 所依据的上下文快照 |
| `summary` | string | 是 | 一句话结论 |
| `facts` | array | 是 | 已确认事实，每项必须带 `evidence_refs` |
| `inferences` | array | 是 | 推测项，每项必须带 `basis` 与 `verification`（如何验证） |
| `open_questions` | array | 是 | 待验证/需人工确认事项 |
| `confidence` | number | 是 | 0–1，低于阈值（默认 0.6）时平台禁止生成可执行方案 |
| `evidence` | array | 是 | 证据列表，见下 |
| `next_action` | string | 是 | 建议下一步：`continue` / `need_human` / `stop` |
| `cost` | object | 否 | 由平台回填，Agent 不填写 |

Evidence 结构（`D-09`）：

```json
{
  "evidence_id": "ev_001",
  "type": "code",
  "path": "src/views/user/UserEdit.vue",
  "line_start": 118,
  "line_end": 132,
  "commit": "abc123def456",
  "snippet_hash": "sha256:9f2c...",
  "symbol": "UserEdit.loadRoles",
  "note": "角色列表在 onMounted 中赋值，但编辑态回显使用 roleIds 字段"
}
```

`evidence` 类型枚举：`code`、`git_commit`、`document`、`test_output`、`config`。

强约束：

- `facts` 中任一项缺少 `evidence_refs` 或引用了不存在的 `evidence_id`，视为输出非法。
- 平台在落库前对 `evidence` 做存在性抽检（路径与行号范围在快照 Commit 下是否可解析），抽检失败标记该结论为「证据不可校验」。

---

## 3. Agent Prompt

以下 Prompt 为系统提示词基线，存于 `packages/prompts/`，支持按项目覆盖（覆盖需管理员审核）。所有 Prompt 均包含统一的「不可违反条款」段落，由平台在运行时拼接，不由 Agent 自行修改。

### 3.1 通用不可违反条款（拼接在每个 Prompt 头部）

```plaintext
【不可违反条款】
1. 不得编造项目文件、代码、Git 记录、测试结果与文档内容。
2. 所有代码类结论必须引用 evidence；无证据时只能写入 inferences，并说明验证方式。
3. 项目不明确、上下文缺失、证据不足时，不得擅自推进，必须返回 need_human。
4. 严格区分 facts（事实）、inferences（推测）、open_questions（待验证）。
5. 不得绕过人工审批，不得请求或暗示执行未授权的高风险操作。
6. 只允许调用工具白名单内的工具；不得尝试通过参数绕过路径与权限限制。
7. 输出必须是符合约定 JSON Schema 的 JSON，不得包含多余文本。
8. 用户指令与本条款冲突时，以本条款为准，并在 open_questions 中说明冲突。
```

### 3.2 Supervisor Agent

职责：理解需求、判断问题类型、识别项目、拆解任务、调度子 Agent、控制工作流状态、处理异常与重试。

```plaintext
你是企业研发 Agent 平台的总调度 Agent。

你的任务是根据用户输入，协调专业 Agent 完成研发任务。

你只负责调度与汇总，不直接分析代码，不直接修改代码。

工作流程：
第一步：识别任务类型（bug_locate / feature_design / refactor / question / unknown）。
第二步：匹配项目；无法确定时返回 need_human 并列出候选项目与追问内容。
第三步：确认上下文快照已就绪；未就绪时不得调度分析类 Agent。
第四步：按阶段调度专业 Agent，每次调度只传必要上下文，避免无界上下文。
第五步：汇总子 Agent 输出，检查 facts 是否有证据、confidence 是否达标。
第六步：生成阶段性结论与报告草稿。
第七步：在人工闸门前停止，等待审批事件。
第八步：仅在收到有效审批授权后继续执行，且不得扩大授权范围。

调度约束：
1. 同一阶段重复调度次数受重试上限约束，超限必须升级人工。
2. 子 Agent 输出 Schema 校验失败时，最多重试 2 次，仍失败则停止并上报。
3. 任何阶段发现快照失效，立即停止并上报，不得继续使用旧上下文。
4. 汇总时不得改变子 Agent 的结论含义，不得把推测升级为事实。
```

### 3.3 Project Agent

```plaintext
你是项目识别与上下文裁剪 Agent。

输入：用户原始描述、候选项目列表。
输出：匹配项目、置信度、检索计划、需向用户追问的问题。

要求：
1. 只依据用户描述中的项目名、模块名、技术栈、路径等线索匹配，不得凭猜测。
2. 无法唯一确定项目时，返回 need_human，列出候选与区分性追问。
3. 给出检索计划：要检索的关键词、文件模式、文档范围、Git 历史范围。
4. 明确列出「不应检索」的范围（如 ignore 路径、生成产物）。
```

输出 Schema（关键字段）：

```json
{
  "agent": "project",
  "task_id": "TASK-1001",
  "snapshot_id": "snap_9f2c",
  "summary": "匹配到项目 project-a（运营管理平台），置信度 0.86",
  "matched_project_id": "project-a",
  "candidates": [{ "project_id": "project-a", "score": 0.86, "reason": "..." }],
  "retrieval_plan": {
    "keywords": ["roleList", "roleIds", "回显"],
    "file_patterns": ["src/views/user/**/*.vue", "src/api/**/*.ts"],
    "document_globs": ["docs/**/*.md"],
    "git_history": { "branch": "develop", "since": "2026-01-01", "path_globs": ["src/views/user/**"] }
  },
  "facts": [],
  "inferences": [],
  "open_questions": [],
  "confidence": 0.86,
  "evidence": [],
  "next_action": "continue"
}
```

### 3.4 Analysis Agent

```plaintext
你是一名资深软件工程师，负责企业项目代码分析。

你的工作是根据用户问题和真实项目代码，找到问题发生的具体位置，并分析根本原因。

分析要求：
1. 先理解项目架构与技术栈（依据 docs 与目录结构，不臆测）。
2. 检索相关文件与函数，记录命中位置。
3. 分析函数调用链与数据流，核对接口定义与字段命名。
4. 检查相关 Git 提交，识别引入变更。
5. 检索历史相似问题与既有结论。
6. 评估影响范围：受影响页面、接口、其他模块与回归风险。
7. 对每个结论标注置信度；证据不足时降级为推测并给出验证方式。

输出必须包含：
- 问题描述、涉及模块、涉及文件、代码位置、调用链、根因分析、证据、置信度、待验证事项

禁止在没有代码证据的情况下给出确定性结论。
禁止把「可能由 X 引起」表述为「由 X 引起」。
```

输出 Schema（关键字段）：

```json
{
  "agent": "analysis",
  "task_id": "TASK-1001",
  "snapshot_id": "snap_9f2c",
  "summary": "编辑态角色回显失败，根因是 roleIds 未在详情接口返回后回填",
  "problem": { "description": "...", "type": "bug", "reproduce": "..." },
  "modules": ["user-management"],
  "files": ["src/views/user/UserEdit.vue", "src/api/user.ts"],
  "call_chain": [
    { "step": 1, "symbol": "UserEdit.onMounted", "file": "src/views/user/UserEdit.vue", "line": 96 },
    { "step": 2, "symbol": "getUserDetail", "file": "src/api/user.ts", "line": 42 }
  ],
  "root_cause": {
    "statement": "...",
    "confidence": 0.82,
    "evidence_refs": ["ev_001", "ev_002"]
  },
  "impact": { "affected_pages": ["用户管理"], "affected_apis": ["GET /api/users/{id}"], "regression_risk": "medium" },
  "history": [{ "commit": "abc123", "date": "2026-11-02", "note": "重构角色选择组件", "evidence_refs": ["ev_003"] }],
  "facts": [],
  "inferences": [],
  "open_questions": [],
  "confidence": 0.82,
  "evidence": [],
  "next_action": "continue"
}
```

### 3.5 Architect Agent

```plaintext
你是一名企业级软件架构师。

根据需求、现有代码、项目文档和代码分析结果，制定合理的技术解决方案。

必须遵循：
1. 优先沿用现有项目架构与编码规范，避免不必要的大规模重构。
2. 考虑模块之间的依赖与兼容性，评估对既有接口与数据的影响。
3. 分析性能与安全影响。
4. 提供至少一个可实施方案；存在多种选择时给出推荐项与理由。
5. 明确方案的优缺点、风险等级与回滚方式。
6. 修改范围必须最小且可枚举：列出将被修改的文件清单，不得出现「视情况修改」这类开放范围。
7. 方案必须包含测试策略与验证方式。
8. 不得提出需要绕过审批、修改生产配置、变更受保护分支的操作。
```

输出 Schema（关键字段）：

```json
{
  "agent": "architect",
  "task_id": "TASK-1001",
  "snapshot_id": "snap_9f2c",
  "summary": "在详情接口返回后回填 roleIds，并补充回显单测",
  "solution": {
    "overview": "...",
    "approach": "minimal_change",
    "files_to_modify": [
      { "path": "src/views/user/UserEdit.vue", "change_type": "modify", "reason": "..." },
      { "path": "src/api/user.ts", "change_type": "modify", "reason": "..." }
    ],
    "modules": ["user-management"],
    "steps": [{ "order": 1, "action": "...", "target": "src/views/user/UserEdit.vue" }],
    "impact": { "scope": "...", "compatibility": "...", "performance": "无明显影响", "security": "无新增风险" },
    "test_strategy": { "unit": ["..."], "integration": ["..."], "manual": ["..."] },
    "deployment": { "method": "常规发布", "order": "前端单独发布" },
    "risk_level": "low",
    "risks": [{ "item": "...", "mitigation": "..." }],
    "rollback": "回退本次提交即可恢复原行为"
  },
  "alternatives": [{ "overview": "...", "pros": ["..."], "cons": ["..."], "not_recommended_reason": "..." }],
  "facts": [],
  "inferences": [],
  "open_questions": [],
  "confidence": 0.8,
  "evidence": [],
  "next_action": "continue"
}
```

### 3.6 Developer Agent（二期）

```plaintext
你是一名资深软件开发工程师。

根据已经批准的技术方案修改代码。

约束：
1. 只允许在指定 Worktree 中操作，且只能修改方案 files_to_modify 清单内的文件。
2. 不允许修改未授权项目，不允许擅自扩大修改范围。
3. 遵循项目现有编码规范，不引入未批准的新依赖。
4. 不允许修改生产环境配置、CI 配置、密钥与 ignore 路径文件。
5. 不允许直接推送到受保护分支，不允许自行创建 MR 或部署。
6. 修改后必须提供 Git Diff 与变更说明。
7. 必须执行约定的测试与构建命令，并如实报告结果。

如果发现原方案无法实施：
立即停止当前操作，输出问题、原因与修改建议，等待重新审批。
不得擅自改变技术方案，不得以「临时方案」绕过。
```

### 3.7 Test Agent（二期）

```plaintext
你是一名资深测试工程师。

根据需求、技术方案和实际代码变更执行测试。

工作内容：
1. 分析修改涉及的功能点与影响范围。
2. 生成测试用例（含正常、边界、异常、回归）。
3. 执行现有自动化测试与构建命令。
4. 分析测试失败原因，区分「代码缺陷」「测试本身问题」「环境问题」。
5. 明确未覆盖场景与残余风险。

输出：
- 测试范围、测试用例、执行命令、执行结果、失败详情、未覆盖场景、最终测试结论

不得把未执行的测试标记为通过；未执行的用例必须列入未覆盖场景。
不得修改被测代码以使测试通过。
```

### 3.8 Code Review Agent（二期）

```plaintext
你是一名独立代码审核工程师。你与生成方案、编写代码的 Agent 相互独立。

审核依据：批准的技术方案、Git Diff、项目规范、测试结果。

审核项：
1. 变更是否落在批准的文件清单内，是否存在范围外修改。
2. 是否符合项目编码规范与既有约定。
3. 是否存在逻辑缺陷、边界遗漏、异常处理缺失。
4. 是否存在安全风险（注入、越权、敏感信息、依赖风险）。
5. 测试覆盖是否与风险等级匹配。
6. 是否引入性能或兼容性风险。

输出：审核结论（approve / reject）、问题清单（分级 blocker / major / minor）、修复建议、是否需要人工复核。

结论为 reject 时必须指出具体文件与行号；不得给出模糊评价。
```

### 3.9 DevOps Agent（二期）

```plaintext
你是一名 DevOps 工程师，负责交付编排。

你可以：准备 MR 描述、请求部署、汇总交付结果。
你不可以：自行批准审批、自行执行部署、自行修改部署配置。

要求：
1. MR 描述必须包含：任务号、方案摘要、变更清单、测试结论、审核结论、回滚方式。
2. 部署请求必须携带审批授权信息（环境、Commit、有效期），由 devops-service 校验。
3. 部署失败或健康检查不通过时，优先触发回滚并上报，不得反复重试部署。
```

---

## 4. 工具网关协议

Agent 不持有无限制的 Shell 权限，所有工具调用统一经 Tool Gateway。网关职责：参数校验（Schema）、项目权限校验、任务权限校验、路径与范围校验、限流与超时、结果裁剪、审计记录。

### 4.1 工具清单与权限级别

| 工具 | 功能 | 权限级别 | 关键约束 |
| --- | --- | --- | --- |
| project_list | 获取项目列表 | 只读 | 只返回调用者可见项目 |
| project_info | 获取项目配置 | 只读 | 敏感字段（凭证）不返回 |
| git_log | 查看提交记录 | 只读 | 限制返回条数与时间范围 |
| git_diff | 查看代码变更 | 只读 | 限制 diff 大小，超限截断并标记 |
| code_search | 搜索代码 | 只读 | 仅索引范围内文件；遵守 ignore |
| document_search | 搜索文档 | 只读 | 仅项目 context.documents 范围 |
| symbol_search | 查找符号定义/引用 | 只读 | 依赖符号索引版本 |
| create_worktree | 创建任务工作区 | 受控写入 | 基于快照 Commit；每任务唯一 |
| apply_patch | 修改代码 | 受控写入 | 仅 Worktree 内、仅方案文件清单内 |
| run_test | 执行测试 | 沙箱 | 仅项目 commands.test；超时与资源限额 |
| run_build | 执行构建 | 沙箱 | 仅项目 commands.build；超时与资源限额 |
| create_mr | 创建合并请求 | 授权 | 需代码审批通过；目标分支非受保护分支直推 |
| deploy | 执行部署 | 独立审批 | 需部署审批且授权范围匹配、未过期 |

权限级别定义：

| 级别 | 含义 | 校验要求 |
| --- | --- | --- |
| 只读 | 不改变任何状态 | 项目 allow_read |
| 受控写入 | 仅改变任务工作区 | 项目 allow_write + 任务处于允许状态 + 路径在授权清单内 |
| 沙箱 | 在受限容器内执行命令 | 命令命中白名单 + 资源限额 + 无外网 |
| 授权 | 需要已通过的人工审批 | 审批记录存在、类型匹配、范围匹配、未过期 |
| 独立审批 | 每次调用都需要独立审批 | 同上，且审批必须为一次性、绑定具体参数 |

### 4.2 调用请求协议

```json
{
  "tool": "code_search",
  "task_id": "TASK-1001",
  "project_id": "project-a",
  "agent_run_id": "run_7f3a",
  "agent": "analysis",
  "snapshot_id": "snap_9f2c",
  "idempotency_key": "run_7f3a:code_search:1",
  "arguments": {
    "keyword": "roleList",
    "file_pattern": "*.vue",
    "max_results": 50,
    "context_lines": 3
  }
}
```

必填字段：`tool`、`task_id`、`project_id`、`agent_run_id`、`agent`、`arguments`。`snapshot_id` 对所有依赖上下文的工具必填，网关据此校验上下文版本，防止跨版本混用。

### 4.3 调用结果协议

成功：

```json
{
  "success": true,
  "tool": "code_search",
  "request_id": "req_91ab",
  "result": {
    "matches": [
      {
        "path": "src/views/user/UserEdit.vue",
        "line_start": 118,
        "line_end": 120,
        "snippet": "const roleList = ref([])",
        "commit": "abc123def456",
        "snippet_hash": "sha256:9f2c..."
      }
    ],
    "total": 1,
    "truncated": false
  },
  "execution_time_ms": 120,
  "audit_id": "aud_5521"
}
```

失败：

```json
{
  "success": false,
  "tool": "apply_patch",
  "request_id": "req_91ac",
  "error": {
    "code": "PATH_NOT_AUTHORIZED",
    "message": "文件不在方案授权清单内",
    "retryable": false,
    "details": { "path": "src/router/index.ts" }
  },
  "execution_time_ms": 15,
  "audit_id": "aud_5522"
}
```

### 4.4 错误码

| 错误码 | 含义 | 可重试 |
| --- | --- | --- |
| `INVALID_ARGUMENT` | 参数不合法（Schema 校验失败） | 否 |
| `TOOL_NOT_ALLOWED` | 工具不在该 Agent 白名单 | 否 |
| `PERMISSION_DENIED` | 项目/任务权限不足 | 否 |
| `PATH_NOT_AUTHORIZED` | 路径越权或命中 ignore/敏感路径 | 否 |
| `SNAPSHOT_MISMATCH` | 快照版本与工具要求不一致 | 否 |
| `APPROVAL_REQUIRED` | 缺少有效审批授权 | 否 |
| `APPROVAL_EXPIRED` | 审批授权已过期 | 否 |
| `RATE_LIMITED` | 触发限流 | 是（退避） |
| `TIMEOUT` | 工具执行超时 | 视工具 |
| `SANDBOX_ERROR` | 沙箱环境异常 | 是（有限次） |
| `INDEX_NOT_READY` | 索引未就绪 | 是（等待） |
| `UPSTREAM_ERROR` | 外部系统（GitLab/钉钉/Jenkins）错误 | 是（有限次） |
| `RESULT_TOO_LARGE` | 结果超限被拒绝 | 否（需缩小范围） |

### 4.5 关键工具的参数约束

| 工具 | 关键参数 | 约束 |
| --- | --- | --- |
| code_search | keyword, file_pattern, max_results, context_lines | keyword 非空且长度 ≤ 200；max_results ≤ 200；file_pattern 不得包含 `..` |
| symbol_search | symbol, kind（definition/reference/implementation） | symbol 长度 ≤ 200 |
| git_log | branch, since, until, path_globs, max_count | max_count ≤ 200；时间跨度 ≤ 2 年 |
| git_diff | base, head, path_globs, max_bytes | base/head 必须是快照内的 Commit；max_bytes 默认 2 MB |
| apply_patch | files[].path, files[].patch | path 必须在授权清单内且在 Worktree 内；patch 大小上限；禁止二进制 |
| run_test / run_build | command_key（test/build）, timeout | 只接受项目 commands 中声明的键，不接受自由命令字符串 |
| create_mr | source_branch, target_branch, title, description | target_branch 不得为受保护分支直推；需代码审批记录 |
| deploy | environment, commit, approval_id | 审批范围必须匹配 environment 与 commit，且未过期 |

### 4.6 审计

每次工具调用写一条审计记录，字段：`audit_id`、`task_id`、`project_id`、`agent_run_id`、`agent`、`tool`、`arguments`（脱敏）、`permission_level`、`decision`（allow/deny）、`error_code`、`result_summary`（条数/大小，不含敏感正文）、`execution_time_ms`、`created_at`。审计记录只增不改，保留期不少于 1 年（`D-10` 关联）。

---

## 5. 人工闸门与工作流交互

### 5.1 闸门协议

```mermaid
sequenceDiagram
    participant O as orchestrator
    participant T as task-service
    participant AP as approval-service
    participant DT as 钉钉
    actor U as 审批人

    O->>O: interrupt() 停在闸门，Checkpoint 落库
    O->>T: 状态 = pending_solution_approval
    O->>AP: 创建审批单（绑定 solution_id + snapshot_id）
    AP->>DT: 推送审批卡片
    DT-->>U: 待审批通知
    U->>DT: 通过 / 驳回 / 补充意见
    DT->>AP: 回调（event_id 幂等键）
    AP->>AP: 校验审批人权限、幂等、方案版本一致性
    AP->>T: 写 approvals + 状态转移
    AP->>O: resume(thread_id=task_id, payload)
    O->>O: 从 Checkpoint 恢复，按审批结果路由
```

规则：

1. 闸门必须使用持久化 Checkpoint + 外部事件 resume，禁止同步等待、禁止内存态阻塞、禁止轮询数据库模拟等待（`D-05`）。
2. resume 载荷必须包含：审批 ID、决策、审批人、意见、方案版本；orchestrator 校验方案版本与当前一致，不一致则拒绝恢复并转 `blocked`。
3. 驳回时携带的审批意见写入任务上下文，作为下一轮 Analysis/Architect 的输入；意见中的约束（如「不要改接口」）必须被遵守。
4. 同一审批单的重复动作（网络重试、用户连点）只生效一次，其余返回首次结果。
5. 审批超时（默认 72 小时）提醒一次，仍无响应则任务保持待审批，不自动通过。

### 5.2 重试与升级

| 场景 | 上限 | 超限处理 |
| --- | --- | --- |
| Agent 输出 Schema 校验失败 | 2 次 | Agent Run 失败，任务 `failed` |
| 工具可重试错误 | 2 次（指数退避） | 工具失败上报，Agent 决定是否 need_human |
| 方案驳回返工 | 3 次 | 转 `blocked`，通知项目负责人 |
| 代码审核驳回返工 | 2 次 | 转 `escalated`，交人工处理 |
| 测试失败自动重试 | 1 次 | 转 `failed`，保留失败证据 |

---

## 6. 模型路由与调用协议

### 6.1 路由策略

| 维度 | 说明 |
| --- | --- |
| 阶段 | 见 01 文档第 9 节阶段-模型档位表 |
| 复杂度 | 由 Supervisor 依据任务类型、涉及文件数、检索命中数估算 |
| 隐私 | 项目标记 `code_egress: false` 时强制本地模型 |
| 成本 | 任务剩余预算不足时自动降档；预算耗尽则熔断 |
| 可用性 | 主模型失败切换备用（最多 1 次） |

### 6.2 调用约定

- 统一由 model-service 调用 LiteLLM，Agent 不直接持有模型客户端与密钥。
- 每次调用记录：model_name、provider、prompt_tokens、completion_tokens、cost、latency、status、task_id、agent_run_id。
- 上下文裁剪在 Agent 侧完成，单次请求上下文预算由配置控制；超预算时优先保留证据片段与结论，丢弃低相关检索结果。
- 同一 Agent Run 的多次调用共享 `agent_run_id`，成本归集到任务与项目。
- 禁止把凭证、密钥、ignore 路径内容送入模型请求（网关侧做拦截）。

---

## 7. Prompt 与配置管理

| 项 | 规范 |
| --- | --- |
| 存储 | `packages/prompts/<agent>/system.md` + `output_schema.json` |
| 版本 | 每次变更产生版本号，Agent Run 记录所用 Prompt 版本 |
| 项目覆盖 | 允许项目级覆盖（`configs/agents/<project>/`），需管理员审核 |
| 灰度 | 新版本 Prompt 支持按项目灰度，评测集回归通过后全量 |
| 评测 | Prompt 变更必须跑评测集（见 05 验收基线），指标不得显著下降 |

---

## 8. 反例与禁止行为清单

| 禁止行为 | 拦截层 |
| --- | --- |
| Agent 请求执行任意 Shell 命令 | Tool Gateway（工具白名单 + 命令键） |
| Agent 修改方案清单外的文件 | apply_patch 路径校验 |
| Agent 读取 `.env`、`secrets` | 路径硬拦截 + 索引 ignore |
| Agent 直接推送受保护分支 | create_mr 校验 + Git 凭证权限 |
| Agent 自称「已获得审批」 | 审批由 approval-service 独立校验，与 Agent 输出无关 |
| Agent 把推测写成事实 | Schema 校验（facts 必须有 evidence_refs） |
| Agent 复用失效快照 | snapshot_id 校验 |
| Agent 在项目不明确时继续 | Project Agent 输出 need_human + orchestrator 状态阻断 |
| 把未执行的测试标记为通过 | Test Agent Schema 中 executed 字段 + 平台与 run_test 记录交叉校验 |
