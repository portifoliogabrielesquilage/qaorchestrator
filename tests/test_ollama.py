from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.core.ollama import OllamaClient


@pytest.mark.asyncio
async def test_chat_disables_thinking_by_default() -> None:
    response = httpx.Response(
        200,
        json={"message": {"content": "resultado"}},
        request=httpx.Request("POST", "http://ollama/api/chat"),
    )

    with patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock) as post:
        post.return_value = response
        result = await OllamaClient(base_url="http://ollama").chat("sistema", "usuário")

    assert result == "resultado"
    payload = post.call_args.kwargs["json"]
    assert payload["think"] is False
    assert payload["options"]["num_predict"] == 1200


@pytest.mark.asyncio
async def test_chat_accepts_specific_output_limit() -> None:
    response = httpx.Response(
        200,
        json={"message": {"content": "resultado"}},
        request=httpx.Request("POST", "http://ollama/api/chat"),
    )

    with patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock) as post:
        post.return_value = response
        await OllamaClient(base_url="http://ollama").chat(
            "sistema", "usuário", max_output_tokens=600
        )

    assert post.call_args.kwargs["json"]["options"]["num_predict"] == 600


@pytest.mark.asyncio
async def test_chat_sends_json_schema_as_format() -> None:
    response = httpx.Response(
        200,
        json={"message": {"content": "{}"}},
        request=httpx.Request("POST", "http://ollama/api/chat"),
    )
    schema = {"type": "object", "properties": {"cases": {"type": "array"}}}

    with patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock) as post:
        post.return_value = response
        await OllamaClient(base_url="http://ollama").chat("s", "u", response_schema=schema)
        await OllamaClient(base_url="http://ollama").chat("s", "u")

    assert post.call_args_list[0].kwargs["json"]["format"] == schema
    assert "format" not in post.call_args_list[1].kwargs["json"]
