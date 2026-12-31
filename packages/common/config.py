"""全局配置。启动时校验必填项，缺失即失败。"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

EnvName = Literal["local", "staging", "prod"]
LogFormat = Literal["json", "console"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="EDA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: EnvName = "local"
    log_level: str = "INFO"
    log_format: LogFormat = "json"

    # 数据库
    db_dsn: str = "postgresql+asyncpg://dev_agent:dev_agent@localhost:5432/dev_agent"
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_echo: bool = False

    # Redis / Qdrant
    redis_url: str = "redis://localhost:6379/0"
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: SecretStr = SecretStr("")

    # 上下文引擎（P1）
    repo_cache_dir: str = "cache/git"
    project_mirror_dir: str = "projects"
    agent_config_dir: str = "configs/agents"
    ripgrep_bin: str = "rg"
    git_bin: str = "git"
    git_username: str = "oauth2"
    git_token: SecretStr = SecretStr("")
    gitlab_url: str = ""
    gitlab_token: SecretStr = SecretStr("")
    index_max_file_bytes: int = 1_048_576
    index_batch_size: int = 32

    # 向量化（未配置模型时向量检索降级为仅关键词）
    embedding_model: str = ""
    embedding_dim: int = 1536

    # 上下文快照与工具网关
    snapshot_ttl_hours: int = 72
    tool_rate_limit_per_minute: int = 120
    tool_max_result_bytes: int = 524_288

    # 模型网关（P2）：OpenAI 兼容端点，密钥仅由环境注入
    model_config_file: str = "configs/models.yaml"
    model_timeout_seconds: int = 60
    model_api_base: str = ""
    model_api_key: SecretStr = SecretStr("")

    # 鉴权
    jwt_secret: str = Field(min_length=32, default="change-me-in-production-0000000000")
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 480
    auth_dev_mode: bool = False

    # 平台策略：一期默认关闭写能力
    policy_allow_write: bool = False
    policy_allow_merge: bool = False
    policy_allow_deploy: bool = False

    # 可观测
    metrics_enabled: bool = True
    audit_enabled: bool = True

    @field_validator("jwt_secret")
    @classmethod
    def _reject_default_secret_in_prod(cls, value: str, info: ValidationInfo) -> str:
        env = info.data.get("env")
        if env == "prod" and value.startswith("change-me"):
            raise ValueError("生产环境禁止使用默认 JWT 密钥")
        return value

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
