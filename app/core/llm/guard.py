"""Proteção comum a qualquer provedor: redação no envio e auditoria de cada chamada."""

from time import perf_counter
from typing import Any

from app.core.audit import audit_log
from app.core.llm.base import LLMProvider
from app.core.redaction import redact_unambiguous_secrets


class GuardedProvider:
    """Envolve um provedor. Agentes e serviços só falam com o modelo por aqui.

    Antes de enviar, redige formatos inequívocos de segredo no prompt do
    usuário (o prompt do sistema é texto fixo do projeto). Cada chamada vira
    um evento de auditoria ``llm_call`` com provedor, modelo, se é remoto,
    tamanhos, duração e quantos segredos foram redigidos; o conteúdo do
    prompt e da resposta não vai para a auditoria.
    """

    def __init__(self, inner: LLMProvider) -> None:
        self.inner = inner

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
        return {"provider": self.provider_name, "model": self.model, "is_remote": self.is_remote}

    async def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        max_output_tokens: int | None = None,
        response_schema: dict[str, Any] | None = None,
    ) -> str:
        safe_prompt, redactions = redact_unambiguous_secrets(user_prompt)
        started = perf_counter()
        event: dict[str, Any] = {
            "operation": "llm_call",
            "tool": self.provider_name,
            **self.describe(),
            "prompt_chars": len(system_prompt) + len(safe_prompt),
            "max_output_tokens": max_output_tokens,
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
