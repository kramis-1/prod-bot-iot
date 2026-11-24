"""Provider-agnostic configuration loader for LOCAL and DATABRICKS modes."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env", override=False)


def _resolve_path(raw_path: str) -> Path:
    """Resolve relative paths against the repository root."""
    path = Path(raw_path)
    if path.is_absolute():
        return path
    return (PROJECT_ROOT / path).resolve()


class Settings(BaseModel):
    """Application settings switching cleanly between LOCAL and DATABRICKS."""

    mode: Literal["LOCAL", "DATABRICKS"] = Field(
        default_factory=lambda: os.getenv("MODE", "LOCAL")
    )

    # Local / OpenAI-compatible LLM (Option B Groq primary, Ollama offline backup)
    ollama_base_url: str = Field(
        default_factory=lambda: os.getenv(
            "OLLAMA_BASE_URL", "https://api.groq.com/openai/v1"
        )
    )
    ollama_model: str = Field(
        default_factory=lambda: os.getenv("OLLAMA_MODEL", "openai/gpt-oss-120b")
    )
    ollama_fallback_model: str = Field(
        default_factory=lambda: os.getenv(
            "OLLAMA_FALLBACK_MODEL", "qwen/qwen3.8-27b"
        )
    )
    ollama_api_key: str = Field(
        default_factory=lambda: os.getenv("OLLAMA_API_KEY", "ollama")
    )

    # Local Storage & Embeddings
    duckdb_path: Path = Field(
        default_factory=lambda: _resolve_path(
            os.getenv("DUCKDB_PATH", "data/prod_iot.duckdb")
        )
    )
    chroma_persist_dir: Path = Field(
        default_factory=lambda: _resolve_path(
            os.getenv("CHROMA_PERSIST_DIR", "data/chroma_db")
        )
    )
    runbooks_dir: Path = Field(
        default_factory=lambda: _resolve_path(
            os.getenv("RUNBOOKS_DIR", "data/runbooks")
        )
    )
    embedding_model: str = Field(
        default_factory=lambda: os.getenv("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")
    )

    # Databricks Production Settings
    databricks_host: str = Field(
        default_factory=lambda: os.getenv("DATABRICKS_HOST", "")
    )
    databricks_token: str = Field(
        default_factory=lambda: os.getenv("DATABRICKS_TOKEN", "")
    )
    databricks_serving_endpoint: str = Field(
        default_factory=lambda: os.getenv("DATABRICKS_SERVING_ENDPOINT", "")
    )
    databricks_model: str = Field(
        default_factory=lambda: os.getenv(
            "DATABRICKS_MODEL", "databricks-meta-llama-3-1-70b-instruct"
        )
    )
    databricks_sql_server_hostname: str = Field(
        default_factory=lambda: os.getenv("DATABRICKS_SQL_SERVER_HOSTNAME", "")
    )
    databricks_http_path: str = Field(
        default_factory=lambda: os.getenv("DATABRICKS_HTTP_PATH", "")
    )
    databricks_catalog: str = Field(
        default_factory=lambda: os.getenv("DATABRICKS_CATALOG", "prod_catalog")
    )
    databricks_schema: str = Field(
        default_factory=lambda: os.getenv("DATABRICKS_SCHEMA", "iot_analytics")
    )
    databricks_vector_search_endpoint: str = Field(
        default_factory=lambda: os.getenv("DATABRICKS_VECTOR_SEARCH_ENDPOINT", "")
    )
    databricks_vector_search_index: str = Field(
        default_factory=lambda: os.getenv("DATABRICKS_VECTOR_SEARCH_INDEX", "")
    )

    # Microsoft Teams Bot Framework & Server
    microsoft_app_id: str = Field(
        default_factory=lambda: os.getenv("MICROSOFT_APP_ID", "")
    )
    microsoft_app_password: str = Field(
        default_factory=lambda: os.getenv("MICROSOFT_APP_PASSWORD", "")
    )
    microsoft_app_tenant_id: str = Field(
        default_factory=lambda: os.getenv("MICROSOFT_APP_TENANT_ID", "")
    )
    host: str = Field(default_factory=lambda: os.getenv("HOST", "0.0.0.0"))
    port: int = Field(default_factory=lambda: int(os.getenv("PORT", "3978")))

    @field_validator("mode", mode="before")
    @classmethod
    def _normalize_mode(cls, value: str) -> str:
        normalized = str(value or "LOCAL").strip().upper()
        if normalized not in {"LOCAL", "DATABRICKS"}:
            raise ValueError(
                f"Invalid MODE={value!r}. Expected 'LOCAL' or 'DATABRICKS'."
            )
        return normalized

    @property
    def is_local(self) -> bool:
        return self.mode == "LOCAL"

    @property
    def llm_base_url(self) -> str:
        if self.is_local:
            return self.ollama_base_url.rstrip("/")
        if self.databricks_serving_endpoint:
            return self.databricks_serving_endpoint.rstrip("/")
        host = self.databricks_host.rstrip("/")
        return f"{host}/serving-endpoints" if host else ""

    @property
    def llm_api_key(self) -> str:
        return self.ollama_api_key if self.is_local else self.databricks_token

    @property
    def llm_model(self) -> str:
        return self.ollama_model if self.is_local else self.databricks_model

    @property
    def llm_fallback_model(self) -> str:
        return self.ollama_fallback_model if self.is_local else self.databricks_model

    @property
    def governed_view_name(self) -> str:
        if self.is_local:
            return "v_customer_iot_health"
        return f"{self.databricks_catalog}.{self.databricks_schema}.v_customer_iot_health"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()


def reload_settings() -> Settings:
    """Clear cache and reload environment settings."""
    load_dotenv(PROJECT_ROOT / ".env", override=True)
    get_settings.cache_clear()
    return get_settings()
