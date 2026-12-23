# Plano de Arquitetura — Autonomia de IA e Suporte Multi-Provider (`app/core/llm/`)

**Status:** Planejado (rascunho técnico — nada implementado ainda)  
**Data:** 19/12/2026  
**Commit de referência:** `2c36173`  
**Escopo:** tornar o `qa_orchestrator` agnóstico ao provedor de LLM (local ou integrado/nuvem), com um arquivo dedicado por integração, preservando todas as garantias de segurança, determinismo e auditoria do projeto.

> **Ordem decidida (16/12, reafirmada em 19/12/2026):** concluir primeiro todo o escopo do projeto, incluindo a orquestração da Fase 9, com modelo local via Ollama. Os adaptadores remotos (passos 3 e 4 da Seção 11) só começam depois disso, e o **Gemini** é o primeiro deles. Até lá, mudanças nos agentes não devem aumentar o acoplamento ao `ollama_client`.
>
> **Antes da Fase 9 (decidido em 19/12/2026):** executar só a parte local deste plano, ou seja, os passos 1, 2 e 5 da Seção 11 (núcleo `LLMProvider` com `OllamaProvider`, desacoplamento dos agentes, redação no envio, auditoria de provider/modelo com migração do SQLite e perfis de capacidade escolhidos por modelo, incluindo `num_ctx`), mais o benchmark local com 2 ou 3 modelos do passo 6.

---

## 1. Objetivo

Chegar a um ponto em que o **QA Agent Ecosystem** funcione no mesmo nível de qualidade e segurança com **qualquer provedor de IA** — seja local (Ollama, LM Studio, vLLM, llama.cpp server) ou integrado via API (OpenAI, Anthropic, Gemini, OpenRouter, Groq etc.) — sem reescrever os agentes nem enfraquecer as travas determinísticas.

Na prática, "autonomia no sentido de IA" aqui significa:
1. **Troca livre de provider/modelo por configuração**, sem alterar lógica de agentes, serviços ou rotas.
2. **Isolamento real das especificidades de cada integração** em arquivos distintos (`app/core/llm/<provider>.py`).
3. **Adaptação automática de capacidade** (`ProviderProfile`), liberando mais contexto e concorrência quando o modelo permitir — sem quebrar o perfil restrito do `qwen3:4b-instruct` em CPU.
4. **Governança e segurança equivalentes** para modelos locais e remotos (opt-in explícito, redação antes do envio, rastreabilidade de `provider`/`model` na auditoria).
5. **Resiliência operacional** (controle de concorrência, retry/backoff, jobs assíncronos e orquestração multiagente da Fase 9).

---

## 2. O que já está pronto (e não precisa mudar)

Grande parte do valor do ecossistema **já é 100% independente de provider**:
- Extração de unidades Python e resolução de prefixos FastAPI (`app/test_design/units.py`).
- Validação estática AST de testes gerados (`app/automation/codegen.py`).
- As 15 regras estáticas de segurança (`app/security/rules.py`) e casos de teste fixos.
- Localização de falhas e `git log` endurecido (`app/investigation/collector.py`).
- Regras determinísticas de revisão (`app/review/generated_tests.py`, `cases.py`, `reports.py`).
- Checagem de citações (`citation_check`) e prova literal obrigatória.
- Redação de segredos (`redact_secrets` + `describe_redactions`) e limpeza dupla de saída.
- Quality Gate determinístico (`qg-2`), aprovações humanas (`X-Approval-Token`) e persistência SQLite.

---

## 3. Mapa completo do acoplamento atual ao Ollama

O acoplamento está localizado e é pequeno:

