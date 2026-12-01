from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Embeddings are always Gemini; only the chat model is selectable.
CompletionProviderName = Literal["groq", "gemini"]


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        # Hashable, so the provider factory can cache clients by settings.
        frozen=True,
    )

    app_env: str = "local"
    app_name: str = "DocuMind API"
    api_v1_prefix: str = "/api/v1"
    backend_cors_origins: str = "http://localhost:3000"

    database_url: str
    # Direct/session-pooler URL used only by Alembic migrations (DDL + prepared
    # statements). Falls back to database_url when unset.
    database_migration_url: str | None = None

    # Supabase Auth — project URL is required for JWKS JWT verification (ES256/RS256).
    # Example: https://<project-ref>.supabase.co
    supabase_url: str
    # Optional legacy HS256 shared secret (Previous key). Not needed when Current
    # signing key is ECC/RSA; keep only as a temporary fallback for old tokens.
    supabase_jwt_secret: str | None = None

    # AI providers. Keys are validated lazily when a provider is built, so the app boots
    # without a key for work that doesn't call the AI.
    # Gemini: embeddings (always) and the optional chat fallback.
    gemini_api_key: str | None = None
    gemini_embedding_model: str = "gemini-embedding-001"
    gemini_completion_model: str = "gemini-2.5-flash"
    # Chat answers. Groq's free tier allows far more daily requests than Gemini's (20/day).
    completion_provider: CompletionProviderName = "groq"
    # Groq (OpenAI-compatible API): chat answers, and the eval judge.
    groq_api_key: str | None = None
    groq_base_url: str = "https://api.groq.com/openai/v1"
    # Groq retires models; list the current ones via GET {groq_base_url}/models.
    groq_completion_model: str = "qwen/qwen3.8-27b"
    # Qwen3 models "think" before answering; "hidden" keeps that text out of the answer.
    # Set to empty for models that reject the parameter.
    groq_reasoning_format: str | None = "hidden"
    # Answers and agent turns. Groq can reject a request whose expected output exceeds 1,000
    # tokens per minute, and this cap bounds that estimate. The longest of 220 saved eval
    # answers is about 700 tokens.
    groq_max_output_tokens: int = Field(default=900, ge=256)
    # One AI call (for a stream, the longest silence between chunks).
    ai_call_timeout_seconds: float = Field(default=30.0, gt=0)
    # A whole chat question, from request to last token.
    chat_deadline_seconds: float = Field(default=90.0, gt=0)
    # Agent mode. Groq's free tier allows ~8K tokens/minute per model, and the final cited
    # answer (question + evidence) needs ~3-4K of that, so the tool loop gets the rest.
    agent_max_rounds: int = 4
    agent_token_budget: int = 4_000
    agent_max_evidence_chunks: int = 6

    # Tracing (Langfuse). Off unless both keys are set. Metadata only: no questions,
    # answers, filenames or document text.
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_base_url: str = "https://cloud.langfuse.com"

    embedding_dim: int = 1536
    # Chunks per embed call. Smaller batches give finer progress and smaller resume gaps;
    # they don't cost extra quota because Gemini counts every text as one request.
    embedding_batch_size: int = 32
    chunk_size: int = 512
    chunk_overlap: int = 50
    upload_max_bytes: int = 10 * 1024 * 1024
    # Per-user limits. Request counts are in memory, so they reset when the process restarts.
    uploads_per_hour_per_user: int = Field(default=10, ge=1)
    max_documents_per_user: int = Field(default=20, ge=1)
    chat_rpm_per_user: int = Field(default=6, ge=1)
    # Groq's free tier covers about 50 simple questions a day for all users together.
    chat_daily_per_user: int = Field(default=25, ge=1)

    # Proactive embedding throttle (sliding 60 s window, shared by ingestion and chat).
    # Gemini free tier counts each embedded text as one request: 100/min observed.
    embedding_rpm: int = 100
    embedding_tpm: int = 30_000
    # Requests per minute that ingestion must leave free so chat queries never starve.
    embedding_query_reserve_rpm: int = 10
    embedding_max_retries: int = 5
    # Searches one user may make per minute through POST /search.
    search_rpm_per_user: int = Field(default=20, ge=1)

    # Durable ingestion worker (Postgres job queue).
    ingestion_worker_enabled: bool = True
    ingestion_poll_interval_seconds: float = 5.0
    ingestion_lease_seconds: int = 120
    ingestion_max_attempts: int = 3
    ingestion_retry_backoff_seconds: float = 30.0
    # Gemini's free tier allows roughly 1,000 embedded texts per day for the whole project
    # (shared by all users and chat). 500 keeps one document to about half a day's quota.
    max_chunks_per_document: int = Field(default=500, ge=1)

    @model_validator(mode="after")
    def _check_embedding_budget(self) -> Self:
        ingest_rpm = self.embedding_rpm - self.embedding_query_reserve_rpm
        if self.embedding_batch_size < 1 or self.embedding_batch_size > ingest_rpm:
            raise ValueError(
                "EMBEDDING_BATCH_SIZE must be between 1 and "
                "EMBEDDING_RPM - EMBEDDING_QUERY_RESERVE_RPM"
            )
        return self

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.backend_cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
