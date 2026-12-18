# API e operação local

## Preparação

```bash
cd ~/qa_orchestrator
source .venv/bin/activate
```

## Modelo recomendado

```bash
ollama list
ollama pull qwen3:4b-instruct
```

No `.env`:

```env
OLLAMA_MODEL=qwen3:4b-instruct
OLLAMA_THINK=false
OLLAMA_MAX_OUTPUT_TOKENS=1200
```

## Executar e verificar

```bash
# Usa API_HOST e API_PORT do .env (padrão 127.0.0.1:8000)
python -m app.main
# ou, com recarga automática durante o desenvolvimento:
uvicorn app.main:app --host 127.0.0.1 --port 8002 --reload
curl http://127.0.0.1:8002/health
curl http://127.0.0.1:8002/metrics
pytest -q
```

## Analisar

```bash
curl -X POST http://127.0.0.1:8002/agents/qa-analyst/run \
  -H "Content-Type: application/json" \
  -d '{
    "project_name": "Sistema de gerenciamento",
    "objective": "Identificar riscos de qualidade",
    "project_context": "O sistema possui login, cadastro de usuários e recuperação de senha."
  }'
```

Além de `analysis`, a resposta contém `structured_analysis` com `summary`,
`problems`, `risks`, `test_scenarios`, `recommendations`, `investigations` e
`raw_text`. Cada resposta também possui `request_id` e o header `X-Request-ID`.

## Inspeção segura de repositório

Configure primeiro uma raiz autorizada no `.env`:

```env
REPOSITORY_ALLOWED_ROOTS=/home/esquilage/qa_orchestrator
```

Reinicie a API e consulte o inventário:

```bash
curl -X POST http://127.0.0.1:8002/repositories/inspect \
  -H "Content-Type: application/json" \
  -d '{"repository_path":"/home/esquilage/qa_orchestrator","max_files":200}'
```

O endpoint lista apenas metadados e não executa comandos nem retorna conteúdo
de arquivos sensíveis.

Para incluir conteúdo controlado na inspeção:

```bash
curl -X POST http://127.0.0.1:8002/repositories/inspect \
  -H "Content-Type: application/json" \
  -d '{"repository_path":"/home/esquilage/qa_orchestrator","include_content":true}'
```

Para analisar o repositório com o `QAAnalyst`:

```bash
curl -X POST http://127.0.0.1:8002/repositories/analyze \
  -H "Content-Type: application/json" \
  -d '{
    "repository_path":"/home/esquilage/qa_orchestrator",
    "project_name":"QA Agent Ecosystem",
    "objective":"Identificar riscos de qualidade",
    "include_content":true
  }'
```

O conteúdo enviado ao modelo é marcado como não confiável e passa por limites
de tamanho e redação de padrões de segredo. Repositórios maiores são divididos
em lotes e consolidados automaticamente. Por padrão há uma consolidação de até
1200 tokens; `max_consolidation_blocks` pode ser definido entre 1 e 3 para
controlar o modo de consolidação.

Respostas de erro de `/repositories/analyze`:

| Status | Situação |
|---|---|
| `400` | Falha de leitura do repositório (permissão, E/S). |
| `403` | Caminho fora da allowlist. |
| `503` | Ollama indisponível (verificado antes da análise). |
| `502` | Falha durante a chamada ao modelo. |

Todas são registradas na auditoria e contabilizadas em `/metrics`.

## Execução controlada (Fase 3)

Configure no `.env` um token conhecido apenas por quem aprova:

```env
APPROVAL_TOKEN=<valor-secreto-longo>
```

Sem ele, aprovações retornam `503` e nada é executado. Fluxo:

