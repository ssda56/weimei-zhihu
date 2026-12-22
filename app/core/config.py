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

    rag_batch_tmp_dir: Path = Path("./data/tmp_imports")
    rag_batch_chunk_size_bytes: int = Field(default=2097152, gt=0)
    rag_batch_max_upload_bytes: int = Field(default=314572800, gt=0)
    rag_batch_max_extracted_bytes: int = Field(default=629145600, gt=0)
    rag_batch_max_single_file_bytes: int = Field(default=31457280, gt=0)
    rag_batch_max_files: int = Field(default=500, gt=0)
    rag_batch_parse_concurrency: int = Field(default=2, gt=0)
    rag_batch_session_ttl_hours: int = Field(default=24, gt=0)
    rag_batch_bm25_flush_interval: int = Field(default=10, gt=0)
    rag_batch_cleanup_interval_seconds: float = Field(default=600.0, gt=0)
    rag_batch_lease_seconds: float = Field(default=120.0, gt=0)
    rag_pdf_parse_timeout_seconds: float = Field(default=15.0, gt=0)
    rag_pdf_max_chars: int = Field(default=1_000_000, gt=0)
    # NCBI literature search and import
    ncbi_api_key: str | None = Field(default=None, repr=False)
    ncbi_email: str | None = None
    ncbi_tool: str = "weimei-zhihu"
    ncbi_eutils_base_url: str = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
    ncbi_idconv_base_url: str = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"
    ncbi_pmc_oai_base_url: str = "https://pmc.ncbi.nlm.nih.gov/api/oai/v1/mh/"
    europe_pmc_base_url: str = "https://www.ebi.ac.uk/europepmc/webservices/rest"
    fulltext_pmc_timeout_seconds: float = Field(default=4.0, gt=0)
    fulltext_europe_pmc_timeout_seconds: float = Field(default=8.0, gt=0)
    fulltext_publisher_timeout_seconds: float = Field(default=12.0, gt=0)
    fulltext_total_budget_seconds: float = Field(default=20.0, gt=0)
    fulltext_max_download_bytes: int = Field(default=12582912, gt=0)
    fulltext_max_pdf_pages: int = Field(default=80, gt=0)
    pubmed_timeout_seconds: float = Field(default=15.0, gt=0)
    pubmed_ai_translate_timeout_seconds: float = Field(default=15.0, gt=0)
    pubmed_max_batch_import: int = Field(default=50, ge=1, le=50)

    # OpenAI-compatible AI Clinical Decision LLM (leave AI_API_KEY empty for local engine)
    ai_base_url: str | None = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    ai_api_key: str | None = Field(default=None, repr=False)
    ai_model: str = "qwen-plus"
    ai_timeout_seconds: float = 30.0
    ai_repair_timeout_seconds: float = Field(default=8.0, gt=0)
    ai_max_tokens: int = 1200
    ai_max_repair_retries: int = 1

    # Independent Medical RAG Module (auto-falls back to offline BM25 when embedding unset)
    rag_bm25_index_path: Path = Path("./data/rag_bm25.sqlite3")
    qdrant_url: str | None = None
    qdrant_api_key: str | None = Field(default=None, repr=False)
    qdrant_on_disk: bool = True
    qdrant_quantization_enabled: bool = True
    embedding_batch_size: int = Field(default=32, ge=1)
    embedding_max_batch_chars: int = Field(default=24000, ge=1)
    embedding_max_concurrency: int = Field(default=2, ge=1, le=64)
    embedding_max_retries: int = Field(default=3, ge=0, le=10)
    rag_max_upload_bytes: int = Field(default=20 * 1024 * 1024, ge=1)
    rag_max_worker_threads: int = Field(default=2, ge=1, le=64)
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
    demo_lifecycle_check_interval_seconds: float = Field(default=30.0, gt=0)
    demo_telemetry_interval_minutes: int = Field(default=30, ge=5, le=180)
    demo_telemetry_lease_seconds: float = Field(default=90.0, gt=0)
    auto_seed_demo_data: bool = True

    @field_validator("db_name")
    @classmethod
    def validate_db_name(cls, value: str) -> str:
        if value not in ALLOWED_DATABASES:
            raise ValueError("weimei-zhihu may only target the 'weimei_db' database")
        return value

    @field_validator(
        "ai_base_url",
        "ncbi_api_key",
        "ncbi_email",
        "ai_api_key",
        "embedding_base_url",
        "embedding_api_key",
        "rerank_base_url",
        "rerank_api_key",
        "mqtt_broker_host",
        "qdrant_url",
        "qdrant_api_key",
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

    @field_validator("qdrant_url")
    @classmethod
    def validate_qdrant_url(cls, value: str | None) -> str | None:
        if not value:
            return None
        parsed = urlparse(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.query
            or parsed.fragment
            or parsed.port == 0
            or any(c.isspace() for c in value)
        ):
            raise ValueError("Invalid Qdrant HTTP(S) URL")
        return value.rstrip("/")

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
