# Fase 6 — Automation Engineer

## Objetivo

Converter casos de teste revisados por um humano (Fase 5) em código de teste
automatizado, entregue como **proposta de diff**, sem escrever nem executar
nada no repositório.

## Decisões de escopo (alinhadas com o usuário em 15/12/2026)

| Tema | Decisão |
|---|---|
| Escrita | Só propor o diff; o humano aplica com `git apply` |
| Seleção | O humano escolhe os casos (`case_ids`) de um desenho `TD-…` |
| Ferramentas | Pytest e Playwright |
| Isolamento | Atual (nada é executado nesta fase) |

## Fora do escopo

- Escrever arquivos no repositório ou executar os testes gerados.
- Playwright com navegador (testes de interface): as unidades da Fase 5 são
  funções e endpoints, não páginas. Nesta fase, Playwright testa **endpoints**
  pela API de requisições síncrona.

## Fluxo

```text
TD-… + TC-… escolhidos -> para cada caso:
   AutomationEngineer (1 chamada por caso, JSON Schema: imports + test_code)
   contexto: trecho da unidade, import do módulo, app FastAPI (rotas, com
             prefixos), __init__ da classe (métodos), conftest.py e um teste
             existente do projeto, regras/modelo do framework
-> validação estática (AST, nada é executado)
-> arquivo tests/generated/test_ap_<id>.py (+ __init__.py se tests/ for pacote)
-> diff unificado (aplicável com git apply) -> SQLite
```

## Validação estática do código gerado

| Regra | Rejeição |
|---|---|
| Exatamente uma função de teste e nada mais no corpo | sim |
| `async def` | sim (pytest e pytest-playwright usam testes síncronos) |
| Ao menos uma verificação (`assert`, `pytest.raises`, `expect`) | sim |
| Imports: biblioteca padrão, `pytest`, `playwright`, `httpx`, `fastapi`, `starlette`, `pydantic` e pacotes do próprio projeto | outros são rejeitados |
| Módulos proibidos: `subprocess`, `socket`, `ctypes`, `multiprocessing`, `shutil`, `pty`, `requests`, `urllib` | sim |
| Chamadas proibidas: `eval`, `exec`, `compile`, `__import__`, `os.system`, `os.popen`, `os.remove` etc. | sim |
| Playwright: fixture `playwright` e uso da constante `BASE_URL` | sim |
| Fixtures fora das padrão (`tmp_path`, `monkeypatch`, `capsys`, `caplog`) | aviso |
| Imports de dependências declaradas pelo projeto (`requirements*.txt`, `pyproject.toml`) | aceitos (proibidos continuam bloqueados) |
| Nome lido no teste que não é importado, parâmetro, atribuído nem builtin | sim (`pytest` usado sem import é acrescentado) |
| Import do próprio projeto cujo módulo ou nome não existe, usado pelo teste | sim; imports sem uso são removidos |
| `TestClient` sem `with` (lifespan não roda) | aviso |

A função é renomeada para `test_tc_<n>` e recebe uma docstring com o ID, o
tipo, o título e o resultado esperado do caso (rastreabilidade). Rejeições
guardam o motivo e um trecho da resposta do modelo (`raw_excerpt`).

A validação estática **não garante que o teste esteja correto**: só que é
seguro de revisar e sintaticamente utilizável.

## Endpoints

| Método | Caminho | Descrição |
|---|---|---|
| `POST` | `/automation-proposals` | Gera a proposta (`design_id`, `case_ids` até 10, `framework`, `base_url`, `requested_by`) |
| `GET` | `/automation-proposals` | Lista |
| `GET` | `/automation-proposals/{id}` | Proposta completa (arquivos, testes, rejeitados, chamadas) |
| `GET` | `/automation-proposals/{id}/diff` | Diff para `git apply` |

Erros: `404` desenho/proposta inexistente ou sem diff, `400` caso inexistente
ou arquivo de destino já existe, `403` repositório fora da allowlist, `503`
Ollama indisponível. Status: `completed`, `partial` (algum caso rejeitado) ou
`failed` (nenhum teste válido). Auditoria: `operation = automation_proposal`.

Para aplicar, na raiz do repositório:

```bash
curl -s http://127.0.0.1:8002/automation-proposals/AP-…/diff > /tmp/proposta.diff
git apply --check /tmp/proposta.diff && git apply /tmp/proposta.diff
```

