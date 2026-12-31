# ai-automated-workflow

企业研发自动化中枢（Enterprise Dev Agent，EDA）

当前状态：**P2 分析 + P3 方案审批开发中**。控制台提供项目管理、创建与启动任务、事件流、分析报告、补充信息和方案审批。Worker 执行索引、分析与设计。通过方案不会写代码、合并或部署。钉钉接入、独立审批意见接口与真实样本评测尚未完成。

## 设计文档

| 文档 | 内容 |
| --- | --- |
| [01 系统详细设计](docs/01-系统详细设计.md) | 目标与范围、总体架构、模块职责、任务状态机、项目上下文与快照、权限安全、模型路由、可观测性、设计决策与待确认事项 |
| [02 Agent 与工具协议](docs/02-Agent与工具协议.md) | Agent 体系、Prompt 与输出 Schema、工具网关协议、审批闸门、模型路由与禁止行为清单 |
| [03 数据模型与 API 设计](docs/03-数据模型与API设计.md) | 14 张表 DDL 与约束、REST API 规格、钉钉适配器接口、数据保留策略 |
| [04 工程结构与实现规范](docs/04-工程结构与实现规范.md) | Monorepo 结构、分层规范、LangGraph 编排实现、工具网关、上下文引擎、沙箱、前端、测试、CI/CD、部署 |
| [05 开发计划](docs/05-开发计划.md) | 阶段划分与任务拆解、依赖与并行、验收标准与质量基线、风险应对、交付清单 |

## 目录结构

```plaintext
apps/api        FastAPI 应用（路由分组、鉴权、审计、指标）
apps/web        Vue3 + TypeScript + Element Plus 研发工作台
packages        公共能力：配置、错误、上下文、权限、Schema、数据访问层
services        业务服务、编排与可观测；worker.py 领取任务阶段和索引请求
migrations      Alembic 迁移，使用 upgrade head 升至当前版本
tests           单元测试与集成测试（集成测试需要 Docker）
docker          api / worker 镜像构建文件
```

## 本地启动

先在仓库根目录将 `.env.example` 复制为 `.env`（已有文件不要覆盖）。示例仅限本机开发。需要 Docker Compose v2、Node 22。两种后端启动方式二选一：

**容器后端**：`docker compose up -d --build`。共用一个 Python 镜像，先迁移，再启动 API 和 Worker。`docker compose logs -f migrate api worker` 查看进度。修改 `configs/` 后重新构建。开发服务仅映射到 127.0.0.1。构建时安装 `git` 与 `ripgrep` 默认使用阿里云 Debian 镜像；网络环境不同时可在 `.env` 设置 `EDA_APT_MIRROR` 为可访问的镜像地址（如 `https://mirrors.tuna.tsinghua.edu.cn`）。

**宿主机开发**：另需 Git、ripgrep（`rg`）、uv、Python 3.11 或 3.12。以下命令在仓库根目录执行。宿主机 5432 端口已被其他 PostgreSQL 占用时，在 `.env` 设置 `EDA_POSTGRES_PORT`（如 `15432`）并同步修改 `EDA_DB_DSN` 端口：

```bash
uv sync --frozen --group dev
docker compose up -d --wait postgres redis qdrant
uv run alembic upgrade head
uv run uvicorn apps.api.main:app --reload
# 另开一个终端，工作目录仍为仓库根目录
uv run python -m services.worker
```

**Windows 本地检索**：用 `where.exe rg` 检查 `rg.exe` 是否在 PATH 中。Git Bash 的同名函数不能供 Python 子进程使用。若已安装但不在 PATH，可在本地 `.env` 中设置 `EDA_RIPGREP_BIN="C:/Tools/ripgrep/rg.exe"`（替换为实际绝对路径），API、Worker 和测试都会读取。容器使用镜像内的 `/usr/bin/rg`，不依赖宿主机路径。

