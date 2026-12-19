"""Contrato comum dos provedores de modelo (LLM).

Agentes e serviços dependem só deste contrato. Particularidades de cada
provedor ou família de modelo (ex.: ``/no_think`` do Qwen3) ficam no
arquivo de integração correspondente.
"""

import asyncio
from typing import Any, Protocol, runtime_checkable


class LLMError(RuntimeError):
    """Falha ao comunicar com o modelo ou resposta inválida."""


class LLMUnavailableError(LLMError):
    """Provedor indisponível ou não configurado."""


@runtime_checkable
class LLMProvider(Protocol):
    provider_name: str
    model: str
    is_remote: bool

    async def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        max_output_tokens: int | None = None,
        response_schema: dict[str, Any] | None = None,
    ) -> str: ...

    async def health_check(self) -> bool: ...


class ConcurrencyLimiter:
    """Limita quantas chamadas ao modelo acontecem ao mesmo tempo.

    Em CPU, chamadas simultâneas disputam RAM e só ficam mais lentas; as
    excedentes esperam aqui, antes de abrir a conexão, para que a espera
    não consuma o timeout da chamada HTTP.

    Mantém um semáforo por event loop: um ``asyncio.Semaphore`` fica preso
    ao primeiro loop que o usa.
    """

    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("O limite de concorrência deve ser pelo menos 1.")
        self.limit = limit
        self._semaphores: dict[asyncio.AbstractEventLoop, asyncio.Semaphore] = {}

    def _semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        semaphore = self._semaphores.get(loop)
        if semaphore is None:
            self._semaphores = {
                known: sem for known, sem in self._semaphores.items() if not known.is_closed()
            }
            semaphore = self._semaphores[loop] = asyncio.Semaphore(self.limit)
        return semaphore

    async def __aenter__(self) -> None:
        await self._semaphore().acquire()

    async def __aexit__(self, *exc_info: object) -> None:
        self._semaphore().release()
