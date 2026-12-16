# Arquitetura

## Visão atual — Implementado

```text
Cliente HTTP -> FastAPI (app/main.py)
                  |
                  +-> /agents/qa-analyst/run ------------------+
                  |                                            |
                  +-> /repositories/inspect -> RepositoryInspector
                  |                                            |
                  +-> /repositories/analyze -> RepositoryInspector
                                                 -> lotes -> QAAnalyst
                                                 -> consolidação -> QAAnalyst
                                                               |
                                        QAAnalyst -> OllamaClient -> Ollama -> qwen3:4b-instruct

/executions/requests -> ApprovalService -> CommandExecutionPolicy (allowlist)
/executions/.../approve|reject (X-Approval-Token)
/executions/.../run -> ApprovalService -> CommandExecutor -> subprocesso limitado
                                       -> evidência EV-… -> AuditStore (SQLite)
/executions/analyze -> evidências -> QAAnalyst -> verificação de citações

/qa-runs -> QAOrchestrator (máquina de estados, QARunStore)
              inspeção -> QAAnalyst (contexto) -> VerificationPlanner -> ApprovalService
              [humano aprova] -> /qa-runs/{id}/advance -> execução -> QualityGateEvaluator
              -> análise final (QAAnalyst) -> relatório

/test-designs -> extração AST (unidades) -> lotes -> TestDesigner (JSON Schema)
              -> validação determinística -> TC-001… + lacunas -> SQLite -> export JSON/Markdown

/bug-investigations -> relato do QA (descrição, saída de teste, log)
              -> localização (traceback, caminho:linha, símbolos e rotas citados)
              -> trechos numerados + git log (somente leitura) -> BugInvestigator
              -> checagem de citações (arquivo:linha, commit) -> SQLite -> relatório

/automation-proposals -> casos escolhidos -> AutomationEngineer (1 por caso, JSON Schema)
              -> validação estática (AST) -> tests/generated/… -> diff (git apply) -> SQLite

Transversal: AuditLog (memória + log JSON + SQLite), Metrics (/metrics), Settings (.env)
```

## Camadas — Implementado

| Arquivo | Responsabilidade |
|---|---|
| `app/main.py` | API, contratos HTTP, orquestração dos lotes e `run()` com host/porta configuráveis. |
| `app/core/config.py` | Configuração por ambiente (`Settings`). |
| `app/core/ollama.py` | Comunicação com o runtime local e erros `OllamaError`. |
| `app/core/audit.py` | Auditoria em log JSON, persistida no `AuditStore` (SQLite). |
| `app/core/metrics.py` | Contadores e duração das análises. |
| `app/agents/qa_analyst.py` | Instruções e comportamento do agente. |
| `app/schemas/qa_analysis.py` | Contrato estruturado e parser das seis seções. |
| `app/repositories/inspector.py` | Allowlist, inventário, leitura controlada, redação de segredos, lotes e metadados Git. |
| `app/api/executions.py` | Endpoints da Fase 3 (solicitação, aprovação, execução, evidências, análise). |
| `app/execution/policy.py` | `CommandExecutionPolicy`: allowlist de comandos e argumentos. |
| `app/execution/approvals.py` | `ApprovalService`: ciclo de vida das aprovações e execução. |
| `app/execution/executor.py` | `CommandExecutor`: processo isolado, limites e evidências. |
| `app/execution/container.py` | Montagem dos serviços a partir da configuração. |
| `app/storage/audit_store.py` | `AuditStore` e `QARunStore`: persistência SQLite. |
| `app/execution/evidence_analysis.py` | Análise de evidências pelo modelo com checagem de citações. |
| `app/orchestration/planner.py` | `VerificationPlanner`: propostas validadas na política. |
| `app/orchestration/quality_gate.py` | `QualityGateEvaluator`: veredito determinístico. |
| `app/orchestration/orchestrator.py` | `QAOrchestrator`: máquina de estados das sessões de QA. |
| `app/api/runs.py` | Endpoints `/qa-runs`. |
| `app/test_design/units.py` | Extração de unidades testáveis do código Python (AST). |
| `app/agents/case_designer.py` | Agente Test Designer e JSON Schema da resposta. |
| `app/test_design/service.py` | Geração em lotes, validação, cobertura e lacunas. |
| `app/test_design/export.py` | Exportação Markdown. |
| `app/api/case_designs.py` | Endpoints `/test-designs`. |
| `app/agents/automation_engineer.py` | Agente Automation Engineer e regras por framework. |
| `app/automation/codegen.py` | Validação estática do código gerado, montagem do arquivo e diff. |
| `app/automation/service.py` | Geração por caso, persistência e auditoria. |
| `app/api/automation.py` | Endpoints `/automation-proposals`. |
| `app/investigation/collector.py` | Localização da falha no código, trechos numerados e histórico Git. |
| `app/agents/bug_investigator.py` | Agente Bug Investigator (relatório em seções). |
| `app/investigation/service.py` | Checagem de citações, persistência e auditoria. |
| `app/api/bug_investigations.py` | Endpoints `/bug-investigations`. |
| `tests/` | Testes automatizados (sem depender de modelo real). |
| `docs/` | Decisões, fases e critérios de validação. |

## Arquitetura futura — Planejado

Orquestrador, workflows, ferramentas, memória, persistência, revisão e
Quality Gate serão adicionados quando houver necessidade real. LangGraph só
deve entrar quando existir um fluxo multiagente com estado compartilhado.

Agentes previstos: QA Orchestrator, Test Designer, Automation Engineer,
Security Tester, Bug Investigator e QA Reviewer, encaminhando resultados a um
Quality Gate (`approved`, `rejected` ou `needs_review`, sempre com razões).

## Roteiro

| Fase | Tema | Status |
|---|---|---|
| 1 | API e QA Analyst | Concluída |
| 2 | Inspeção segura de repositórios | Concluída |
| 3 | Execução controlada de testes e coleta de evidências (aprovação humana, allowlist, SQLite) | Concluída |
| 4 | Orquestrador de fluxo de QA e Quality Gate determinístico | Concluída |
| 5 | Test Designer: casos positivos/negativos/borda a partir do código, rastreabilidade unidade→caso | Concluída |
| 6 | Automation Engineer: testes Pytest/Playwright a partir de casos escolhidos, entregues como diff | Concluída |
| 7 | Bug Investigator (concluído) e Security Tester (planejado) | Em andamento |
| 8 | QA Reviewer (o Quality Gate determinístico já existe desde a Fase 4) | Planejada |
| 9 | Orquestração multiagente com LangGraph | Planejada |
| 10 | Memória semântica (ChromaDB) e integrações (GitHub, CI/CD) | Planejada |

A execução controlada (Fase 3) e o orquestrador com Quality Gate (Fase 4)
foram antecipados; as fases seguintes foram renumeradas.

## Princípios — Confirmado

- Um único modelo compartilhado inicialmente.
- Concorrência controlada.
- Separação entre análise, evidência e recomendação.
- Leitura antes de escrita.
- Nenhuma afirmação de execução sem evidência verificável.
- Provedor de modelo substituível.
