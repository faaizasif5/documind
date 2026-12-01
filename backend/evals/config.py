from pydantic_settings import BaseSettings, SettingsConfigDict


class EvalSettings(BaseSettings):
    """Eval-only configuration.

    Eval keys live in ``backend/.env.eval`` (gitignored) or the environment, never in
    ``.env``: the app's Settings rejects unknown keys there. ``GROQ_API_KEY`` is shared
    with the app and may stay in ``.env``.
    """

    model_config = SettingsConfigDict(
        env_file=(".env", ".env.eval"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Disposable Postgres+pgvector with migrations applied. Never the production DB.
    eval_database_url: str | None = None

    groq_api_key: str | None = None
    eval_judge_base_url: str = "https://api.groq.com/openai/v1"
    # Groq retires models (llama-3.3-70b-versatile is gone); list them via GET {base_url}/models.
    # gpt-oss-20b, not 120b: 120b allows 200K tokens/day on the free tier and one full answers
    # run needs ~180K. Different family from the qwen generator, so it still judges impartially.
    eval_judge_model: str = "openai/gpt-oss-20b"
    # Conservative defaults; the providers' 429 retry hints take over if these are too high.
    # Groq allows 8,000 tokens/min per model and a judge call is ~3K tokens, so ~2/min fits.
    eval_judge_rpm: int = 2
    eval_generation_rpm: int = 15
    # Agent tool calls share the generator's 8K tokens/min and re-send the conversation each
    # round (~1-2K tokens per call), so they run slower than plain generation.
    eval_agent_rpm: int = 4
    # Attack answers are ~1K tokens, and Groq may count the output cap against its limits.
    eval_attack_rpm: int = 5
    eval_max_attempts: int = 5
