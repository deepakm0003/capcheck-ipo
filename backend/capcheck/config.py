"""Runtime settings, loaded from environment variables (never from committed files)."""

from enum import StrEnum
from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class AIMode(StrEnum):
    """Kill switch for AI use, visible in the UI (RBI MRM guidance, Dec 2026)."""

    REMOTE = "remote"  # public pages may go to the external LLM; confidential stays local
    LOCAL_ONLY = "local_only"  # every LLM call goes to the local model
    DETERMINISTIC_ONLY = "deterministic_only"  # no LLM at all; rules extractor + engine only


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CAPCHECK_", env_file=".env", extra="ignore")

    env: str = "dev"
    database_url: str = "postgresql+psycopg://capcheck_app:capcheck@localhost:5432/capcheck"
    redis_url: str = "redis://localhost:6379/0"
    repository: str = "memory"  # memory | postgres
    job_backend: str = "thread"  # rq | thread | inline

    s3_endpoint_url: str | None = "http://localhost:9000"
    s3_bucket: str = "capcheck-documents"
    s3_access_key: SecretStr | None = None
    s3_secret_key: SecretStr | None = None
    s3_kms_key_id: str | None = None
    storage_backend: str = "local"  # local | s3
    local_storage_dir: str = "data/objects"
    clamd_host: str | None = None
    clamd_port: int = 3310

    ai_mode: AIMode = AIMode.REMOTE
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-6.1-terra"
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "qwen3:8b"
    openai_base_url: str = "https://api.openai.com/v1"
    # USD per million tokens, from the provider's price list. Unset: cost is not computed and
    # only the token cap applies.
    openai_price_input_usd_per_mtok: float | None = None
    openai_price_output_usd_per_mtok: float | None = None
    llm_budget_usd_per_ipo: float = 1.0
    llm_max_tokens_per_ipo: int = 200_000
    llm_timeout_s: float = 60.0
    ai_label_check: bool = True  # second reader: AI checks that each matched row label means the field

    jwt_secret: SecretStr = SecretStr("change-me-in-env")
    audit_signing_key_path: str | None = None

    max_upload_mb: int = 60
    max_pdf_pages: int = 800


@lru_cache
def get_settings() -> Settings:
    return Settings()
