import httpx

from app.core.config import settings


class OllamaError(RuntimeError):
    """Raised when Ollama cannot answer a request."""


class OllamaClient:
    def __init__(self, base_url: str | None = None, model: str | None = None):
        self.base_url = (base_url or settings.OLLAMA_BASE_URL).rstrip("/")
        self.model = model or settings.OLLAMA_MODEL

    async def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        max_output_tokens: int | None = None,
        response_schema: dict | None = None,
    ) -> str:
        payload: dict = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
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

        try:
            async with httpx.AsyncClient(
                timeout=settings.OLLAMA_TIMEOUT_SECONDS
            ) as client:
                response = await client.post(
                    f"{self.base_url}/api/chat", json=payload
                )
                response.raise_for_status()
                result = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise OllamaError(
                f"Falha ao comunicar com o Ollama ({type(error).__name__})."
            ) from error

        try:
            content = result["message"]["content"]
        except (KeyError, TypeError) as error:
            raise OllamaError("Resposta inválida recebida do Ollama.") from error

        if not isinstance(content, str):
            raise OllamaError("O Ollama retornou conteúdo em formato inválido.")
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


ollama_client = OllamaClient()