| Camada | Arquivos | O que está acoplado |
|---|---|---|
| Cliente | `app/core/ollama.py` | `OllamaClient`, `OllamaError`, singleton `ollama_client`, payloads `/api/chat` e `/api/tags`. |
| Configuração | `app/core/config.py` | Apenas variáveis `OLLAMA_*` (`BASE_URL`, `MODEL`, `TIMEOUT_SECONDS`, `HEALTH_TIMEOUT_SECONDS`, `THINK`, `MAX_OUTPUT_TOKENS`). |
| Agentes (6 arquivos, **12 ocorrências de `/no_think`**) | `app/agents/qa_analyst.py` (1)<br>`app/agents/case_designer.py` (1)<br>`app/agents/automation_engineer.py` (1)<br>`app/agents/bug_investigator.py` (1)<br>`app/agents/security_tester.py` (1)<br>`app/agents/qa_reviewer.py` (7) | Importam `ollama_client` diretamente e embutem `/no_think` (específico do Qwen) em cada `user_prompt`. |
| Serviços e orquestração | `app/main.py`<br>`app/execution/evidence_analysis.py`<br>`app/orchestration/orchestrator.py`<br>`app/test_design/service.py`<br>`app/automation/service.py`<br>`app/investigation/service.py`<br>`app/security/service.py`<br>`app/review/service.py` | Chamam `ollama_client.health_check()`, leem `ollama_client.model` e capturam `OllamaError`. |
| APIs | `app/api/executions.py`<br>`app/api/bug_investigations.py` | Capturam `OllamaError` para mapear respostas HTTP (`502`/`503`). |
| Testes | `tests/test_ollama.py` (e mocks nos demais `test_*.py`) | Simulam `ollama_client` diretamente. |

Além do código, os **limites de prompt/lote** atuais foram calibrados para `qwen3:4b-instruct` (4.096 tokens de contexto em CPU):
- lotes de `2–3` itens;
- trechos entre `1.500` e `3.500` caracteres (`6.000` em relatórios);
- saídas entre `300` e `2.000` tokens (`700` no `QAReviewer`, `900` no `AutomationEngineer`, `1.200` em geral, `2.000` no `TestDesigner` em lote).

---

## 4. Arquitetura alvo: `app/core/llm/` (um arquivo por integração)

Cada provedor tem particularidades reais (autenticação, formato de saída estruturada, controle de raciocínio/thinking, parâmetros de tokens, health check e códigos de erro). Isolar cada integração em um arquivo próprio evita um bloco gigante de `if/elif` e facilita manter e testar cada provider independentemente.

```text
app/core/llm/
├── __init__.py       # exporta get_llm_provider(), LLMProvider, LLMError, LLMUnavailableError, ProviderProfile
├── base.py           # Protocol LLMProvider, ProviderProfile, exceções, semáforo de concorrência e retry/backoff
├── factory.py        # registro/seleção do provider (global e futuro override por agente) + trava ALLOW_REMOTE_LLM
├── ollama.py         # Ollama local (/api/chat, /api/tags, /no_think, think, num_predict, format)
├── openai.py         # OpenAI API (Bearer, response_format json_schema strict, max_completion_tokens)
├── openai_compat.py  # LM Studio, vLLM, llama.cpp server, OpenRouter, Groq (LLM_BASE_URL + fallback json_object)
├── anthropic.py      # Anthropic Messages API (x-api-key, anthropic-version, system separado, tools/JSON schema)
└── gemini.py         # Google Gemini API (x-goog-api-key, systemInstruction, responseSchema)
```

### 4.1 Contrato comum (`base.py`)

```python
class LLMError(RuntimeError):
    """Falha durante comunicação ou resposta inválida de um provider LLM."""

class LLMUnavailableError(LLMError):
    """Provider indisponível, sem credencial ou bloqueado por política (ex.: remoto sem opt-in)."""

@dataclass(frozen=True)
class ProviderProfile:
    max_context_chars: int          # teto de código/relatório enviado por chamada
    max_output_tokens_default: int  # padrão quando o agente não informa teto
    test_design_batch_size: int     # unidades por lote no Test Designer
    security_triage_batch_size: int # achados por lote no Security Tester
    max_concurrency: int            # limite do asyncio.Semaphore
    timeout_seconds: float          # timeout por chamada HTTP
    supports_native_schema: bool    # suporte confiável a JSON Schema estrito

class LLMProvider(Protocol):
    provider_name: str
    model: str
    is_remote: bool
    profile: ProviderProfile

    async def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        max_output_tokens: int | None = None,
        response_schema: dict[str, Any] | None = None,
    ) -> str: ...

    async def health_check(self) -> bool: ...
```