```bash
# 1. Consultar comandos e limites
curl http://127.0.0.1:8002/executions/policy

# 2. Solicitar (fica 'pending')
curl -X POST http://127.0.0.1:8002/executions/requests \
  -H "Content-Type: application/json" \
  -d '{"repository_path":"/home/esquilage/qa_orchestrator","command":"pytest",
       "arguments":["-q","tests"],"requested_by":"seu-nome","justification":"Regressão"}'

# 3. Aprovar (ou /reject) — ação humana
curl -X POST http://127.0.0.1:8002/executions/requests/EXR-…/approve \
  -H "Content-Type: application/json" -H "X-Approval-Token: $APPROVAL_TOKEN" \
  -d '{"decided_by":"seu-nome","note":"ok"}'

# 4. Executar (uso único, dentro do prazo da aprovação)
curl -X POST http://127.0.0.1:8002/executions/requests/EXR-…/run

# 5. Consultar evidência e analisar
curl http://127.0.0.1:8002/evidences/EV-…
curl -X POST http://127.0.0.1:8002/executions/analyze \
  -H "Content-Type: application/json" \
  -d '{"project_name":"QA Agent Ecosystem","objective":"Avaliar a suíte","evidence_ids":["EV-…"]}'
```

Também: `GET /executions/requests?status=pending` e
`GET /executions/requests/{id}`.

| Status | Situação |
|---|---|
| `400` | Ferramenta não instalada. |
| `403` | Caminho fora da allowlist, comando/argumento não permitido ou token inválido. |
| `404` | Solicitação ou evidência inexistente. |
| `409` | Status não permite a operação (sem aprovação, já executada, rejeitada, expirada). |
| `429` | Limite de execuções simultâneas atingido. |
| `503` | Aprovações desabilitadas (sem `APPROVAL_TOKEN`) ou Ollama indisponível. |

O banco fica em `AUDIT_DB_PATH` (padrão `data/qa_orchestrator.db`, ignorado
pelo Git). Limites ajustáveis no `.env`: `EXECUTION_TIMEOUT_SECONDS`,
`EXECUTION_MAX_OUTPUT_BYTES`, `EXECUTION_MAX_MEMORY_MB`,
`EXECUTION_MAX_CPU_SECONDS`, `EXECUTION_MAX_FILE_SIZE_MB`,
`EXECUTION_MAX_CONCURRENCY` e `APPROVAL_TTL_SECONDS`.

## Sessões de QA (Fase 4)

```bash
# 1. Criar a sessão (inspeciona, analisa, planeja e cria as solicitações)
curl -X POST http://127.0.0.1:8002/qa-runs \
  -H "Content-Type: application/json" \
  -d '{"repository_path":"/home/esquilage/qa_orchestrator","project_name":"QA Agent Ecosystem",
       "objective":"Avaliar a qualidade","requested_by":"seu-nome"}'
# -> state: awaiting_approval, approval_ids: ["EXR-…"]

# 2. Aprovar (ou rejeitar) cada solicitação — ação humana (Fase 3)
curl -X POST http://127.0.0.1:8002/executions/requests/EXR-…/approve \
  -H "Content-Type: application/json" -H "X-Approval-Token: $APPROVAL_TOKEN" \
  -d '{"decided_by":"seu-nome"}'

# 3. Avançar: executa, avalia o gate e gera a análise final
curl -X POST http://127.0.0.1:8002/qa-runs/RUN-…/advance

# 4. Relatório consolidado
curl http://127.0.0.1:8002/qa-runs/RUN-…/report
```

Opções em `POST /qa-runs`: `max_files`, `verifications` (lista de
`{command, arguments, required, reason}`, substitui o plano automático),
`include_context_analysis` e `include_final_analysis` (padrão `true`; desligue
para respostas rápidas). Também: `GET /qa-runs` e `GET /qa-runs/{id}`.

| Status | Situação |
|---|---|
| `403` | Repositório fora da allowlist. |
| `404` | Sessão inexistente. |
| `409` | A sessão foi alterada por outra requisição ao mesmo tempo. |
| `429` | Limite de execuções simultâneas; chame `advance` de novo depois. |

## Test Designer (Fase 5)

