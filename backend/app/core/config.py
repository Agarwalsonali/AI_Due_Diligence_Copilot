from urllib.parse import urlsplit

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, field_validator, model_validator

class Settings(BaseSettings):
    # Database
    DATABASE_URL: str
    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: str = "postgres"
    POSTGRES_DB: str = "due_diligence"
    DATABASE_SSL: bool = False
    DATABASE_POOL_SIZE: int = Field(default=3, gt=0)
    DATABASE_MAX_OVERFLOW: int = Field(default=2, ge=0)

    # Qdrant
    QDRANT_URL: str
    QDRANT_API_KEY: str = ""
    QDRANT_COLLECTION: str

    # LLM Provider Configuration
    LLM_PROVIDER: str = "gemini"  # Options: gemini, openai

    # Gemini Configuration
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-2.5-flash"
    GEMINI_FALLBACK_MODELS: str = "gemini-3.8-flash,gemini-3.5-flash-lite"
    GEMINI_MAX_RETRIES_PER_MODEL: int = Field(default=1, ge=0, le=3)
    GEMINI_RETRY_BASE_SECONDS: float = Field(default=1.0, ge=0, le=30)
    GEMINI_RETRY_MAX_SECONDS: float = Field(default=8.0, ge=0, le=60)

    # OpenAI Configuration (for backward compatibility)
    LLM_API_KEY: str = ""
    LLM_BASE_URL: str = "https://api.openai.com/v1"
    LLM_MODEL: str = "gpt-4o-mini"

    # Embedding Provider Configuration
    EMBEDDING_PROVIDER: str = "local"  # Options: local, openai

    # Local Embedding Configuration
    EMBEDDING_MODEL: str = "all-MiniLM-L6-v2"  # Default local model
    MODEL_CACHE_DIR: str = "models/fastembed"
    EMBEDDING_BATCH_SIZE: int = Field(default=16, gt=0)
    BM25_MAX_CHUNKS: int = Field(default=1000, gt=0)

    # OpenAI Embedding Configuration (for backward compatibility)
    EMBEDDING_DIMENSIONS: int = 1536  # Only used for OpenAI embeddings

    # Auth
    JWT_SECRET: str = Field(min_length=32)
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRATION_MINUTES: int = Field(default=1440, gt=0)

    # App
    APP_ENV: str = "development"
    CORS_ORIGINS: str = "http://localhost:3000"
    UPLOAD_DIR: str = "data/uploads"
    MAX_FILE_SIZE_MB: int = Field(default=10, gt=0)
    STORAGE_BACKEND: str = "local"
    SUPABASE_URL: str = ""
    SUPABASE_SERVICE_ROLE_KEY: str = ""
    SUPABASE_STORAGE_BUCKET: str = "documents"
    UPLOAD_RATE_LIMIT: str = "10/hour"
    AUTH_RATE_LIMIT: str = "10/minute"

    @field_validator("CORS_ORIGINS")
    @classmethod
    def validate_cors_origins(cls, value: str) -> str:
        origins = [origin.strip() for origin in value.split(",") if origin.strip()]
        if not origins or any("*" in origin for origin in origins):
            raise ValueError("CORS_ORIGINS must contain explicit origins and cannot include '*'.")
        normalized = []
        for origin in origins:
            parsed = urlsplit(origin)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.netloc
                or parsed.path not in {"", "/"}
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(f"Invalid CORS origin: {origin}")
            normalized.append(f"{parsed.scheme}://{parsed.netloc}")
        return ",".join(normalized)

    @field_validator("JWT_ALGORITHM")
    @classmethod
    def validate_jwt_algorithm(cls, value: str) -> str:
        if value != "HS256":
            raise ValueError("Only HS256 is supported for JWT signing.")
        return value

    @field_validator("STORAGE_BACKEND")
    @classmethod
    def validate_storage_backend(cls, value: str) -> str:
        if value not in {"local", "supabase"}:
            raise ValueError("STORAGE_BACKEND must be 'local' or 'supabase'.")
        return value

    @model_validator(mode="after")
    def validate_production_settings(self):
        if self.APP_ENV == "production":
            origins = self.CORS_ORIGINS.split(",")
            if any(not origin.startswith("https://") for origin in origins):
                raise ValueError("Production CORS_ORIGINS must use explicit HTTPS origins.")
            if not self.DATABASE_SSL:
                raise ValueError("DATABASE_SSL must be enabled in production.")
            if not self.QDRANT_URL.startswith("https://") or not self.QDRANT_API_KEY:
                raise ValueError("Production Qdrant requires an HTTPS URL and QDRANT_API_KEY.")
            if self.STORAGE_BACKEND != "supabase":
                raise ValueError("Production document storage must use Supabase Storage.")
            if self.LLM_PROVIDER == "gemini" and not self.GEMINI_API_KEY:
                raise ValueError("GEMINI_API_KEY is required for the production Gemini provider.")
            if self.LLM_PROVIDER == "openai" and not self.LLM_API_KEY:
                raise ValueError("LLM_API_KEY is required for the production OpenAI provider.")
        if self.LLM_PROVIDER not in {"gemini", "openai"}:
            raise ValueError("LLM_PROVIDER must be 'gemini' or 'openai'.")
        if self.STORAGE_BACKEND == "supabase" and not (
            self.SUPABASE_URL and self.SUPABASE_SERVICE_ROLE_KEY
        ):
            raise ValueError(
                "SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required when "
                "STORAGE_BACKEND=supabase."
            )
        if self.APP_ENV == "production" and not self.SUPABASE_URL.startswith("https://"):
            raise ValueError("SUPABASE_URL must use HTTPS in production.")
        return self

    model_config = SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore")

settings = Settings()

def get_settings() -> Settings:
    return settings
