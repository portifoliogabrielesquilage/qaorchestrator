import asyncio
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.core.config import Settings
from app.core.llm import LLMError, LLMProvider, get_llm_provider
from app.core.llm.base import ConcurrencyLimiter
from app.core.llm.factory import create_llm_provider
from app.core.llm.guard import GuardedProvider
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
    assert payload["options"]["temperature"] == 0.1


@pytest.mark.asyncio
async def test_chat_respects_configured_temperature() -> None:
    with (
        patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock) as post,
        patch("app.core.llm.ollama.settings.OLLAMA_TEMPERATURE", 0.0),
    ):
        post.return_value = chat_response()
        await OllamaProvider(base_url="http://ollama").chat("sistema", "usuário")

    assert post.call_args.kwargs["json"]["options"]["temperature"] == 0.0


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
    assert isinstance(provider, GuardedProvider)
    assert isinstance(provider.inner, OllamaProvider)
    assert isinstance(provider, LLMProvider)
    assert provider.is_remote is False

    with pytest.raises(ValueError, match="não suportado"):
        create_llm_provider(Settings(LLM_PROVIDER="gemini"))


def test_default_provider_is_local_ollama() -> None:
    provider = get_llm_provider()
    assert provider.provider_name == "ollama"
    assert provider.is_remote is False


# --- Etapa 2: redação no envio e auditoria de cada chamada -----------------

from app.core.audit import audit_log  # noqa: E402
from app.core.redaction import REDACTED, redact_unambiguous_secrets  # noqa: E402


def test_send_guard_redacts_unambiguous_secrets_only() -> None:
    text = (
        "chave sk-abcdefghijklmnop1234 e aws AKIAABCDEFGHIJKLMNOP\n"
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEabc\n-----END RSA PRIVATE KEY-----\n"
        'caso: {"test_data": ["password=senha123", "socks5://user:pass@127.0.0.1:1080"], '
        '"headers": "Authorization: Bearer token-de-teste-123456", '
        '"jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJlX2Fh"}'
    )
    redacted, count = redact_unambiguous_secrets(text)

    assert count == 3
    assert "sk-abc" not in redacted and "AKIA" not in redacted and "MIIEabc" not in redacted
    # Dados de teste legítimos continuam intactos.
    assert "password=senha123" in redacted
    assert "socks5://user:pass@127.0.0.1:1080" in redacted
    assert "Bearer token-de-teste-123456" in redacted
    assert "eyJhbGciOiJIUzI1NiJ9" in redacted


def test_send_guard_does_not_count_already_redacted_values() -> None:
    text = f"chave = {REDACTED}"
    assert redact_unambiguous_secrets(text) == (text, 0)


class FakeProvider:
    provider_name = "fake"
    model = "fake-1b"
    is_remote = False

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.prompts: list[str] = []

    async def chat(self, system_prompt, user_prompt, max_output_tokens=None, response_schema=None):
        self.prompts.append(user_prompt)
        if self.error:
            raise self.error
        return "resposta"

    async def health_check(self) -> bool:
        return True


@pytest.mark.asyncio
async def test_guard_redacts_before_sending_and_audits_the_call() -> None:
    inner = FakeProvider()
    guarded = GuardedProvider(inner)

    result = await guarded.chat("sistema", "use a chave sk-segredo1234567890abcd", response_schema={"type": "object"})

    assert result == "resposta"
    assert "segredo" not in inner.prompts[0]
    event = audit_log.events[-1]
    assert event["operation"] == "llm_call" and event["status"] == "success"
    assert event["provider"] == "fake" and event["model"] == "fake-1b" and event["is_remote"] is False
    assert event["redactions"] == 1 and event["structured"] is True
    assert event["response_chars"] == len("resposta")
    # O conteúdo do prompt e da resposta não vai para a auditoria.
    assert "segredo" not in str(event) and "resposta" not in str(event.values())


@pytest.mark.asyncio
async def test_guard_audits_failures_and_reraises() -> None:
    guarded = GuardedProvider(FakeProvider(error=LLMError("caiu")))

    with pytest.raises(LLMError):
        await guarded.chat("s", "u")

    event = audit_log.events[-1]
    assert event["operation"] == "llm_call"
    assert event["status"] == "error" and event["error_type"] == "LLMError"


# --- Perfis por modelo (etapa 3) ---

from app.core.llm.profiles import PROFILES, choose_profile, parse_parameter_size, resolve_profile  # noqa: E402


class SizedProvider(FakeProvider):
    def __init__(self, capacity) -> None:
        super().__init__()
        self._capacity = capacity
        self.capacity_calls = 0
        self.configured = None

    def capacity(self):
        self.capacity_calls += 1
        return self._capacity

    def configure(self, profile) -> None:
        self.configured = profile


def test_parameter_sizes_are_parsed_in_billions() -> None:
    assert parse_parameter_size("4.0B") == 4.0
    assert parse_parameter_size("14.8B") == 14.8
    assert round(parse_parameter_size("494.03M"), 3) == 0.494
    assert parse_parameter_size("") is None and parse_parameter_size("grande") is None


