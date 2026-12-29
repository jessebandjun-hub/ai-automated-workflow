# ai-automated-workflow

企业研发自动化中枢（Enterprise Dev Agent，EDA）

当前状态：**P0 工程基线 + P1 项目接入与上下文引擎**（工程骨架、数据库、鉴权、审计、可观测、前端骨架；项目注册/审核/版本化与成员、Git 集成、代码/符号/文档/向量检索、混合检索、增量索引与索引版本、上下文快照、只读工具网关、项目管理前端）。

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
apps/web        Vue3 + TypeScript + Element Plus 控制台骨架
packages        公共能力：配置、错误、上下文、权限、Schema、数据访问层
services        业务服务与可观测；worker.py 为基线进程
migrations      Alembic 迁移（0001_initial 建 14 张表）
tests           单元测试与集成测试（集成测试需要 Docker）
docker          api / worker 镜像构建文件
```

## 本地启动

```bash
cp .env.example .env

# 后端
uv sync --group dev
docker compose up -d postgres redis qdrant
uv run alembic upgrade head
uv run uvicorn apps.api.main:app --reload

# 前端
cd apps/web
npm install
npm run dev
```

访问 `http://127.0.0.1:8000/docs` 查看 OpenAPI，`http://127.0.0.1:5173` 打开控制台。

开发模式登录：`.env` 中 `EDA_AUTH_DEV_MODE=true` 时，可在登录页用钉钉用户 ID + 姓名换取令牌。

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
- 集成测试（迁移升降级、登录与审计写入）依赖 Docker，无 Docker 时自动跳过。