`git apply` funciona mesmo fora de um repositório Git. Testes Playwright exigem
`pip install pytest-playwright && playwright install` antes de rodar.

## Critérios de conclusão

- [x] Proposta de testes como diff, sem escrita nem execução.
- [x] Seleção humana dos casos.
- [x] Pytest e Playwright (endpoints).
- [x] Validação estática com bloqueio de imports e chamadas perigosas.
- [x] Persistência em SQLite, auditoria e endpoints.
- [x] Testes automatizados (validação, montagem, `git apply`, API, erros).
- [x] Geração real validada e diff aplicado numa cópia do repositório.

## Validação realizada (15/12/2026)

Banco: cópia do banco do usuário. Repositório real não alterado.

**Pytest** — casos TC-005, TC-006, TC-008 e TC-015 de `TD-cccd6223e66c` (os
marcados como corretos na revisão manual):

| Tentativa | Resultado ao aplicar numa cópia e rodar |
|---|---|
| 1ª (`AP-3d8d740ae582`, ~1 min 14 s) | 2 passam, 2 falham: TC-015 usou `Metrics(requests_total=0)` (construtor inventado); TC-006 compara com o relógio lido depois |
| 2ª, com o `__init__` da classe no prompt (`AP-efd8798b4530`, ~1 min 8 s) | **3 passam**, 1 falha: TC-006 supõe duração fixa de 1 s, mas o código usa `perf_counter()` |

**Playwright** — caso positivo de `GET /metrics` (`TD-447f060a30cb`):

| Tentativa | Resultado |
|---|---|
| Só com regras | Rejeitado: `async def`, endereço fixo no lugar de `BASE_URL`, método inexistente |
| Com modelo de código pronto no prompt (`AP-f725dca83c0f`) | `completed`; teste síncrono com `BASE_URL`, status 200 e corpo numérico — correto. Não executado (Playwright não instalado) |

**Aplicação pelo usuário (15/12/2026):** proposta `AP-b7032ef059c7` (TC-005,
TC-008, TC-015 de `TD-cccd6223e66c`), gerada em ~45 s, aplicada no repositório
real com `git apply` e executada com `pytest -q tests/generated`: **3 passed**.
Os arquivos `tests/generated/__init__.py` e
`tests/generated/test_ap_b7032ef059c7.py` passaram a fazer parte da suíte.

**Demonstração com repositório externo (`eclipsee_backend`, 15–16/12/2026):**
projeto FastAPI + SQLModel. Desenho `TD-9813e8bef1c7` (19 casos, 9 unidades);
18 casos não-borda enviados ao Automation Engineer. Nada executado; código
revisado manualmente contra o repositório.

| Rodada | Aceitos | Corretos na revisão | Correção aplicada depois |
|---|---|---|---|
| 1 | 9 | 4 | imports de dependências do projeto, prefixos de rota, nomes indefinidos |
| 2 | 13 | 5 (arquivos cairiam por import inventado) | conferência de imports do projeto |
| 3 | 15 | 4 (+3 sem `lifespan`) | padrão de testes do projeto no prompt, `with TestClient` |
| 4 | 14 | 6 | imports óbvios esquecidos (`io`, `pytest`, símbolo testado) |
| 4b (só os 4 rejeitados) | 4 de 4 | +1 (TC-010) | — |

Resultado final: 7 de 18 testes corretos (TC-006, TC-009, TC-010, TC-012,
TC-016, TC-017, TC-018). Os erros restantes não são detectáveis sem executar:
expectativas erradas vindas do desenho (TC-003, TC-004, TC-011, TC-015),
métodos inventados em objetos reais (`app.test_client()`), uso errado de
bibliotecas e dependência da ordem dos testes. Achado real no projeto: em
`import_dictionary`, o `decode("latin-1")` nunca falha, então o erro 400 de
codificação é inalcançável.

## Limites conhecidos

- O modelo de 4B escreve testes plausíveis que podem estar errados (ex.:
  tempo real tratado como fixo). Revisar e rodar antes de manter é obrigatório.
- O trecho da unidade vem do desenho da Fase 5; se o código mudou depois, o
  teste pode ficar desatualizado.
- Um caso por chamada: ~10–30 s por caso em CPU.

## Status

**Fase 6 concluída.**