Também ficam em `base.py`:
- **Controle de concorrência (`asyncio.Semaphore`)** por provider (ex.: `1` para Ollama em CPU; maior para APIs externas).
- **Helper opcional de retry com backoff exponencial** para falhas transitórias (`429`, `502`, `503`, `504` e timeouts), respeitando `LLM_MAX_RETRIES`.
- **Utilidades de schema JSON** (ex.: helpers para normalização recursiva de `additionalProperties: false`, remoção de campos não suportados etc.), reutilizáveis pelos adaptadores que precisarem.

---

## 5. Especificidades isoladas por arquivo de integração

| Arquivo | `is_remote` | Autenticação | `system_prompt` | Saída estruturada (`response_schema`) | Parâmetro de tokens / thinking | Health check | Particularidades a tratar ali |
|---|---|---|---|---|---|---|---|
| `ollama.py` | `False` | Nenhuma (local) | Mensagem `role: system` | `payload["format"] = schema` | `options.num_predict` + `think: bool` + injeção de `/no_think` (apenas aqui, quando `not OLLAMA_THINK` e modelo Qwen) | `GET /api/tags` | Timeout longo em CPU (`600s`); contexto curto; truncamento de JSON. |
| `openai.py` | `True` | `Authorization: Bearer $OPENAI_API_KEY` | `role: system` / `developer` | `response_format={"type": "json_schema", "json_schema": {"name": ..., "strict": True, "schema": ...}}` | `max_completion_tokens` (e controle de reasoning effort se modelo de raciocínio) | Validação de chave / `GET /v1/models` (ou check leve em cache) | `strict: true` exige `additionalProperties: false` e `required` com todas as chaves; tratar campo `refusal`; `429`/rate limit. |
| `openai_compat.py` | Configurável (`LLM_IS_REMOTE`, padrão `True` se URL não for loopback) | Bearer opcional (`OPENAI_COMPAT_API_KEY`) | `role: system` | Tenta `json_schema`; **fallback** para `json_object` + instrução explícita do schema no prompt | `max_tokens` (compatível com a maioria dos servidores) | `GET {LLM_BASE_URL}/models` | Cobre **LM Studio, vLLM, llama.cpp, OpenRouter, Groq**; alguns não suportam `strict` nem `/models`; respostas podem vir com fences markdown ```json. |
| `anthropic.py` | `True` | `x-api-key: $ANTHROPIC_API_KEY` + `anthropic-version` | Campo `system` **fora** de `messages` | `tools` com `input_schema` + `tool_choice` forçado (ou saída estruturada nativa quando disponível na versão da API) | `max_tokens` **obrigatório** (e parâmetro de thinking separado se habilitado) | Checagem de chave configurada (sem gerar custo) ou chamada leve em cache | Mensagens estritamente `user`/`assistant`; extração do bloco `tool_use.input` serializado para JSON string; erros `overloaded_error` (529). |
| `gemini.py` | `True` | Header `x-goog-api-key: $GEMINI_API_KEY` (evitar chave na query string para não vazar em logs) | `systemInstruction.parts` | `generationConfig.responseMimeType = "application/json"` + `generationConfig.responseSchema` | `generationConfig.maxOutputTokens` (+ `thinkingConfig` se aplicável) | `GET .../models` leve (sem gerar custo) ou validação de chave | Roles `user`/`model`; sanitizar `responseSchema` (remover propriedades não aceitas pela API REST do Gemini, como `additionalProperties` ou `$schema`); tratar `finishReason == SAFETY` ou `MAX_TOKENS`. |

> **Regra para todos os adaptadores:** retornar sempre `str` (texto ou JSON serializado) e nunca vazar chaves de API, payloads completos ou headers sensíveis nas mensagens de exceção (`LLMError`).

---

## 6. Perfis de capacidade (`ProviderProfile`)

Em vez de espalhar números mágicos nos agentes, o serviço consulta `provider.profile`:

| Parâmetro | Perfil local pequeno (ex.: `qwen3:4b-instruct`, 4K CPU) | Perfil local maior / nuvem (ex.: 14B+, GPT, Claude, Gemini) |
|---|---|---|
| `max_context_chars` | `1.500–3.500` (preserva comportamento atual) | `12.000–32.000` (função/arquivo inteiro sem cortes que escondem `return` ou validações) |
| `max_output_tokens_default` | `1.200` | `4.096` (evita JSON truncado em lotes) |
| `test_design_batch_size` | `3` | `6–10` |
| `security_triage_batch_size` | `2` | `5–10` |
| `max_concurrency` | `1` (evita saturar RAM/swap em CPU) | `3–5` (respeitando rate limits) |
| `timeout_seconds` | `600.0` | `120.0` |
| `supports_native_schema` | `True` | `True` (fallback em `openai_compat`) |

**Ganho imediato:** o `TestDesigner`, o `AutomationEngineer`, o `BugInvestigator` e o `QAReviewer` deixam de sofrer truncamentos artificiais quando usados com modelos maiores, mas continuam funcionando exatamente igual no Ollama 4B.

---

## 7. Configuração proposta (`.env`)

```env
# Seleção global de provider
LLM_PROVIDER=ollama            # ollama | openai | openai_compat | anthropic | gemini
LLM_MODEL=qwen3:4b-instruct    # vazio = padrão do provider selecionado
LLM_TIMEOUT_SECONDS=           # vazio = padrão do ProviderProfile
LLM_MAX_CONCURRENCY=           # vazio = padrão do ProviderProfile
LLM_MAX_RETRIES=2

