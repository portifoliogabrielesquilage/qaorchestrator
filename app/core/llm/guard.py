"""Proteção comum a qualquer provedor: redação no envio e auditoria de cada chamada."""

from time import monotonic, perf_counter
from typing import Any

from app.core.audit import audit_log
from app.core.config import settings
from app.core.llm.base import LLMProvider
from app.core.llm.profiles import DEFAULT_PROFILE, ModelProfile, resolve_profile
from app.core.redaction import redact_unambiguous_secrets

# Quando a capacidade não pôde ser lida (Ollama fora do ar), tenta de novo depois disso.
PROFILE_RETRY_SECONDS = 60.0


class GuardedProvider:
    """Envolve um provedor. Agentes e serviços só falam com o modelo por aqui.

    Antes de enviar, redige formatos inequívocos de segredo no prompt do
    usuário (o prompt do sistema é texto fixo do projeto). Cada chamada vira
    um evento de auditoria ``llm_call`` com provedor, modelo, se é remoto,
    tamanhos, duração e quantos segredos foram redigidos; o conteúdo do
    prompt e da resposta não vai para a auditoria.
    """

    def __init__(self, inner: LLMProvider, profile_setting: str | None = None) -> None:
        self.inner = inner
        self.profile_setting = profile_setting if profile_setting is not None else settings.LLM_PROFILE
        self._profile: tuple[ModelProfile, str, str, dict[str, Any] | None] | None = None
        self._profile_retry_at = 0.0

    def _resolve_profile(self) -> tuple[ModelProfile, str, str, dict[str, Any] | None]:
        if self._profile is not None:
            return self._profile
        capacity = None
        if self.profile_setting.strip().lower() == "auto" and hasattr(self.inner, "capacity"):
            if monotonic() < self._profile_retry_at:
                return DEFAULT_PROFILE, "automatico", "capacidade indisponível; nova tentativa em breve", None
            capacity = self.inner.capacity()
        profile, source, reason = resolve_profile(self.profile_setting, capacity)
        resolved = (profile, source, reason, capacity)
        if source == "automatico" and capacity is None:
            # Não fixa o perfil conservador para sempre: o Ollama pode só não ter subido ainda.
            self._profile_retry_at = monotonic() + PROFILE_RETRY_SECONDS
        else:
            self._profile = resolved
        if hasattr(self.inner, "configure"):
            self.inner.configure(profile)
        return resolved

    @property
    def profile(self) -> ModelProfile:
        return self._resolve_profile()[0]

    def describe_profile(self) -> dict[str, Any]:
        profile, source, reason, capacity = self._resolve_profile()
        return {**profile.as_dict(), "source": source, "reason": reason, "capacity": capacity}

    @property
    def provider_name(self) -> str:
        return self.inner.provider_name

    @property
    def model(self) -> str:
        return self.inner.model

    @property
    def is_remote(self) -> bool:
        return self.inner.is_remote

    def describe(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "model": self.model,
            "is_remote": self.is_remote,
            "profile": self.profile.name,
        }

    async def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        max_output_tokens: int | None = None,
        response_schema: dict[str, Any] | None = None,
    ) -> str:
        safe_prompt, redactions = redact_unambiguous_secrets(user_prompt)
        # Cada agente mantém seu teto calibrado para o modelo pequeno; o perfil escala.
        base_tokens = max_output_tokens
        max_output_tokens = self.profile.output(max_output_tokens)
        started = perf_counter()
        event: dict[str, Any] = {
            "operation": "llm_call",
            "tool": self.provider_name,
            **self.describe(),
            "prompt_chars": len(system_prompt) + len(safe_prompt),
            "max_output_tokens": max_output_tokens,
            **({"base_max_output_tokens": base_tokens} if base_tokens != max_output_tokens else {}),
            "structured": response_schema is not None,
            "redactions": redactions,
        }
        try:
            response = await self.inner.chat(
                system_prompt=system_prompt,
                user_prompt=safe_prompt,
                max_output_tokens=max_output_tokens,
                response_schema=response_schema,
            )
        except Exception as error:
            audit_log.record(
                **event,
                status="error",
                error_type=type(error).__name__,
                duration_seconds=round(perf_counter() - started, 3),
            )
            raise
        audit_log.record(
            **event,
            status="success",
            response_chars=len(response),
            duration_seconds=round(perf_counter() - started, 3),
        )
        return response

    async def health_check(self) -> bool:
        return await self.inner.health_check()
