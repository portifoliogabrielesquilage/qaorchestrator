# Fase 4 — Orquestrador de fluxo de QA e Quality Gate

## Objetivo

Encadear a inspeção segura (Fase 2), a análise do `QAAnalyst` (Fases 1 e 2) e
a execução controlada com aprovação humana (Fase 3) em uma única sessão
rastreável em SQLite, produzindo um parecer determinístico de Quality Gate
baseado em evidências verificáveis.

## Fora do escopo

Escrita no repositório, geração de patches/testes/commits, aprovação
automática, múltiplos agentes/LangGraph, isolamento por container, ChromaDB e
interface web.

## Componentes — Implementado

| Componente | Arquivo | Responsabilidade |
|---|---|---|
| `QARunStore` | `app/storage/audit_store.py` | Tabelas `qa_runs` e `qa_run_steps`; transições atômicas com registro do passo. Estende o `AuditStore` (mesmo banco). |
| `VerificationPlanner` | `app/orchestration/planner.py` | Propõe verificações a partir do inventário ou das pedidas na sessão e valida cada uma na `CommandExecutionPolicy`. |
| `QualityGateEvaluator` | `app/orchestration/quality_gate.py` | Veredito `PASS`/`FAIL`/`INCONCLUSIVE` 100% determinístico. |
| `QAOrchestrator` | `app/orchestration/orchestrator.py` | Máquina de estados; integra inspetor, `QAAnalyst`, `ApprovalService` e gate. |
| Análise de evidências | `app/execution/evidence_analysis.py` | Lógica compartilhada com `/executions/analyze`. |
| Endpoints | `app/api/runs.py` | `/qa-runs`. |

## Ciclo de vida da sessão

```text
created
  └─► inspecting                      (RepositoryInspector)
        └─► analyzing_context         (QAAnalyst opcional + VerificationPlanner + solicitações da Fase 3)
              └─► awaiting_approval   (bloqueado enquanto houver solicitação 'pending')
                    ├─► executing ──► evaluating_gate ──► completed (PASS | FAIL | INCONCLUSIVE)
                    ├─► evaluating_gate (nenhuma verificação válida no plano)
                    └─► cancelled | expired (nenhuma aprovação utilizável; gate INCONCLUSIVE)
qualquer estado não terminal ──► failed (erro interno: repositório inacessível na inspeção)
```

- Cada transição é gravada em `qa_run_steps` com timestamp, estado anterior,
  estado novo, `request_id` da requisição HTTP e detalhes, **na mesma
  transação** que muda o estado. Também gera evento de auditoria
  (`operation = qa_run`).
- `POST /qa-runs` cria a sessão e avança até precisar de ação humana.
  `POST /qa-runs/{id}/advance` avança de onde parou; pode ser chamado de novo
  com segurança (também retoma sessões interrompidas em `executing` ou
  `evaluating_gate`).
- A sessão só sai de `awaiting_approval` quando **nenhuma** solicitação está
  `pending`. Para seguir sem uma verificação, rejeite-a.
- `cancelled`: todas rejeitadas. `expired`: nenhuma aprovada e ao menos uma com
  aprovação vencida.
- Falhas e timeouts de execução não travam a sessão: viram evidência ou
  registro no passo, e a sessão segue para `evaluating_gate`.
- `failed` é um estado terminal adicional, não previsto na especificação, para
  erros internos (ex.: repositório removido entre a criação e a inspeção).

## Aprovação humana

O orquestrador **não conhece** o `APPROVAL_TOKEN`. Ele apenas cria
solicitações na Fase 3 (`requested_by = qa-orchestrator:<RUN-id>`) e executa
as que um humano aprovou em `POST /executions/requests/{id}/approve`. As
proteções da Fase 3 continuam valendo: aprovação de uso único, prazo de
validade e revalidação do comando antes de executar.

## Planejamento das verificações

- Sem `verifications` no pedido: se o inventário indicar Python com testes
  (arquivos de teste ou `pytest.ini`), propõe `pytest -q --tb=short` como
  **obrigatória**. Sem testes detectados, o plano fica vazio (gate
  `INCONCLUSIVE`).
- Com `verifications`: usa exatamente as informadas (até 10), cada uma com
  `required` (padrão `true`).
- Toda proposta é validada na `CommandExecutionPolicy`. As recusadas ficam no
  plano com `valid: false` e `policy_error`, e não geram solicitação.
- O modelo **não** propõe comandos: o `qwen3:4b-instruct` não gera comandos
  estruturados com confiabilidade. A análise de contexto é complementar e
  fica em `context_analysis`.

## Regras do Quality Gate (`rules_version: qg-1`)

Precedência: **FAIL > INCONCLUSIVE > PASS**.

