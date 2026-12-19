import asyncio
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.core.config import Settings
from app.core.llm import LLMError, LLMProvider, get_llm_provider
from app.core.llm.base import ConcurrencyLimiter
from app.core.llm.factory import create_llm_provider
from app.core.llm.ollama import OllamaProvider


def chat_response(content: str = "resultado") -> httpx.Response:
    return httpx.Response(
        200,
        json={"message": {"content": content}},
        request=httpx.Request("POST", "http://ollama/api/chat"),
    )


@pytest.mark.asyncio
async def test_chat_disables_thinking_by_default() -> None:
    with patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock) as post:
        post.return_value = chat_response()
        result = await OllamaProvider(base_url="http://ollama").chat("sistema", "usuário")

    assert result == "resultado"
    payload = post.call_args.kwargs["json"]
    assert payload["think"] is False
    assert payload["options"]["num_predict"] == 1200


@pytest.mark.asyncio
async def test_chat_accepts_specific_output_limit() -> None:
    with patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock) as post:
        post.return_value = chat_response()
        await OllamaProvider(base_url="http://ollama").chat(
            "sistema", "usuário", max_output_tokens=600
        )

    assert post.call_args.kwargs["json"]["options"]["num_predict"] == 600


@pytest.mark.asyncio
async def test_chat_sends_json_schema_as_format() -> None:
    schema = {"type": "object", "properties": {"cases": {"type": "array"}}}

    with patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock) as post:
        post.return_value = chat_response("{}")
        await OllamaProvider(base_url="http://ollama").chat("s", "u", response_schema=schema)
        await OllamaProvider(base_url="http://ollama").chat("s", "u")

    assert post.call_args_list[0].kwargs["json"]["format"] == schema
    assert "format" not in post.call_args_list[1].kwargs["json"]


def sent_user_prompt(post: AsyncMock) -> str:
    return post.call_args.kwargs["json"]["messages"][1]["content"]


@pytest.mark.asyncio
async def test_no_think_is_added_only_for_qwen3() -> None:
    with patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock) as post:
        post.return_value = chat_response()
        await OllamaProvider(base_url="http://ollama", model="qwen3:4b-instruct").chat("s", "Analise.")
        assert sent_user_prompt(post) == "/no_think\nAnalise."

        await OllamaProvider(base_url="http://ollama", model="llama3.1:8b").chat("s", "Analise.")
        assert sent_user_prompt(post) == "Analise."


@pytest.mark.asyncio
async def test_no_think_is_not_added_when_thinking_is_enabled() -> None:
    with (
        patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock) as post,
        patch("app.core.llm.ollama.settings.OLLAMA_THINK", True),
    ):
        post.return_value = chat_response()
        await OllamaProvider(base_url="http://ollama", model="qwen3:4b").chat("s", "Analise.")

    assert sent_user_prompt(post) == "Analise."
    assert post.call_args.kwargs["json"]["think"] is True


@pytest.mark.asyncio
async def test_communication_failure_raises_llm_error() -> None:
    with patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock) as post:
        post.side_effect = httpx.ConnectError("recusada")
        with pytest.raises(LLMError, match="ConnectError"):
            await OllamaProvider(base_url="http://ollama").chat("s", "u")


@pytest.mark.asyncio
async def test_calls_beyond_the_limit_wait_in_line() -> None:
    active = 0
    peak = 0

    async def slow_post(*args: object, **kwargs: object) -> httpx.Response:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return chat_response()

    provider = OllamaProvider(base_url="http://ollama", max_concurrency=1)
    with patch.object(httpx.AsyncClient, "post", side_effect=slow_post):
        results = await asyncio.gather(*(provider.chat("s", "u") for _ in range(3)))

    assert results == ["resultado"] * 3
    assert peak == 1


def test_concurrency_limit_must_be_positive() -> None:
    with pytest.raises(ValueError):
        ConcurrencyLimiter(0)


def test_factory_builds_ollama_and_rejects_unknown_provider() -> None:
    provider = create_llm_provider(Settings(LLM_PROVIDER="Ollama"))
    assert isinstance(provider, OllamaProvider)
    assert isinstance(provider, LLMProvider)
    assert provider.is_remote is False

    with pytest.raises(ValueError, match="não suportado"):
        create_llm_provider(Settings(LLM_PROVIDER="gemini"))


def test_default_provider_is_local_ollama() -> None:
    provider = get_llm_provider()
    assert provider.provider_name == "ollama"
    assert provider.is_remote is False