# Segurança para providers remotos (obrigatório para enviar código/logs para fora da máquina)
ALLOW_REMOTE_LLM=false

# Ollama (local — compatibilidade mantida com variáveis atuais)
OLLAMA_BASE_URL=http://127.0.0.1:11434
OLLAMA_MODEL=qwen3:4b-instruct
OLLAMA_THINK=false
OLLAMA_MAX_OUTPUT_TOKENS=1200
OLLAMA_TIMEOUT_SECONDS=600
OLLAMA_HEALTH_TIMEOUT_SECONDS=5

# OpenAI
OPENAI_API_KEY=
# OPENAI_BASE_URL=https://api.openai.com/v1

# OpenAI-compatível (LM Studio, vLLM, llama.cpp, OpenRouter, Groq...)
LLM_BASE_URL=
OPENAI_COMPAT_API_KEY=
# LLM_IS_REMOTE=true

# Anthropic
ANTHROPIC_API_KEY=
# ANTHROPIC_VERSION=2023-06-01

# Gemini
GEMINI_API_KEY=
```

### Evolução futura: escolha por agente (opcional)
Quando o núcleo estiver estável, a `factory.py` pode aceitar `agent_name: str | None = None` para ler overrides como:
- `LLM_REVIEWER_PROVIDER` / `LLM_REVIEWER_MODEL` (ex.: usar modelo mais forte só na revisão crítica ou no `BugInvestigator`).
- `LLM_SECURITY_PROVIDER` / `LLM_SECURITY_MODEL`.

Sem override, todos os agentes herdam o provider global.

---

## 8. Governança, segurança e auditoria

Suportar APIs externas exige reforçar regras que já existem no projeto:

1. **Opt-in explícito (`ALLOW_REMOTE_LLM=false` por padrão):** se um provider com `is_remote=True` for selecionado sem `ALLOW_REMOTE_LLM=true`, `factory.py` falha fechado (`LLMUnavailableError` → `503`), sem enviar nenhum byte para fora.
2. **Redação obrigatória antes de qualquer chamada:** `redact_secrets` e `describe_redactions` continuam valendo para **todos** os providers (locais e remotos).
3. **Proteção das chaves de API:** nunca incluir `*_API_KEY` em logs, auditoria, respostas HTTP ou mensagens de `LLMError`. Preferir headers (`x-goog-api-key`, `x-api-key`, `Authorization: Bearer`) em vez de query strings.
4. **Rastreabilidade de qual IA respondeu:**
   - `GET /health` passa a informar `llm_provider`, `llm_model`, `llm_remote` e `llm_available` (mantendo campos de compatibilidade se necessário).
   - `AuditStore` e registros SQLite (`test_designs`, `automation_proposals`, `bug_investigations`, `security_scans`, `reviews`) gravam `provider`, `model` e `is_remote`.
5. **Aviso de egress de dados em docs/relatórios:** deixar claro no relatório quando a análise foi enviada a um provedor remoto vs. processada localmente.
6. **Conteúdo não confiável:** todos os prompts de sistema dos 6 agentes mantêm a regra contra prompt injection, independentemente do modelo.

*(Evolução recomendada: registrar também `input_tokens`/`output_tokens` opcionais em metadados de uso para controle de custo em APIs pagas.)*

### 8.1 Lacunas encontradas na revisão do plano (19/12/2026)

Conferidas contra o código no commit `2c36173`:

1. **A redação ainda não cobre todo envio** — *resolvido na etapa 2*, com uma ressalva: no envio só entram formatos que ninguém inventa como dado de exemplo (PEM, `sk-…`, GitHub, AWS, Slack), porque a redação completa trocava senhas de exemplo e credenciais de URL de casos de teste pelo marcador; o texto livre do QA Analyst recebe a redação completa na rota. Hoje ela acontece onde o conteúdo é lido (inspector, collector, reviewer), não no envio. `POST /agents/qa-analyst/run` passa `project_context` ao modelo sem `redact_secrets` (`app/main.py`). Para provedores remotos, a redação deve ficar num ponto único do envio (`base.py`/`factory.py`), aplicado a todo prompt.
2. **O SQLite não tem migração** — *não foi necessária na etapa 2*: todas as tabelas guardam o registro em `payload` JSON, onde entrou o campo `llm` (provedor, modelo, `is_remote`). `app/storage/audit_store.py` só usa `CREATE TABLE IF NOT EXISTS`. As colunas `provider`, `model` e `is_remote` não aparecem num banco que já existe sem `ALTER TABLE` controlado.
3. **A capacidade depende do modelo, não só do provider.** O mesmo `ollama.py` pode servir um modelo de 4B ou de 14B. O `ProviderProfile` precisa ser escolhido por configuração ou por modelo, não fixado por provider.
4. **Os limites variam por agente.** São 15 chamadas com `max_output_tokens` fixo (300, 700, 900, 1.200, 2.000), vários ajustados após truncamentos reais. Em vez de um único `max_output_tokens_default`, preservar o limite de cada agente e aplicar por cima um fator do perfil.
5. **Schemas e saída estruturada.** O modo `strict` da OpenAI exige todas as chaves em `required`. O Gemini exige remover campos do schema. Antes de cada adaptador, auditar os schemas dos 4 agentes que usam `response_schema` (`case_designer`, `automation_engineer`, `security_tester`, `qa_reviewer`). A validação determinística posterior continua sendo a garantia final.
6. **Janela de contexto no Ollama.** Aumentar o tamanho dos trechos não basta: o Ollama usa um `num_ctx` padrão e corta a entrada em silêncio. O perfil precisa definir `options.num_ctx` junto com `max_context_chars`.

---

## 9. Fora do escopo deste plano

Estes temas surgiram junto com o plano, mas têm vida própria e são tratados fora dele:
- **Execução assíncrona (jobs em background / polling)** e **orquestração multiagente (LangGraph)** pertencem à **Fase 9** (ver `DOCUMENTACAO-COMPLETA.md`, Seções 4.1 e 4.4).
- **Fallback entre providers:** só depois dos adaptadores remotos, e nunca de local para remoto sem `ALLOW_REMOTE_LLM=true`.
- **Benchmark comparativo** entre modelos, usando os casos reais do `eclipsee_backend` (bug do `decode("latin-1")`, achados de segurança, `AP-66280bff1023`, `TD-9813e8bef1c7`): fica no passo 6 deste plano.

Ficam **neste** plano: o semáforo de concorrência das chamadas ao modelo e o retry/backoff padronizado (Seção 4.1).

---

## 10. Decisões em aberto antes de implementar

1. **Transporte HTTP:** usar **`httpx` direto** em cada arquivo (recomendado: zero novas dependências, contrato HTTP explícito, mocks simples) ou SDKs oficiais (`openai`, `anthropic`, `google-genai`)?
2. **Granularidade inicial:** começar apenas com **seleção global via `.env`** (recomendado) ou já incluir override por agente / por requisição?
3. **Health check em providers remotos:** validar apenas configuração + cache de `/models` leve (sem gerar custo de tokens) para evitar gasto e latência a cada chamada?
4. **Compatibilidade de nomes:** manter alias temporário `OllamaError = LLMError` e wrapper em `app/core/ollama.py` durante a transição ou migrar todas as referências de uma só vez? *(Decidido na etapa 1: migração de uma vez, sem alias.)*
5. **Chave da API Gemini:** a assinatura "Google Gemini Pro" (app) não inclui chave da API Gemini, que é cobrada à parte no Google AI Studio. Confirmar antes do adaptador `gemini.py`.

---

## 11. Plano de implementação incremental

Cada passo deve manter a suíte inteira verde (com mocks HTTP — sem chave real e sem Ollama):

1. **Núcleo agnóstico + `OllamaProvider`** — *implementado (etapa 1)*: `app/core/llm/{__init__,base,factory,ollama}.py`, limite de chamadas simultâneas (`LLM_MAX_CONCURRENCY`), `/no_think` só em `ollama.py` (família Qwen3, desligado com `OLLAMA_THINK=true`) e os 6 agentes e serviços usando `get_llm_provider()`/`LLMError`. `app/core/ollama.py` foi removido sem alias: os testes simulavam o modelo por caminhos de módulo que mudaram de qualquer forma. O `ProviderProfile` ficou para o passo 5.
2. **Desacoplamento dos 6 agentes, serviços e APIs** — *desacoplamento feito na etapa 1; redação no envio, `/health` e auditoria (`GuardedProvider`, evento `llm_call`, campo `llm` nos registros) feitos na etapa 2*: remover `/no_think` dos agentes; trocar imports de `ollama_client`/`OllamaError` para `get_llm_provider()`/`LLMError`/`LLMUnavailableError`; redação num ponto único do envio (Seção 8.1, item 1); adicionar `provider`/`model`/`is_remote` em `/health` e na auditoria, com migração do SQLite (Seção 8.1, item 2).
3. **Configuração e opt-in remoto:** adicionar `LLM_*`, `ALLOW_REMOTE_LLM=false` e chaves `*_API_KEY` em `config.py` e `.env.example`; testar bloqueio fechado de providers remotos.
4. **Adaptadores distintos + testes unitários com mock HTTP** (Gemini primeiro, conforme decisão):
   - `app/core/llm/gemini.py`;
   - `app/core/llm/openai_compat.py` (destrava LM Studio, vLLM, OpenRouter, Groq e endpoints OpenAI-like);
   - `app/core/llm/anthropic.py`;
   - `app/core/llm/openai.py`.
5. **Conectar `ProviderProfile` aos limites dos agentes/serviços** — *implementado (etapa 3, 23/12/2026) como perfis por modelo (`app/core/llm/profiles.py`, `LLM_PROFILE`), não por provider, conforme a Seção 8.1, itens 3, 4 e 6; ver `DOCUMENTACAO-COMPLETA.md`, Seção 12.5*: substituir constantes fixas de truncamento/lote pela leitura do perfil do provider ativo (mantendo valores atuais como perfil padrão do Ollama 4B).
6. **Validação comparativa e documentação:** rodar benchmark real nos casos do `eclipsee_backend`, atualizar `docs/DOCUMENTACAO-COMPLETA.md` e `README.md`.