> Desde a Fase 7b as regras estão em `qg-2`: a sessão pode apontar uma análise
> de segurança (`security_scan_id`). Ver [Fase 7b](./14-fase-7b.md#quality-gate-qg-2).

| Veredito | Condição |
|---|---|
| `FAIL` | Qualquer evidência da sessão com `exit_code != 0`, `timed_out` ou `repository_modified`, **inclusive de verificações opcionais**; ou violação crítica de política (execução recusada na revalidação ou com comando divergente do aprovado). |
| `INCONCLUSIVE` | Nenhuma verificação obrigatória planejada; ou alguma verificação obrigatória sem evidência aprovada (recusada pela política, rejeitada, expirada, pendente ou falha ao iniciar). |
| `PASS` | **Todas** as verificações obrigatórias (ao menos uma) têm evidência `EV-*` com `exit_code == 0`, `timed_out == false` e `repository_modified == false`. |

Interpretações tomadas sobre a especificação:

- A especificação define PASS como "ao menos uma verificação obrigatória" com
  sucesso e INCONCLUSIVE como "evidência insuficiente para os critérios
  mínimos". Adotamos o critério mais rigoroso: **todas** as obrigatórias
  precisam passar; se faltar qualquer uma, o resultado é INCONCLUSIVE.
- Uma proposta recusada pela política **antes** de virar solicitação não é
  violação crítica (nada foi executado). Se for obrigatória, resulta em
  INCONCLUSIVE.

Cada razão do veredito traz `rule`, `command`, `request_id` e `evidence_id`.
O resultado inclui `deterministic: true`, `required_total`,
`required_passed` e `evaluated_evidence_ids`.

## Relatório (`GET /qa-runs/{id}/report`)

| Chave | Conteúdo | Origem |
|---|---|---|
| `run` | Metadados, estado e opções da sessão | Sistema |
| `inventory_summary` | Linguagens, frameworks, contagens, arquivos de teste, arquivos ignorados por motivo (`skipped_breakdown` e `skipped_note`), Git | Fase 2 |
| `plan` | Propostas, validação na política e `request_id` | Planejador |
| `approvals` | Status, quem decidiu, quando, nota, prazo, evidência | Fase 3 |
| `evidences` | Fatos de execução, hash da saída, alterações, horários | Executor |
| `quality_gate` | Veredito e razões | **Determinístico** |
| `analysis` | `context_analysis` e `final_analysis` (com checagem de citações) | **Modelo de linguagem** |
| `steps` | Linha do tempo das transições | `qa_run_steps` |

A análise final recebe o veredito como fato determinístico e a instrução de
explicá-lo, não alterá-lo. Se o Ollama estiver indisponível, as análises ficam
nulas ou com `error`, e o gate é emitido normalmente.

## Critérios de conclusão

- [x] Persistência de sessões (`qa_runs`) e transições de estado em SQLite.
- [x] `VerificationPlanner` validando propostas contra a política de comandos.
- [x] `QualityGateEvaluator` determinístico implementado e testado (PASS,
  FAIL, INCONCLUSIVE).
- [x] `QAOrchestrator` integrando inspeção, análise, aprovação e execução.
- [x] Endpoints `/qa-runs` funcionando e auditados.
- [x] Testes automatizados cobrindo o fluxo completo e os cenários de bloqueio.
- [x] Sessão real validada ponta a ponta em repositório autorizado sem alterar
  arquivos.

## Validação realizada (15/12/2026)

API real (porta 8013, banco e token temporários), Ollama com
`qwen3:4b-instruct`, repositório `/home/esquilage/qa_orchestrator`:

| Passo | Resultado |
|---|---|
| `POST /qa-runs` | `RUN-f803a2619470` em `awaiting_approval`; plano `pytest -q --tb=short` (obrigatória, válida); solicitação `EXR-91be9c62ad06`; análise de contexto gerada (~2 min 54 s) |
| `advance` sem aprovação | Permaneceu em `awaiting_approval` |
| Aprovação humana com token | `approved` |
| `advance` | `completed` em ~49 s: evidência `EV-68997189acef`, `exit_code 0`, 4,1 s, sem alteração |
| Quality Gate | **PASS** (1/1 obrigatória) |
| Análise final | `citations_complete: true` |
| Passos | `created → inspecting → analyzing_context → awaiting_approval → executing → evaluating_gate → completed` |
| Arquivos do repositório | Nenhuma alteração (comparação antes/depois) |

Observações da análise de contexto real: em três sessões seguidas, o modelo
apontou os "3307 arquivos ignorados" como risco a investigar. Eram 3260 do
`.venv`, 41 de `__pycache__`, 5 de `.pytest_cache` e 1 arquivo sensível. O
inventário passou a incluir `skipped_breakdown` e `skipped_note` para explicar
isso ao modelo.
Os arquivos de teste contados incluem `tests/__init__.py` e
`tests/conftest.py`.

A análise de contexto usa até 1.200 tokens. Com 600, a validação real
(`RUN-6a14ef01d095`) teve a resposta cortada no meio da seção de
recomendações.

## Testes manuais do usuário (15/12/2026)

Sessões criadas pelo usuário via `curl` na API local (porta 8002):

| Sessão | Observação |
|---|---|
| `RUN-6a14ef01d095` | Análise de contexto cortada com limite de 600 tokens → limite elevado para 1.200 |
| `RUN-58001b48b636` | Análise completa; aprovação exigiu configurar `APPROVAL_TOKEN`; fluxo concluído |
| `RUN-42a948fcf11e` | `skipped_breakdown` presente; análise de contexto falhou por `ReadTimeout` (240 s padrão, máquina com swap em uso); sessão seguiu normalmente |
| `RUN-73ebe09f45dc` | Com `OLLAMA_TIMEOUT_SECONDS=600`: análise completa em ~2 min 20 s; arquivos ignorados deixaram de aparecer como risco |

Recomendação: `OLLAMA_TIMEOUT_SECONDS=600` em máquinas só com CPU (incluído
no `.env.example`).

## Limites conhecidos

- Execuções continuam sem container/namespace (ver Fase 3).
- `POST /qa-runs` e `advance` são síncronos: com análises habilitadas, a
  resposta pode levar alguns minutos em CPU. Use
  `include_context_analysis: false` / `include_final_analysis: false` para
  respostas rápidas.
- O bloqueio por sessão (`asyncio.Lock`) vale para um processo; entre
  processos, a proteção é a transição atômica no SQLite (`409` em conflito).
- Solicitações `pending` não expiram; uma sessão pode ficar indefinidamente em
  `awaiting_approval` até que um humano decida.

## Status

**Fase 4 concluída.**
