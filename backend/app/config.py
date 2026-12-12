from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # App
    APP_NAME: str = "HermesRecon AI"
    ENV: str = "dev"

    # Supabase Postgres
    DATABASE_URL: str
    DIRECT_URL: str

    # Supabase Storage
    SUPABASE_URL: str
    SUPABASE_SERVICE_ROLE_KEY: str
    SUPABASE_BUCKET: str = "hermes-docs"

    # NVIDIA NIM (OpenAI-compatible)
    NVIDIA_API_KEY: str
    NVIDIA_BASE_URL: str = "https://integrate.api.nvidia.com/v1"
    NIM_TEXT_MODEL: str = "nvidia/nemotron-3.5-bolt-e4b"
    NIM_VISION_MODEL: str = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"
    LLM_TIMEOUT_SECONDS: float = 90.0
    LLM_MAX_RETRIES: int = 2


@lru_cache
def get_settings() -> Settings:
    return Settings()