"""Runtime settings, loaded from environment variables (never from committed files)."""

from enum import StrEnum
from functools import lru_cache

from pydantic import SecretStr, field_validator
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
    ollama_timeout_s: float = 300.0  # a local model on CPU is slower than the external API
    openai_base_url: str = "https://api.openai.com/v1"
    # USD per million tokens, from the provider's price list. Unset: cost is not computed and
    # only the token cap applies.
    openai_price_input_usd_per_mtok: float | None = None
    openai_price_output_usd_per_mtok: float | None = None
    llm_budget_usd_per_ipo: float = 1.0
    llm_max_tokens_per_ipo: int = 200_000
    llm_timeout_s: float = 60.0
    ai_label_check: bool = True  # second reader: AI checks that each matched row label means the field
    ai_background: bool = True  # AI writes the note's background prose over cited RHP passages, guarded

    # Scanned pages are read by Tesseract on this machine; nothing is sent anywhere. Off: a scan
    # stays unread and is listed as needing OCR.
    ocr: bool = True
    tesseract_cmd: str = "tesseract"  # the executable, or its full path on Windows
    ocr_languages: str = "eng"  # Tesseract language data to load, e.g. "eng+hin"
    ocr_timeout_s: float = 300.0  # per page
    tessdata_dir: str | None = None  # where the .traineddata files are, when Tesseract cannot find them

    # Signs session cookies. Outside dev and test it must be set to a long random value.
    session_secret: SecretStr = SecretStr("dev-only-session-secret")  # see DEFAULT_SESSION_SECRET
    session_ttl_minutes: int = 480
    cookie_secure: bool = True  # False only for plain-http local runs
    users_file: str = "data/users.json"  # outside the repository; see python -m capcheck.auth
    # Comma-separated maker and checker accounts that can be opened with one click on the sign-in
    # page, for a demonstration. Empty (the default) turns this off; admin accounts never qualify.
    demo_users: str = ""
    audit_signing_key_path: str | None = None  # Ed25519 PEM key that signs audit checkpoints
    audit_checkpoint_path: str | None = None  # append-only file of checkpoints, outside the database

    max_upload_mb: int = 100  # ClamAV's own limit for one stream: anything larger could not be scanned
    max_pdf_pages: int = 2000
    link_downloads: bool = True  # fetch a pasted PDF link from the API (one request, public hosts only)

    @field_validator("openai_price_input_usd_per_mtok", "openai_price_output_usd_per_mtok", mode="before")
    @classmethod
    def blank_price_is_unset(cls, v: object) -> object:
        return None if isinstance(v, str) and not v.strip() else v  # .env.example leaves the prices blank


DEV_ENVS = {"dev", "test"}
DEMO_ENVS = {*DEV_ENVS, "demo"}  # a hosted demonstration: production rules, plus one-click demo accounts
DEFAULT_SESSION_SECRET = "dev-only-session-secret"  # noqa: S105  # nosec B105 - refused outside dev


def check_settings(s: Settings) -> None:
    """Refuse to start a non-development deployment with the default session secret."""
    secret = s.session_secret.get_secret_value()
    if s.env not in DEV_ENVS and (secret == DEFAULT_SESSION_SECRET or len(secret) < 32):
        raise RuntimeError("set CAPCHECK_SESSION_SECRET to a random value of at least 32 characters")
    if s.env not in DEV_ENVS and not s.cookie_secure:
        raise RuntimeError("session cookies must be Secure outside development")
    if s.demo_users.strip() and s.env not in DEMO_ENVS:
        raise RuntimeError("one-click demo sign-in (CAPCHECK_DEMO_USERS) is allowed only when CAPCHECK_ENV is "
                           "dev, test or demo")


@lru_cache
def get_settings() -> Settings:
    return Settings()
