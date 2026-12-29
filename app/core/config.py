from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    APP_NAME: str = "QA Agent Ecosystem"
    APP_VERSION: str = "0.1.0"

    # Provedor de modelo (por enquanto só "ollama") e limite de chamadas
    # simultâneas ao modelo; as excedentes esperam na fila.
    LLM_PROVIDER: str = "ollama"
    LLM_MAX_CONCURRENCY: int = Field(default=1, ge=1)
    # auto | pequeno | medio | grande (ver app/core/llm/profiles.py)
    LLM_PROFILE: str = "auto"

    OLLAMA_BASE_URL: str = "http://127.0.0.1:11434"
    OLLAMA_MODEL: str = "qwen3:8b"
    OLLAMA_TEMPERATURE: float = Field(default=0.1, ge=0.0, le=2.0)
    OLLAMA_TIMEOUT_SECONDS: float = 240.0
    OLLAMA_HEALTH_TIMEOUT_SECONDS: float = 5.0
    OLLAMA_THINK: bool = False
    OLLAMA_MAX_OUTPUT_TOKENS: int = 1200

    API_HOST: str = "127.0.0.1"
    API_PORT: int = 8000
    REPOSITORY_ALLOWED_ROOTS: str = ""

    # Persistência (Fase 3)
    AUDIT_DB_PATH: str = "data/qa_orchestrator.db"

    # Aprovação humana: sem token configurado, nenhuma aprovação é aceita.
    APPROVAL_TOKEN: str = ""
    APPROVAL_TTL_SECONDS: int = 900

    # Limites de execução de comandos
    EXECUTION_TIMEOUT_SECONDS: float = 300.0
    EXECUTION_MAX_OUTPUT_BYTES: int = 64_000
    EXECUTION_MAX_MEMORY_MB: int = 1024
    EXECUTION_MAX_CPU_SECONDS: int = 300
    EXECUTION_MAX_FILE_SIZE_MB: int = 50
    EXECUTION_MAX_CONCURRENCY: int = 1
    # Sandbox de execução: local (diretório temporário + setrlimit) | podman | auto
    EXECUTION_SANDBOX_MODE: str = "local"
    EXECUTION_PODMAN_CACHE_DIR: str = "data/podman_cache"
    EXECUTION_PODMAN_PREPARE_DEPS: bool = True
    EXECUTION_PODMAN_NETWORK_ON_PREP: bool = True
    EXECUTION_PODMAN_PREP_TIMEOUT_SECONDS: float = 600.0

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