def test_auto_profile_follows_model_size_and_respects_context() -> None:
    assert choose_profile({"parameters_billions": 4.0, "context_length": 262144})[0].name == "pequeno"
    assert choose_profile({"parameters_billions": 8.0, "context_length": 131072})[0].name == "medio"
    assert choose_profile({"parameters_billions": 14.8, "context_length": 40960})[0].name == "grande"
    # Modelo grande com contexto curto desce até caber.
    profile, reason = choose_profile({"parameters_billions": 32.0, "context_length": 8192})
    assert profile.name == "medio" and "8192" in reason
    assert choose_profile(None)[0].name == "pequeno"
    assert choose_profile({"parameters_billions": None})[0].name == "pequeno"


def test_profile_setting_can_be_fixed_and_is_validated() -> None:
    profile, source, _ = resolve_profile("grande", {"parameters_billions": 4.0})
    assert profile.name == "grande" and source == "configurado"
    with pytest.raises(ValueError):
        resolve_profile("enorme", None)


def test_small_profile_keeps_every_calibrated_value() -> None:
    from app.project_analysis.chunking import DEFAULT_LIMITS, chunk_limits_for
    from app.project_analysis.synthesis import DEFAULT_SYNTHESIS_LIMITS, synthesis_limits_for

    small = PROFILES["pequeno"]
    assert small.num_ctx is None
    assert (small.input(3_500), small.output(1_200), small.batch(3)) == (3_500, 1_200, 3)
    assert chunk_limits_for(small) == DEFAULT_LIMITS
    assert synthesis_limits_for(small) == DEFAULT_SYNTHESIS_LIMITS
    medium = PROFILES["medio"]
    assert chunk_limits_for(medium).max_chunk_chars == 7_000
    assert synthesis_limits_for(medium).max_input_chars == 7_000


@pytest.mark.asyncio
async def test_guard_scales_output_by_profile_and_audits_the_base_limit() -> None:
    inner = SizedProvider({"parameters_billions": 8.0, "context_length": 32768})
    inner.limits = []
    original_chat = inner.chat

    async def recording_chat(**kwargs):
        inner.limits.append(kwargs["max_output_tokens"])
        return await original_chat(**kwargs)

    inner.chat = recording_chat
    guarded = GuardedProvider(inner, profile_setting="auto")

    await guarded.chat("s", "u", max_output_tokens=1_200)
    await guarded.chat("s", "u", max_output_tokens=700)

    assert inner.limits == [1_800, 1_050]
    assert inner.capacity_calls == 1  # detecção uma vez só
    assert inner.configured.name == "medio"
    event = audit_log.events[-1]
    assert event["max_output_tokens"] == 1_050 and event["base_max_output_tokens"] == 700
    assert guarded.describe()["profile"] == "medio"
    described = guarded.describe_profile()
    assert described["source"] == "automatico" and described["capacity"]["parameters_billions"] == 8.0


def test_unknown_capacity_falls_back_to_small_and_retries_later() -> None:
    inner = SizedProvider(None)
    guarded = GuardedProvider(inner, profile_setting="auto")
    assert guarded.profile.name == "pequeno"
    assert guarded.profile.name == "pequeno"
    assert inner.capacity_calls == 1  # não insiste a cada chamada
    guarded._profile_retry_at = 0.0
    inner._capacity = {"parameters_billions": 14.0, "context_length": 32768}
    assert guarded.profile.name == "grande"


@pytest.mark.asyncio
async def test_ollama_sends_num_ctx_and_longer_timeout_only_for_bigger_profiles() -> None:
    provider = OllamaProvider(base_url="http://ollama")
    with (
        patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock) as post,
        patch.object(httpx, "AsyncClient", wraps=httpx.AsyncClient) as client,
    ):
        post.return_value = chat_response()
        await provider.chat("s", "u")
        small_payload = post.call_args.kwargs["json"]
        small_timeout = client.call_args.kwargs["timeout"]
        provider.configure(PROFILES["grande"])
        await provider.chat("s", "u")
        big_payload = post.call_args.kwargs["json"]
        big_timeout = client.call_args.kwargs["timeout"]

    assert "num_ctx" not in small_payload["options"]
    assert big_payload["options"]["num_ctx"] == 16_384
    assert big_timeout == small_timeout * 2


def test_ollama_capacity_reads_size_and_context_from_api_show() -> None:
    response = httpx.Response(
        200,
        json={
            "details": {"parameter_size": "8.2B", "family": "qwen3", "quantization_level": "Q4_K_M"},
            "model_info": {"qwen3.context_length": 40960, "general.architecture": "qwen3"},
        },
        request=httpx.Request("POST", "http://ollama/api/show"),
    )
    with patch.object(httpx, "post", return_value=response) as post:
        capacity = OllamaProvider(base_url="http://ollama", model="qwen3:8b").capacity()
    assert post.call_args.kwargs["json"] == {"model": "qwen3:8b"}
    assert capacity["parameters_billions"] == 8.2 and capacity["context_length"] == 40960
    with patch.object(httpx, "post", side_effect=httpx.ConnectError("fora do ar")):
        assert OllamaProvider(base_url="http://ollama").capacity() is None
