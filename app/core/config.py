"""Typed application settings loaded from `.env` via pydantic-settings."""

from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

ALLOWED_DATABASES = frozenset({"weimei_db"})


class Settings(BaseSettings):
    """Runtime settings for 微酶智护 (Weimei Zhihu)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Application
    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 8003

    # Database: Cloud MySQL 8.4 LTS (primary) or local SQLite (demo/test fallback)
    db_backend: Literal["mysql", "sqlite"] = "mysql"
    db_host: str = "127.0.0.1"
    db_port: int = 3306
    db_user: str = "root"
    db_password: str = Field(default="", repr=False)
    db_name: str = "weimei_db"
    db_use_ssl: bool = False
    sqlite_path: Path = Path("./data/weimei_zhihu.db")

    # Auth (Argon2id + JWT RBAC)
    jwt_secret_key: str = Field(
        default="dev-only-insecure-secret-change-in-env-min-32-chars",
        repr=False,
    )
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 1440

    # OpenAI-compatible AI Clinical Decision LLM (leave AI_API_KEY empty for local engine)
    ai_base_url: str | None = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    ai_api_key: str | None = Field(default=None, repr=False)
    ai_model: str = "qwen-plus"
    ai_timeout_seconds: float = 30.0
    ai_max_tokens: int = 1200
    ai_max_repair_retries: int = 1

    # Independent Medical RAG Module (auto-falls back to offline BM25 when embedding unset)
    rag_bm25_index_path: Path = Path("./data/rag_bm25.sqlite3")
    qdrant_local_path: Path = Path("./data/qdrant")
    qdrant_collection: str = "weimei_medical_chunks"
    embedding_base_url: str | None = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    embedding_api_key: str | None = Field(default=None, repr=False)
    embedding_model: str = "text-embedding-v4"
    embedding_dimension: int = 1024
    rerank_base_url: str | None = (
        "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
    )
    rerank_api_key: str | None = Field(default=None, repr=False)
    rerank_model: str = "gte-rerank-v2"
    rerank_refusal_threshold: float = 0.35
    rrf_k: int = 60

    # Optional MQTT Telemetry Adapter
    mqtt_broker_host: str | None = None
    mqtt_broker_port: int = 1883
    mqtt_topic_prefix: str = "weimei/telemetry"

    # Demo seeding
    auto_seed_demo_data: bool = True

    @field_validator("db_name")
    @classmethod
    def validate_db_name(cls, value: str) -> str:
        if value not in ALLOWED_DATABASES:
            raise ValueError("weimei-zhihu may only target the 'weimei_db' database")
        return value

    @field_validator(
        "ai_base_url",
        "ai_api_key",
        "embedding_base_url",
        "embedding_api_key",
        "rerank_base_url",
        "rerank_api_key",
        "mqtt_broker_host",
        mode="before",
    )
    @classmethod
    def normalize_optional_string(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Optional configuration values must be strings")
        candidate = value.strip()
        return candidate or None

    @field_validator("ai_base_url", "embedding_base_url", "rerank_base_url")
    @classmethod
    def validate_http_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        candidate = value.rstrip("/")
        parsed = urlparse(candidate)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("URL setting must be a valid http:// or https:// URL")
        return candidate

    @property
    def ai_llm_enabled(self) -> bool:
        return bool(self.ai_api_key and self.ai_base_url)

    @property
    def rag_hybrid_enabled(self) -> bool:
        return bool(self.embedding_api_key and self.embedding_base_url)

    def build_database_url(self) -> URL | str:
        if self.db_backend == "sqlite":
            self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
            return f"sqlite+aiosqlite:///{self.sqlite_path.as_posix()}"
        query: dict[str, str] = {"charset": "utf8mb4"}
        if self.db_use_ssl:
            query["ssl"] = "true"
        return URL.create(
            drivername="mysql+asyncmy",
            username=self.db_user,
            password=self.db_password,
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
            query=query,
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