**前端**：在第三个终端执行 `cd apps/web`、`npm ci`、`npm run dev`。访问 `http://127.0.0.1:5173`，API 文档在 `http://127.0.0.1:8000/docs`。

### 第一次使用

1. 开发模式登录需 `EDA_AUTH_DEV_MODE=true` 且非生产环境。新账号默认为 developer；项目配置需要由平台管理员审核，方案需项目 approver 或平台管理员审批，请预先安排管理员账号。
2. 在项目管理中登记 GitLab 仓库、分支和审批人。表单生成配置时默认只使用本地模型；代码目录不在默认范围时调整高级 YAML。Git 只读凭证通过环境变量提供。提交人审核前可在项目列表看到自己的申请，配置被驳回后可直接在原项目修改并重新提交。
3. `configs/models.yaml` 当前启用了内网 OpenAI 兼容端点上的 `deepseek-v4-flash`（`high` 档，`local: true`）。在 `.env` 中配置 `EDA_MODEL_API_BASE`（例如 `http://172.20.62.200:8081/v1`）和 `EDA_MODEL_API_KEY`，模型网关会将其传给 LiteLLM 的 `api_base` / `api_key`；密钥只由环境注入，切勿在仓库或配置文件中保存。`no_egress` 项目只选择 `local: true` 的模型。API 与 Worker 需使用相同配置。未配置时可先使用测试中的脚本化模型验证逻辑。
4. 进入研发任务，创建并启动。只有平台管理员、项目维护者或任务创建者可以启动、取消与恢复任务；新建任务时只列出当前用户具有维护者或开发者角色的已生效项目。若状态持续不变，先确认 Worker 已启动且与 API 连接同一数据库。报告与审批分别在任务详情和审批中心查看。

### 执行与恢复边界

- PostgreSQL 任务状态是持久工作队列；Worker 按项目加事务锁，分别提交上下文、分析及方案与审批单。手动索引请求写入 `project_indexes` 的 `sync` 类型。无需额外迁移。启动 Worker 前检查旧库中待执行的 `context_loading`、`analyzing`、`designing` 任务。
- 进程重启后复用已提交的阶段结果，未提交阶段可能重试，包括已发送的模型请求。取消阻止后续状态推进，不保证撤回已发出的模型请求。SSE 基于数据库增量读取，不依赖 Redis 广播。
- 方案驳回后复用同一快照的分析结果，连续第三次驳回转人工补充。审批时重新检查基线、配置与索引版本，过期则暂停。恢复时重新同步并分析。旧版本没有配置绑定或分析记录的快照需重新分析。
- 索引记录包含范围规则指纹；`context` 的包含或忽略规则变化但 Commit 未变时会自动全量重建索引。阶段失败回滚不丢失已产生的工具审计；分析期间快照失效会暂停任务并提示重新分析。
- 预算按输入字节与消息开销保守预估，按提供方实际返回的用量累计；这不是提供方计费硬上限。

## 质量检查

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest

cd apps/web
npm run lint
npm run type-check
npm run build
```

## 基线说明

- 一期平台策略默认关闭写、合并、部署能力（`EDA_POLICY_ALLOW_*=false`）。
- 业务路由已按接口设计注册骨架，未实现部分返回 `501 NOT_IMPLEMENTED`，并在响应中标明所属开发阶段。
- PostgreSQL 集成测试（含 API → Worker → 审批返工）在本机使用临时 Docker 容器；无 Docker 时会跳过。GitLab CI 使用专用临时 PostgreSQL 服务，包含降级测试，禁止连接开发或生产数据库。
- Windows 缺少符号链接创建权限（错误 1314）时，仅跳过真实符号链接用例；其他文件读取和越界检查照常运行。
- 运行 `uv run pytest -rs` 检查跳过原因。`tests/integration/test_mvp_loop.py` 使用本地临时 Git 仓库和模拟模型，不需要 Docker 或真实模型密钥。