```bash
# Só listar as unidades testáveis (rápido, sem modelo)
curl -X POST http://127.0.0.1:8002/test-designs \
  -H "Content-Type: application/json" \
  -d '{"repository_path":"/home/esquilage/qa_orchestrator","requested_by":"seu-nome","generate":false}'

# Gerar casos para um arquivo (cada lote de até 3 unidades leva ~1–2 min)
curl -X POST http://127.0.0.1:8002/test-designs \
  -H "Content-Type: application/json" \
  -d '{"repository_path":"/home/esquilage/qa_orchestrator","requested_by":"seu-nome",
       "paths":["app/core/metrics.py"],"max_units":3}'

# Modo per_type: uma chamada por unidade e tipo (~4 min para 3 unidades)
curl -X POST http://127.0.0.1:8002/test-designs \
  -H "Content-Type: application/json" \
  -d '{"repository_path":"/home/esquilage/qa_orchestrator","requested_by":"seu-nome",
       "paths":["app/core/metrics.py"],"max_units":3,"mode":"per_type"}'

# Exportar
curl "http://127.0.0.1:8002/test-designs/TD-…/export?format=markdown"
curl "http://127.0.0.1:8002/test-designs/TD-…/export?format=json"
```

## Automation Engineer (Fase 6)

```bash
# Gerar testes para casos escolhidos de um desenho (~10–30 s por caso)
curl -X POST http://127.0.0.1:8002/automation-proposals \
  -H "Content-Type: application/json" \
  -d '{"design_id":"TD-…","case_ids":["TC-005","TC-008"],"requested_by":"seu-nome"}'

# Playwright (só endpoints): informe a URL da API a testar
#   "framework":"playwright","base_url":"http://127.0.0.1:8002"

# Baixar o diff e aplicar na raiz do repositório
curl -s http://127.0.0.1:8002/automation-proposals/AP-…/diff > /tmp/proposta.diff
git apply --check /tmp/proposta.diff && git apply /tmp/proposta.diff
```

## Bug Investigator (Fase 7)

```bash
# O QA relata a falha que observou (ao menos um dos três campos)
curl -X POST http://127.0.0.1:8002/bug-investigations \
  -H "Content-Type: application/json" \
  -d '{"repository_path":"/caminho/do/repo","requested_by":"seu-nome",
       "description":"POST /api/x retorna 500 ao enviar lista vazia",
       "test_output":"<saída do pytest>","logs":"<trecho do log>"}'

# Relatório em Markdown (com aviso se houver citação inválida)
curl -s http://127.0.0.1:8002/bug-investigations/BI-…/report
```

## Security Tester (Fase 7b)

```bash
# Varredura estática + triagem pelo modelo (lotes de 3 achados, ~1–2 min cada)
curl -X POST http://127.0.0.1:8002/security-scans \
  -H "Content-Type: application/json" \
  -d '{"repository_path":"/caminho/do/repo","requested_by":"seu-nome"}'
# Só as regras, sem modelo (segundos): "triage": false

# Relatório em Markdown; os casos de teste ficam no desenho TD-… (design_id)
curl -s http://127.0.0.1:8002/security-scans/SS-…/report

# Descartar falso positivo ou risco aceito (decisão humana, com token)
curl -X POST http://127.0.0.1:8002/security-scans/SS-…/findings/SF-001/dismiss \
  -H "X-Approval-Token: $APPROVAL_TOKEN" -H "Content-Type: application/json" \
  -d '{"decided_by":"seu-nome","reason":"nomes de coluna montados pelo próprio código"}'

# Levar a análise ao Quality Gate de uma sessão de QA
#   POST /qa-runs com "security_scan_id":"SS-…" (mesmo repositório)
```

## QA Reviewer (Fase 8)

```bash
# Revisar uma proposta de automação (~1 min por teste; correções só onde as regras apontam)
curl -X POST http://127.0.0.1:8002/reviews \
  -H "Content-Type: application/json" \
  -d '{"target_id":"AP-…","requested_by":"seu-nome"}'
# Só regras, em segundos: "use_model": false

curl -s http://127.0.0.1:8002/reviews/RV-…/report   # vereditos e motivos
curl -s http://127.0.0.1:8002/reviews/RV-…/diff     # testes corrigidos aceitos
```

## Observação sobre portas

A porta `8000` estava ocupada por outra aplicação. A porta `8002` foi usada
para evitar conflito durante a validação. A porta padrão ainda é `8000`.
Para alterá-la, defina `API_PORT` no `.env` e inicie com `python -m app.main`;
com `uvicorn` diretamente, a opção `--port` é que vale.
