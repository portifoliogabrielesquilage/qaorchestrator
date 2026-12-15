# Fase 3 — Execução controlada de testes e coleta de evidências

## Objetivo

Permitir a execução controlada de verificações e suítes de testes em
repositórios autorizados, mediante aprovação humana explícita, coletando
evidências verificáveis e persistindo a trilha de auditoria.

## Escopo

- Fluxo de solicitação e aprovação humana (Human-in-the-Loop) antes de
  qualquer execução.
- Execução somente de comandos de uma allowlist explícita, sem shell.
- Limites rígidos de tempo, memória, CPU, concorrência e tamanho de saída.
- Captura de `exit_code`, `stdout`, `stderr`, duração e comando efetivamente
  executado como evidência.
- Persistência de auditoria, aprovações e resultados em SQLite.
- Envio de evidências estruturadas ao `QAAnalyst`.

## Fora do escopo

- Escrita, criação ou edição de arquivos no repositório.
- Operações Git de escrita.
- Comandos arbitrários ou acesso irrestrito ao shell.
- Multiagentes, LangGraph, ChromaDB e interface web.

## Componentes — Implementado

| Componente | Arquivo | Responsabilidade |
|---|---|---|
| `CommandExecutionPolicy` | `app/execution/policy.py` | Allowlist de comandos, flags, valores e caminhos; monta o `argv` final. |
| `AuditStore` | `app/storage/audit_store.py` | SQLite: eventos de auditoria, solicitações e evidências. |
| `ApprovalService` | `app/execution/approvals.py` | Ciclo de vida das solicitações e execução de solicitações aprovadas. |
| `CommandExecutor` | `app/execution/executor.py` | Processo isolado, limites de recursos, captura e redação de saída. |
| Endpoints | `app/api/executions.py` | Solicitar, aprovar, rejeitar, executar, consultar e analisar. |

## Ciclo de vida

```text
pending --aprovar (token)--> approved --run--> running --> executed (processo terminou)
   |                            |                     \--> failed   (timeout ou erro ao iniciar)
   +--rejeitar (token)--> rejected <--rejeitar--+
                                approved --prazo vencido--> expired
```

- Toda transição é atômica (`UPDATE ... WHERE status IN (...)`): uma aprovação
  vale para **uma única** execução.
- Aprovações expiram após `APPROVAL_TTL_SECONDS` (padrão 900 s).
- Antes de executar, o comando é **revalidado** contra a política e a allowlist
  atuais; se o `argv` divergir do aprovado, a execução é recusada.
- `executed` significa que o processo terminou; o resultado (`passed`/`failed`)
  vem do `exit_code` na evidência.

## Critério de aprovação humana — Decidido nesta fase

- Aprovar ou rejeitar exige o header `X-Approval-Token` igual a
  `APPROVAL_TOKEN` do `.env` (comparação em tempo constante).
- **Sem `APPROVAL_TOKEN` configurado, aprovações ficam desabilitadas** (`503`)
  e, portanto, nenhuma execução é possível. Bloqueado por padrão.
- O token deve ser conhecido apenas pela pessoa que aprova; nunca o coloque em
  prompts nem o forneça a agentes.
- `requested_by` e `decided_by` são texto livre (não há autenticação de
  usuários); ficam registrados na auditoria.

## Comandos permitidos

Todos são executados como `<python da API> -m <módulo>`, com argumentos fixos
que impedem escrita no repositório:

| Comando | Argumentos fixos | Flags permitidas | Disponível hoje |
|---|---|---|---|
| `pytest` | `-p no:cacheprovider --color=no` | `-q -v -x -rA -rf --no-header --collect-only --tb=… --maxfail=N -k <expr>`, caminhos e IDs `arquivo::teste` | Sim |
| `ruff` | `check --no-fix --no-cache --output-format=concise` | `--statistics`, caminhos | Não instalado |
| `mypy` | `--cache-dir=/dev/null --no-color-output` | `--ignore-missing-imports --strict`, caminhos | Não instalado |

Caminhos devem ser relativos, existir dentro do repositório, não usar `..` e
não ser sensíveis (`.env`, chaves etc.). Ferramentas não instaladas são
recusadas na solicitação (`400`). Consulte `GET /executions/policy`.

## Isolamento e limites — Implementado

