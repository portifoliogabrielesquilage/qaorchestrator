"""Integração com o Ollama local (``/api/chat`` e ``/api/tags``)."""

from typing import Any

import httpx

from app.core.config import settings
from app.core.llm.base import ConcurrencyLimiter, LLMError

# Famílias que aceitam o comando /no_think no prompt do usuário.
NO_THINK_FAMILIES = ("qwen3",)


class OllamaProvider:
    provider_name = "ollama"
    is_remote = False

    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        max_concurrency: int = 1,
    ) -> None:
        self.base_url = (base_url or settings.OLLAMA_BASE_URL).rstrip("/")
        self.model = model or settings.OLLAMA_MODEL
        self._limiter = ConcurrencyLimiter(max_concurrency)

    def _prepare_user_prompt(self, user_prompt: str) -> str:
        """Desliga o raciocínio exposto nos modelos que entendem /no_think."""
        if settings.OLLAMA_THINK:
            return user_prompt
        if not self.model.lower().startswith(NO_THINK_FAMILIES):
            return user_prompt
        return "/no_think\n" + user_prompt

    async def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        max_output_tokens: int | None = None,
        response_schema: dict[str, Any] | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": self._prepare_user_prompt(user_prompt)},
            ],
            "stream": False,
            "think": settings.OLLAMA_THINK,
            "options": {
                "num_predict": max_output_tokens or settings.OLLAMA_MAX_OUTPUT_TOKENS,
            },
        }
        if response_schema is not None:
            # Saída estruturada: o Ollama restringe a resposta a este JSON Schema.
            payload["format"] = response_schema

        async with self._limiter:
            try:
                async with httpx.AsyncClient(
                    timeout=settings.OLLAMA_TIMEOUT_SECONDS
                ) as client:
                    response = await client.post(f"{self.base_url}/api/chat", json=payload)
                    response.raise_for_status()
                    result = response.json()
            except (httpx.HTTPError, ValueError) as error:
                raise LLMError(
                    f"Falha ao comunicar com o Ollama ({type(error).__name__})."
                ) from error

        try:
            content = result["message"]["content"]
        except (KeyError, TypeError) as error:
            raise LLMError("Resposta inválida recebida do Ollama.") from error

        if not isinstance(content, str):
            raise LLMError("O Ollama retornou conteúdo em formato inválido.")
        return content

    async def health_check(self) -> bool:
        try:
            async with httpx.AsyncClient(
                timeout=settings.OLLAMA_HEALTH_TIMEOUT_SECONDS
            ) as client:
                response = await client.get(f"{self.base_url}/api/tags")
                response.raise_for_status()
            return True
        except httpx.HTTPError:
            return False
