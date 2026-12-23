"""Escolhe o provedor de modelo a partir da configuração."""

from app.core.config import Settings, settings
from app.core.llm.base import LLMProvider
from app.core.llm.guard import GuardedProvider
from app.core.llm.ollama import OllamaProvider
from app.core.llm.profiles import ModelProfile

SUPPORTED_PROVIDERS = ("ollama",)


def create_llm_provider(config: Settings) -> GuardedProvider:
    """Cria o provedor configurado, já envolvido pela proteção comum."""
    return GuardedProvider(_create_inner_provider(config))


def _create_inner_provider(config: Settings) -> LLMProvider:
    name = config.LLM_PROVIDER.strip().lower()
    if name == "ollama":
        return OllamaProvider(max_concurrency=config.LLM_MAX_CONCURRENCY)
    raise ValueError(
        f"LLM_PROVIDER não suportado: {config.LLM_PROVIDER!r}. "
        f"Disponíveis: {', '.join(SUPPORTED_PROVIDERS)}."
    )


# Criado na importação: configuração inválida falha ao iniciar a API,
# não no meio de uma análise.
llm_provider: GuardedProvider = create_llm_provider(settings)


def get_llm_provider() -> GuardedProvider:
    return llm_provider


def current_profile() -> ModelProfile:
    """Perfil ativo; agentes e serviços escalam seus limites por ele."""
    return llm_provider.profile


def describe_llm() -> dict[str, object]:
    """Provedor, modelo e se é remoto, para gravar junto dos resultados."""
    return llm_provider.describe()