- `asyncio.create_subprocess_exec` (nunca `shell=True`), `stdin` fechado,
  nova sessão de processo (o grupo inteiro é encerrado no timeout).
- Ambiente mínimo: nenhuma variável do processo da API é herdada; `HOME` e
  `TMPDIR` apontam para um diretório temporário descartado ao final;
  `PYTHONDONTWRITEBYTECODE=1`.
- `setrlimit`: memória (`RLIMIT_AS`), CPU, tamanho de arquivo gravado e core
  dump desativado.
- Timeout de parede, saída limitada por fluxo (excedente descartado e
  sinalizado) e no máximo `EXECUTION_MAX_CONCURRENCY` execuções simultâneas
  (`429` quando ocupado).
- Saídas passam pela mesma redação de segredos da Fase 2 antes de serem
  persistidas ou enviadas ao modelo.
- Instantâneo do repositório (tamanho e `mtime`) antes e depois: qualquer
  alteração é registrada em `repository_modified` e `repository_changes`.

**Limites conhecidos:**

- Não há container nem namespace: o código dos testes do repositório-alvo roda
  com o usuário da API e **pode acessar a rede e o sistema de arquivos**. A
  detecção de alterações informa, mas não impede, escrita no repositório.
  Isolamento por container/`unshare` fica como evolução.
- `.git`, `.venv`, `venv` e `node_modules` não entram no instantâneo.
- `pytest` roda com o interpretador da API, não com o `.venv` do repositório
  analisado.

## Evidências

Cada execução gera uma evidência `EV-xxxxxxxxxxxx` com: comando e `argv`
efetivos, `cwd`, `exit_code`, `timed_out`, duração, início/fim, `stdout` e
`stderr` (redigidos e limitados), indicadores de truncamento, bytes totais,
`output_sha256`, alterações no repositório e limites aplicados.

## Integração com o QAAnalyst

`POST /executions/analyze` recebe até 5 `evidence_ids` e retorna:

- `execution_facts`: fatos derivados **diretamente** das evidências, sem passar
  pelo modelo (comando, resultado, `exit_code`, duração);
- `analysis` e `structured_analysis` (com `evidence_references`);
- `cited_evidence_ids`, `uncited_evidence_ids`,
  `unknown_evidence_references` e `citations_complete`.

As saídas são enviadas como dados não confiáveis, com o final de `stdout`
(3.000 bytes) e de `stderr` (1.000 bytes). O objetivo enviado ao modelo traz
as linhas de citação já prontas, porque o `qwen3:4b-instruct` não citou os
identificadores quando recebeu apenas a regra.

## Critérios de conclusão

- [x] Política de allowlist de comandos implementada e testada.
- [x] Fluxo de aprovação humana funcionando ponta a ponta.
- [x] Execução bloqueada por padrão sem aprovação prévia.
- [x] Executor isolado com limites de timeout e tamanho de saída.
- [x] Persistência de auditoria e evidências em SQLite validada.
- [x] Integração das evidências de execução com o QAAnalyst.
- [x] Testes automatizados cobrindo os cenários de segurança e execução.
- [x] Execução real de pytest validada em repositório autorizado sem alterar
  arquivos.

## Validação realizada (15/12/2026)

API real na porta 8013, com banco e token temporários, contra
`/home/esquilage/qa_orchestrator`:

| Passo | Resultado |
|---|---|
| Solicitar `pytest -q tests` | `201`, `pending` |
| Executar sem aprovação | `409` |
| Aprovar sem token | `403` |
| Aprovar com token | `approved` |
| Executar | `executed`, evidência `EV-2c4f34d4b875`, `exit_code 0`, `58 passed`, 3,4 s |
| Executar de novo | `409` (aprovação de uso único) |
| Solicitar `pytest -p evil` | `403`, auditado como `command_denied` |
| Arquivos do repositório | Nenhuma alteração (comparação antes/depois) |
| SQLite | Eventos `pending`, `execution_blocked`, `approved`, `running`, `executed`, `command_denied` |
| `POST /executions/analyze` (Ollama real, ~1,5 min) | `citations_complete: true` |

Observação: na análise real, o modelo listou "número total de testes" como
informação ausente, embora o `stdout` mostrasse `58 passed`. Por isso,
`execution_facts` (determinístico) é a fonte confiável dos resultados; a
análise do modelo é complementar.

## Status

**Fase 3 concluída.**
