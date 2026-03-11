"""集中式配置：全部来自环境变量 / .env，禁止在代码中硬编码凭据。"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(PROJECT_ROOT / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---- 应用 ----
    app_env: str = "dev"
    app_name: str = "电商风控系统"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    app_secret_key: str = "dev-only-change-me"
    access_token_ttl_minutes: int = 720
    log_level: str = "INFO"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    api_prefix: str = "/api/v1"

    # ---- 依赖 ----
    postgres_user: str = "risk"
    postgres_password: str = "risk_pass"
    postgres_db: str = "riskdb"
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432
    # 运行时角色：对 audit_logs 只有 INSERT/SELECT，无 UPDATE/DELETE（由数据库强制）
    postgres_app_user: str = "risk_app"
    postgres_app_password: str = "risk_app_pass"
    db_pool_size: int = 20
    db_max_overflow: int = 20
    db_echo: bool = False
    db_connect_timeout: float = 5.0
    db_command_timeout: float = 15.0

    redis_host: str = "127.0.0.1"
    redis_port: int = 6379
    redis_db: int = 0

    kafka_bootstrap: str = "localhost:29092"
    kafka_enabled: bool = True
    kafka_consumer_group: str = "risk-workers"
    kafka_topic_events: str = "risk.events"
    kafka_topic_decisions: str = "risk.decisions"
    kafka_topic_actions: str = "risk.case-actions"

    neo4j_uri: str = "bolt://127.0.0.1:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = "risk_graph_pass"
    graph_enabled: bool = True

    smtp_host: str = "127.0.0.1"
    smtp_port: int = 1025
    smtp_from: str = "risk-control@demo.local"
    challenge_email_enabled: bool = True

    # ---- 演示账号 ----
    seed_reviewer_password: str = "Reviewer@123"
    seed_strategist_password: str = "Strategist@123"
    seed_admin_password: str = "Admin@123"
    seed_business_token: str = "biz-service-token-dev-only"

    # ---- 模型 ----
    model_dir: str = "./var/models"
    active_model_version: str = ""

    # ---- LLM 辅助研判（可选；未配置时功能显式不可用，不做本地降级）----
    llm_enabled: bool = False
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"
    llm_timeout_seconds: int = 30

    # ---- 性能与容量 ----
    decision_latency_budget_ms: int = 300
    feature_cache_ttl_seconds: int = 259200
    idempotency_ttl_seconds: int = 86400

    @field_validator("cors_origins")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @property
    def cors_origin_list(self) -> list[str]:
        raw = self.cors_origins.strip()
        if raw in ("*", ""):
            return ["*"]
        return [o.strip() for o in raw.split(",") if o.strip()]

    @property
    def database_url(self) -> str:
        """运行时连接串（受限角色 risk_app）。"""
        return (
            f"postgresql+asyncpg://{self.postgres_app_user}:{self.postgres_app_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def owner_database_url(self) -> str:
        """DDL / 迁移 / 初始化用连接串（owner 角色）。"""
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def sync_database_url(self) -> str:
        return (
            f"postgresql+psycopg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def redis_url(self) -> str:
        return f"redis://{self.redis_host}:{self.redis_port}/{self.redis_db}"

    @property
    def model_path(self) -> Path:
        p = Path(self.model_dir)
        if not p.is_absolute():
            p = (BACKEND_DIR / p).resolve()
        return p

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_enabled and self.llm_api_key.strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()

# 事件时区统一使用 Asia/Shanghai 展示，存储一律 timestamptz(UTC)
DISPLAY_TZ = os.getenv("DISPLAY_TZ", "Asia/Shanghai")
