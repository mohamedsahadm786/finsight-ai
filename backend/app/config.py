from pydantic_settings import BaseSettings
from functools import lru_cache


class Settings(BaseSettings):
    # ── Application ──────────────────────────────────────
    APP_ENV: str = "development"
    SECRET_KEY: str = "change-me-in-production"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    USE_REAL_LLAMA: bool = False
    FRONTEND_URL: str = "http://localhost:5173"

    # ── PostgreSQL ───────────────────────────────────────
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "finsight"
    POSTGRES_USER: str = "finsight_user"
    POSTGRES_PASSWORD: str = "finsight_pass_2025"

    @property
    def DATABASE_URL(self) -> str:
        return (
            f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    @property
    def DATABASE_URL_SYNC(self) -> str:
        return (
            f"postgresql+psycopg2://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    # ── Redis ────────────────────────────────────────────
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379

    def redis_url(self, db: int = 0) -> str:
        return f"redis://{self.REDIS_HOST}:{self.REDIS_PORT}/{db}"

    # ── Qdrant ───────────────────────────────────────────
    QDRANT_HOST: str = "localhost"
    QDRANT_PORT: int = 6333

    # ── Object storage ───────────────────────────────────
    # Local dev: MinIO (MINIO_* below).
    # AWS: set S3_BUCKET and the app uses real Amazon S3 through the
    # EC2 instance role (no access keys needed).
    MINIO_ENDPOINT: str = "localhost:9000"
    MINIO_ACCESS_KEY: str = "minioadmin"
    MINIO_SECRET_KEY: str = "minioadmin"
    MINIO_BUCKET: str = "finsight-documents"
    S3_BUCKET: str = ""
    S3_ENDPOINT_URL: str = ""   # optional override (tests only)

    # ── LLM APIs (OpenAI or OpenRouter) ──────────────────
    # OPENAI_API_KEY may be an OpenAI key (sk-...) or an OpenRouter key
    # (sk-or-...). OpenRouter keys switch the base URL automatically.
    OPENAI_API_KEY: str = ""
    LLM_BASE_URL: str = ""
    # Report writer (Agent 6). Empty = gpt-4o-mini.
    LLM_REPORT_MODEL: str = ""
    # HyDE + RAGAS judge. Empty = gpt-4o-mini.
    LLM_FAST_MODEL: str = ""
    # Ratio extraction (Agent 2) + chat answers. Empty = Llama 3.1 8B
    # Instruct on OpenRouter (gpt-4o-mini on plain OpenAI).
    LLM_LLAMA_MODEL: str = ""
    # How the "LLaMA" steps run when USE_REAL_LLAMA=true:
    #   api   = hosted Llama 3.1 8B through the LLM API (fits a CPU server)
    #   local = original transformers + QLoRA adapter path (needs a GPU)
    #   mock  = canned output
    LLAMA_BACKEND: str = "api"
    LLM_TIMEOUT_SECONDS: float = 60.0

    # ── Embeddings ───────────────────────────────────────
    # Must be the same model for indexing (Agent 1) and querying (HyDE).
    EMBEDDING_MODEL: str = "philschmid/bge-base-financial-matryoshka"
    RERANKER_MODEL: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"

    # ── RAG evaluation ───────────────────────────────────
    RAGAS_ENABLED: bool = True

    # ── LangSmith ────────────────────────────────────────
    LANGCHAIN_TRACING_V2: bool = False
    LANGCHAIN_API_KEY: str = ""
    LANGCHAIN_PROJECT: str = "finsight-ai"

    # ── Email ────────────────────────────────────────────
    MAIL_USERNAME: str = ""
    MAIL_PASSWORD: str = ""
    MAIL_FROM: str = "noreply@finsight.ai"
    MAIL_SERVER: str = "smtp.gmail.com"
    MAIL_PORT: int = 587
    MAIL_TLS: bool = True
    MAIL_SSL: bool = False

    # ── AWS ───────────────────────────────────────────────
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    AWS_REGION: str = "eu-north-1"

    model_config = {
        "env_file": ".env",
        "case_sensitive": True,
        "extra": "ignore",
    }


@lru_cache()
def get_settings() -> Settings:
    return Settings()