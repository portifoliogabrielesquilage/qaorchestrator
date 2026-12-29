# QA Agent Ecosystem — Documentação Completa Consolidada

**Versão do aplicativo:** `0.1.0`  
**Última atualização:** 29/12/2026  
**Commit de referência:** `8c1bcac` + alterações locais da CLI/TUI
**Status geral:** Fases 1 a 9 concluídas + jobs assíncronos e CLI/TUI (`Textual`) da Fase 10 (interface web fluida, Fase 11 e provedores remotos pendentes) · **309 testes coletados** (`pytest --collect-only -q`)

> **Sobre este documento**  
> Este arquivo compila e reconcilia todos os 16 documentos Markdown de `docs/` (`README.md` e `01` a `15`) com o histórico completo de commits do repositório Git (`0de90e4` → `2c36173`) e com o estado verificável do código (`app/core/config.py`, `app/storage/audit_store.py`, rotas FastAPI e suíte de testes).  
> Planos técnicos ainda não implementados ficam em arquivos próprios nesta pasta (ex.: [`PLANO-MULTI-PROVIDER-LLM.md`](PLANO-MULTI-PROVIDER-LLM.md)); este documento registra apenas o resumo e as decisões.  
> O arquivo `../qa-agent-ecosystem-context.md` permanece como registro histórico do planejamento inicial e é **superado** por esta documentação.  
> Onde os documentos originais divergiam entre si (por exemplo, `01-estado-atual.md` parado na Fase 6), a versão consolidada abaixo adota o estado mais recente comprovado pelo Git e pelo código, preservando o registro histórico das divergências na [Seção 13.3](#133-reconciliação-e-divergências-encontradas-registro-da-compilação-de-19122026).

> **Para retomar o trabalho, comece pela [Seção 1.5](#15-estado-atual-e-próximos-passos-passagem-de-trabalho-19122026)** (estado atual, próximos passos e como o usuário trabalha).

**Convenção de status adotada nos documentos:** **Confirmado** · **Implementado** · **Validado** · **Planejado** · **Pendente**.

---

## Sumário

1. [Visão Geral, Ambiente e Estado Atual](#1-visão-geral-ambiente-e-estado-atual)
2. [Arquitetura e Camadas do Sistema](#2-arquitetura-e-camadas-do-sistema)
3. [Governança, Segurança e Proteção de Segredos](#3-governança-segurança-e-proteção-de-segredos)
4. [Decisões Técnicas e Roteiro](#4-decisões-técnicas-e-roteiro)
5. [Fases 1 e 2 — API, QA Analyst e Inspeção Segura](#5-fases-1-e-2--api-qa-analyst-e-inspeção-segura)
6. [Fases 3 e 4 — Execução Controlada, Orquestrador e Quality Gate](#6-fases-3-e-4--execução-controlada-orquestrador-e-quality-gate)
7. [Fase 5 — Test Designer](#7-fase-5--test-designer)
8. [Fase 6 — Automation Engineer](#8-fase-6--automation-engineer)
9. [Fase 7 — Bug Investigator e Security Tester (7b)](#9-fase-7--bug-investigator-e-security-tester-7b)
10. [Fase 8 — QA Reviewer](#10-fase-8--qa-reviewer)
11. [Agente de Análise do Projeto — Project Analyst](#11-agente-de-análise-do-projeto--project-analyst-concluído)
12. [Referência de API, Configuração e Operação Local](#12-referência-de-api-configuração-e-operação-local)
13. [Histórico de Commits, Evolução e Reconciliação](#13-histórico-de-commits-evolução-e-reconciliação)

---

## 1. Visão Geral, Ambiente e Estado Atual

### 1.1 Objetivo

Construir um ecossistema local de agentes especializados em **Quality Assurance (QA)** com **autonomia controlada** e **aprovação humana** para ações de impacto. Toda conclusão precisa ser sustentada por evidência rastreável, separando fatos observados, hipóteses, informações ausentes e recomendações.

### 1.2 Ambiente confirmado

- **Sistema operacional:** Fedora 44.
- **Hardware:** Acer Aspire 5, Intel Core i5-12450H, ~16 GiB RAM, GPU Intel UHD integrada (inferência em CPU).
- **Runtime local de IA:** Ollama acessível em `127.0.0.1:11434`.
- **Modelo inicialmente instalado:** `qwen3:4b`.
- **Modelo recomendado e padrão:** `qwen3:8b` (`OLLAMA_TEMPERATURE=0.1`, `OLLAMA_THINK=false`, perfil `medio`); `qwen3:4b-instruct` segue suportado como alternativa leve em CPU (`pequeno`).
- **Python / dependências** (`requirements.txt`): `fastapi`, `uvicorn[standard]`, `httpx`, `pydantic`, `pydantic-settings`, `langgraph`, `textual`, `pytest` e `pytest-asyncio`. Versões fixadas e dependências transitivas registradas em `requirements.lock`.

### 1.3 Resumo do que está implementado (Fases 1 a 9)

| Área | Identificadores | Status |
|---|---|---|
| API FastAPI, métricas, auditoria e cliente Ollama | `request_id` / `X-Request-ID` | Implementado e validado |
| `QAAnalyst` (texto livre e análise de repositório em lotes) | `QAAnalysisStructured` | Implementado e validado |
| `RepositoryInspector` (somente leitura, allowlist, redação, Git) | `skipped_breakdown` | Implementado e validado |
| Execução controlada de `pytest` (e `ruff`/`mypy` se instalados) | `EXR-…`, `EV-…` | Implementado e validado |
| `QAOrchestrator` e `QualityGateEvaluator` (`qg-1` → `qg-2`, grafo **LangGraph**) | `RUN-…` | Implementado e validado |
| `TestDesigner` (extração por linguagem, `batch`/`per_type`, export JSON/MD) | `TD-…`, `TC-…`, `U-…` | Implementado e validado para Python, Java, C#, JavaScript/TypeScript, Go, Elixir e Ruby |
| `AutomationEngineer` (Pytest e Playwright de endpoints, diff) | `AP-…` | Implementado e validado |
| `BugInvestigator` (localização, trechos, `git log`, citações) | `BI-…` | Implementado e validado |
| `SecurityTester` (regras AST, triagem, casos fixos, `qg-2`) | `SS-…`, `SF-…` | Implementado e validado |
| `QAReviewer` (revisão de `AP-`, `TD-`, `BI-`, `SS-`, provas) | `RV-…` | Implementado e validado |
| `ProjectAnalyst` (análise do projeto ou de um escopo, com prova conferida e síntese final) | `PA-…`, `F-…` | Incrementos 1, 2 e 3 implementados e validados (23/12/2026) |
| Persistência SQLite (`data/qa_orchestrator.db`) | 11 tabelas | Implementado |
| Jobs assíncronos (`app/core/jobs.py`) | `JOB-…` + SSE | Implementado: fila, progresso, polling, cancelamento e recuperação de órfãos |
| CLI/TUI (`app/cli/`) | `python -m app.cli` | Implementado com painel, sessões, aprovações, jobs/SSE e relatórios |
| Suíte automatizada (independente do Ollama) | **309 testes** (`testpaths = tests`) | Coletada e validada nas fases |

### 1.4 Pendências e limitações conhecidas

- **Suporte a múltiplos provedores de modelo** (Anthropic, OpenAI, Gemini além do Ollama) — requisito confirmado em 15/12/2026, ainda não implementado; adiado até a conclusão do escopo com modelo local (decisão de 19/12/2026, ver Seção 4.3).
- **Auditoria da suíte de testes existente:** implementada em 23/12/2026 no Project Analyst (Seção 11.4): cobre Python (AST + cruzamento com rotas), Java, C#, JavaScript/TypeScript, Elixir e Ruby, por regras determinísticas; nenhum teste é executado.
- **Autenticação de usuários:** `requested_by` e `decided_by` são texto livre; ações sensíveis (aprovação de execução e descarte de achado de segurança) são protegidas apenas por `APPROVAL_TOKEN`.
- **Isolamento por container ou namespace:** execuções da Fase 3 rodam sem container/namespace; testes podem acessar rede e sistema de arquivos (alterações no repositório são detectadas, não impedidas).
- **Ferramentas opcionais:** `ruff` e `mypy` constam na política da Fase 3, mas não estavam instalados no ambiente validado.
- **Inspeção e Git:** detecção de frameworks baseada apenas em nomes de arquivos (ex.: FastAPI não é detectado no `collector-core-primary`, só Pytest); leitor de metadados Git da Fase 2 não lê `packed-refs`. Desde 19/12/2026 a lista de arquivos vem do próprio Git quando o projeto é um repositório (ver Seção 5.2).
- **Redação de segredos:** baseada em padrões; formatos não previstos podem passar (mitigado por correções contínuas, ver Seção 3.2).
- **Linguagens suportadas:** o Test Designer extrai unidades de Python, Java, C#, JavaScript/TypeScript, Go, Elixir e Ruby. Python usa AST; as demais linguagens usam padrões determinísticos de declarações e blocos, ainda com resolução semântica/rotas menos profunda. As regras de segurança continuam mais abrangentes em Python.
- **Playwright:** cobre apenas endpoints (API de requisições síncrona), não interface com navegador.
- **Desempenho em CPU:** com `qwen3:4b-instruct`, chamadas levam de ~10 s a vários minutos; revisão humana permanece obrigatória devido a alucinações/falsos alarmes ocasionais do modelo de 4B.
- **Perfis por modelo calibrados só no 4B:** desde 23/12/2026 os limites escalam por perfil (`LLM_PROFILE`, Seção 12.5). Os fatores dos perfis `medio` e `grande` são estimativas proporcionais ao contexto, ainda não calibradas com um modelo maior (etapa 4). Essa calibração foi adiada e não bloqueia o uso do 8B.


### 1.5 Estado atual e próximos passos (passagem de trabalho, 29/12/2026)

**Onde está o código:** a base está na `main` até o commit `8c1bcac`; a CLI/TUI e os testes correspondentes estão no working tree desta entrega. Suíte: `pytest --collect-only -q` (306 testes, sem Ollama).

**Concluído até aqui (Fases 1 a 9):** API FastAPI, `QAAnalyst`, `RepositoryInspector` (sem limite fixo de 200 arquivos, detecção de Python/Java/C#/JS/TS/Elixir/Ruby), execução controlada com `.venv` do projeto alvo, `QAOrchestrator` em grafo **LangGraph** (`app/orchestration/graph.py`) com `QualityGateEvaluator` (`qg-2`) e acionamento automático do `BugInvestigator` em `FAIL`, `TestDesigner`, `AutomationEngineer`, `SecurityTester`, `QAReviewer`, `ProjectAnalyst` (incrementos 1, 2 e 3 + auditoria multi-linguagem) e perfis por modelo (`LLM_PROFILE`).

**Próximo, em ordem (decidido pelo usuário):**
1. ~~Project Analyst — incremento 2: síntese final~~ — **concluído em 23/12/2026** (Seção 11.3).
2. ~~Project Analyst — incremento 3: auditoria da suíte de testes existente~~ — **concluído em 23/12/2026** (Seção 11.4). 
3. ~~Adaptação a modelos locais — etapa 3: perfis por modelo~~ — **concluída em 23/12/2026** (Seção 12.5).
4. Etapa 4: calibração com 2 ou 3 modelos locais, incluindo o Project Analyst no benchmark (a proporção de constatações verificadas é a medida) — **adiada**.
5. ~~Fase 9: orquestração multiagente com LangGraph~~ — **concluída em 23/12/2026** (`app/orchestration/graph.py` e integração automática do `BugInvestigator` no `QualityGateEvaluator`).
6. **Estado atual:** jobs assíncronos, SSE, CLI/TUI e evolução do sandbox para **Podman por stack + aplicação controlada de diffs** estão implementados. Permanecem a interface web amigável, a Fase 11 (memória semântica e integrações), políticas de retry/observabilidade dos jobs e os provedores remotos de modelo (Gemini primeiro, Seção 4.3).

**Como o usuário trabalha (respeitar):**
- Responder em português brasileiro. Avançar aos poucos: cada etapa é testada pelo usuário com o modelo real antes do commit; não empurrar a próxima etapa enquanto a atual está em teste.
- Commit só quando o usuário pedir; mensagem em português terminando com a linha de coautoria. Atualizar este documento no mesmo commit que muda comportamento (Seção 13.4) e a contagem de testes no `README.md`.
- Os agentes **não executam** os testes do projeto analisado (só analisam, desenham e codam casos). Modelo local primeiro; nada sai da máquina.
- Princípio do projeto: regras determinísticas decidem ou conferem; o modelo detecta e explica. Toda afirmação do modelo precisa de prova conferível.

**Ambiente de teste:** Ollama local com `qwen3:4b-instruct` em CPU (~16 GiB RAM, sem GPU; respostas lentas). Se a porta 8000 estiver ocupada, subir a API com `uvicorn app.main:app --host 127.0.0.1 --port 8002` e apontar o CLI para essa URL. `REPOSITORY_ALLOWED_ROOTS` no `.env` autoriza os repositórios de trabalho (projetos de terceiros: só leitura, local). Validações reais deixam eventos de teste no `data/qa_orchestrator.db` (inofensivos).

---

## 2. Arquitetura e Camadas do Sistema

### 2.1 Fluxo geral — Implementado

Rotas marcadas com `[fora do fluxo principal]` continuam implementadas e testadas, mas não fazem parte do fluxo principal desde a decisão de 15/12/2026 (ver Seção 4.1).

```text
Cliente HTTP -> FastAPI (app/main.py + app/api/*)
  |
  +-> /agents/qa-analyst/run ----------------------------------+
  +-> /repositories/inspect  -> RepositoryInspector            |
  +-> /repositories/analyze  -> RepositoryInspector -> lotes ->+-> QAAnalyst -> OllamaClient -> Ollama (qwen3:4b-instruct)
  |
  +-> /executions/requests   -> ApprovalService -> CommandExecutionPolicy (allowlist)   [fora do fluxo principal]
  |   /.../approve|reject    -> X-Approval-Token
  |   /.../run               -> ApprovalService -> CommandExecutor (subprocesso limitado) -> EV-… (SQLite)
  |   /executions/analyze    -> evidências -> QAAnalyst -> verificação de citações
  |
  +-> /qa-runs               -> QAOrchestrator (máquina de estados, QARunStore)         [fora do fluxo principal]
  |                             inspeção -> QAAnalyst -> VerificationPlanner -> ApprovalService
  |                             [aprovação humana] -> /advance -> execução -> QualityGateEvaluator (qg-2)
  |                             (opcionalmente integra security_scan_id) -> análise final -> relatório
  |
  +-> /test-designs          -> extração por linguagem (unidades) -> lotes/per_type -> TestDesigner (JSON Schema)
  |                             -> validação determinística -> TC-… + lacunas -> SQLite -> export JSON/MD
  |
  +-> /automation-proposals  -> casos escolhidos -> TestGenerator / AutomationEngineer (1 por caso)
  |                             -> validação estática (AST) -> tests/generated/test_ap_*.py -> diff (git apply)
  |
  +-> /bug-investigations    -> relato (descrição/saída/log) -> localização + trechos + git log (RO)
  |                             -> BugInvestigator (7 seções) -> checagem de citações -> SQLite
  |
  +-> /security-scans        -> regras AST + rotas/auth + CORS + upload + dependências -> SF-…
  |                             -> triagem (modelo) + casos fixos em TD-… -> SQLite -> descarte (token)
  |
  +-> /reviews               -> alvo AP- / TD- / BI- / SS- -> regras determinísticas + opinião do modelo
                                -> prova obrigatória -> correção sugerida (novo diff / TD- / BI- / SS-)

Transversal: AuditLog (memória + log JSON + SQLite), Metrics (/metrics), Settings (.env)
```

### 2.2 Camadas e módulos — Implementado

| Caminho | Responsabilidade | Introduzido/alterado em |
|---|---|---|
| `app/main.py` | API principal, rotas base/repositório, orquestração dos lotes e `run()` com host/porta configuráveis. | `0de90e4`, `1965081`, `6c4f2a0`, `d90223f`, `7657e20` |
| `app/core/config.py` | Configuração por ambiente (`Settings` via `pydantic-settings`). | `0de90e4` |
| `app/core/llm/` | Contrato comum dos provedores de modelo (`LLMProvider`, `LLMError`, `LLMUnavailableError`, limite de chamadas simultâneas), escolha do provedor (`factory.py`) e integração com o Ollama (`ollama.py`: `chat`, `health_check`, `response_schema`, `/no_think` só para a família Qwen3). Substituiu `app/core/ollama.py`. | `0de90e4` → etapa 1 da adaptação |
| `app/core/audit.py` | Auditoria em log JSON persistida no `AuditStore`. | `0de90e4` |
| `app/core/metrics.py` | Contadores e duração média das análises. | `0de90e4` |
| `app/agents/qa_analyst.py` | Instruções e comportamento do `QAAnalyst`. | `0de90e4` |
| `app/agents/case_designer.py` | Agente `TestDesigner` e JSON Schema da resposta. | `0de90e4` |
| `app/agents/automation_engineer.py` | Agente `AutomationEngineer` / `TestGenerator` e regras por framework. | `0de90e4`, `1965081`, `7657e20` |
| `app/agents/bug_investigator.py` | Agente `BugInvestigator` (relatório em 7 seções). | `6c4f2a0` |
| `app/agents/security_tester.py` | Agente `SecurityTester` (triagem dos achados). | `d90223f` |
| `app/agents/qa_reviewer.py` | Agente `QAReviewer` (testes, casos, investigações e segurança). | `7657e20`, `ca4bd51`, `372a2cc`, `2c36173` |
| `app/schemas/qa_analysis.py` | Contrato estruturado Pydantic e parser das seis seções. | `0de90e4` |
| `app/repositories/inspector.py` | Allowlist, inventário, leitura controlada, redação de segredos, lotes e metadados Git. | `0de90e4`, `d90223f` |
| `app/execution/policy.py` | `CommandExecutionPolicy`: allowlist de comandos, flags, valores e caminhos. | `0de90e4` |
| `app/execution/approvals.py` | `ApprovalService`: ciclo de vida das aprovações e execução única. | `0de90e4` |
| `app/execution/executor.py` | `CommandExecutor`: processo isolado, `setrlimit`, timeout, redação e instantâneo. | `0de90e4` |
| `app/execution/container.py` | Injeção/montagem dos serviços e stores a partir de `Settings`. | `0de90e4` → `372a2cc` |
| `app/execution/evidence_analysis.py` | Análise de evidências pelo modelo com `execution_facts` e checagem de citações. | `0de90e4` |
| `app/orchestration/planner.py` | `VerificationPlanner`: propostas validadas na política. | `0de90e4` |
| `app/orchestration/quality_gate.py` | `QualityGateEvaluator`: veredito determinístico (`qg-1` → `qg-2`). | `0de90e4`, `d90223f` |
| `app/orchestration/orchestrator.py` | `QAOrchestrator`: máquina de estados das sessões de QA. | `0de90e4`, `d90223f` |
| `app/test_design/units.py` | Extração AST de unidades Python e resolução de prefixos FastAPI. | `0de90e4`, `1965081` |
| `app/test_design/service.py` | Geração em lotes/`per_type`, validação, cobertura e lacunas. | `0de90e4` |
| `app/test_design/export.py` | Exportação Markdown/JSON de desenhos de teste. | `0de90e4`, `d90223f`, `cbbe493` |
| `app/automation/codegen.py` | Validação estática AST, montagem do arquivo, checagem de imports/nomes e diff. | `0de90e4`, `1965081` |
| `app/automation/service.py` | Geração por caso (`TestGenerator`), avisos de revisão, persistência e auditoria. | `0de90e4`, `1965081`, `7657e20`, `ca4bd51` |
| `app/investigation/collector.py` | Localização de falhas, trechos numerados e `git log` seguro. | `6c4f2a0` |
| `app/investigation/service.py` | Checagem de citações, persistência e auditoria. | `6c4f2a0` |
| `app/security/rules.py` | Regras estáticas AST (código, rotas/auth FastAPI, CORS, upload, dependências). | `d90223f` |
| `app/security/service.py` | Execução da varredura, triagem, casos fixos, descarte humano e relatório. | `d90223f`, `cbbe493` |
| `app/review/generated_tests.py` | Regras determinísticas de revisão de testes gerados (`AP-`). | `7657e20`, `ca4bd51` |
| `app/review/cases.py` | Regras determinísticas de revisão de casos (`TD-`). | `ca4bd51` |
| `app/review/reports.py` | Regras de revisão de relatórios (`BI-`, `SS-`), `invented-fix`, SQL e redação. | `372a2cc`, `2c36173` |
| `app/review/service.py` | Orquestração da revisão, prova obrigatória, reescritas e novas versões. | `7657e20`, `ca4bd51`, `372a2cc`, `2c36173` |
| `app/storage/audit_store.py` | Persistência SQLite (7 classes *Store*, 10 tabelas). | `0de90e4` → `372a2cc` |
| `app/api/*.py` | Rotas FastAPI: `executions`, `runs`, `case_designs`, `automation`, `bug_investigations`, `security_scans`, `reviews`. | `0de90e4` → `7657e20` |
| `tests/` | Suíte automatizada (12 arquivos de teste, incluindo `tests/generated/test_ap_b7032ef059c7.py`). | `0de90e4` → `2c36173` |

### 2.3 Persistência SQLite (`app/storage/audit_store.py`)

- **Classes:** `AuditStore`, `QARunStore(AuditStore)`, `TestDesignStore(AuditStore)`, `AutomationProposalStore(TestDesignStore)`, `BugInvestigationStore(AuditStore)`, `SecurityScanStore(TestDesignStore)`, `ReviewStore(AuditStore)`.
- **Tabelas:** `audit_events`, `execution_requests`, `evidences`, `qa_runs`, `qa_run_steps`, `test_designs`, `automation_proposals`, `bug_investigations`, `security_scans`, `reviews`.

### 2.4 Orquestração e arquitetura futura

O fluxo principal do `QAOrchestrator` já roda sobre **LangGraph** (`app/orchestration/graph.py`, `StateGraph(QAOrchestrationState)`) mantendo checkpoints atômicos em SQLite e integrando o `BugInvestigator` quando o Quality Gate retorna `FAIL`. A Fase 10 já inclui jobs assíncronos, SSE e CLI/TUI; permanece a interface web amigável. A Fase 11 prevê memória semântica (ChromaDB) e integrações externas (GitHub, CI/CD).

---

## 3. Governança, Segurança e Proteção de Segredos

### 3.1 Princípio de autonomia controlada e 10 regras obrigatórias

O sistema pode analisar contexto, planejar tarefas e produzir recomendações. Ações com impacto exigem aprovação humana explícita.

| # | Regra | Status consolidado (após Fases 1–8) |
|---|---|---|
| 1 | Privilégio mínimo por agente | **Parcial** — agentes analíticos não têm ferramentas de escrita; execuções passam pelo `CommandExecutor` apenas com aprovação e allowlist. Sem permissões granulares por agente. |
| 2 | Allowlist para acesso a repositórios | **Implementado** — `REPOSITORY_ALLOWED_ROOTS`; acesso negado por padrão. |
| 3 | Separação entre leitura e escrita | **Implementado** — agentes não escrevem no repositório analisado; propostas saem como diff para `git apply`. |
| 4 | Aprovação para comandos, alterações, commits, pushes, PRs e deploys | **Implementado para comandos e descarte de segurança** — `X-Approval-Token` (comparação em tempo constante, uso único e TTL nas execuções; bloqueado sem token). Operações Git de escrita não existem. |
| 5 | Execução isolada para ferramentas externas | **Parcial** — sem shell, ambiente mínimo, `HOME`/`TMPDIR` temporários, `setrlimit`, timeout e encerramento de grupo de processos; **sem** container/namespace (rede e filesystem acessíveis). |
| 6 | Exclusão de segredos antes de enviar conteúdo ao modelo | **Implementado (por padrões)** — ver Seção 3.2; reforçado nas Fases 7b e 8 e, na etapa 2 da adaptação, com redação no próprio envio (todo prompt) e no texto livre do QA Analyst. |
| 7 | Proteção contra prompt injection em conteúdo externo | **Parcial** — código, logs, commits e documentação marcados como dado não confiável no prompt; sem detecção ativa. |
| 8 | Registro de solicitante, agente, ferramenta, argumentos, aprovação, resultado e timestamp | **Implementado** — persistido em SQLite (`audit_events`, `execution_requests`, `evidences` e tabelas de domínio). Cada chamada ao modelo gera um evento `llm_call` (provedor, modelo, se é remoto, tamanhos, duração, segredos redigidos; sem o conteúdo). Toda requisição HTTP recebe um `request_id` (middleware, cabeçalho `X-Request-ID`) herdado por todos os eventos gravados durante ela, inclusive cada `llm_call`. Solicitante/aprovador são texto livre (sem autenticação). |
| 9 | Limites de CPU, memória, tempo, saída e concorrência | **Implementado para execuções** — timeout, `RLIMIT_AS`, `RLIMIT_CPU`, `RLIMIT_FSIZE`, saída limitada e `EXECUTION_MAX_CONCURRENCY`. Chamadas ao modelo têm timeout, limite de tokens e limite de chamadas simultâneas (`LLM_MAX_CONCURRENCY`, padrão 1; as excedentes esperam na fila). |
| 10 | Evidências vinculadas a toda conclusão sobre execução/análise | **Implementado** — evidências `EV-…` com `execution_facts` determinísticos; checagem de citações em análises de execução, Bug Investigator (`BI-…`) e QA Reviewer (`RV-…`). |

### 3.2 Proteção e redação de segredos — Implementado

**Arquivos nunca lidos nem listados:**
- `.env` e qualquer `.env.*` (exceto `.env.example`, `.env.sample`, `.env.template`, `.env.dist`), `.envrc`;
- `.netrc`, `.pgpass`, `.npmrc`, `.pypirc`, `.htpasswd`;
- chaves SSH (`id_rsa`, `id_dsa`, `id_ecdsa`, `id_ed25519`);
- `credentials.json`, `secrets.json` e nomes contendo `secret`, `credential` ou `private_key`;
- extensões `.pem`, `.key`, `.p12`, `.pfx`, `.crt`, `.jks`, `.keystore`, `.kdbx`.

**Redação aplicada ao conteúdo lido (`RepositoryInspector.redact_secrets`):**
- atribuições cujo nome contém `password`, `passwd`, `pwd`, `secret`, `token`, `api_key`/`apikey`, `private_key`, `access_key` ou `credential`, em qualquer posição da linha, com ou sem aspas (`.env`, JSON, YAML, código);
- **correção da Fase 7b (`d90223f`):** passou a cobrir **atribuições anotadas** (`chave: str = "valor"`), que antes trocavam apenas o tipo e mantinham o valor;
- credenciais em URLs (`scheme://usuario:senha@host`);
- formatos conhecidos: blocos PEM, `sk-…`, tokens GitHub (`ghp_`, `github_pat_` etc.), AWS `AKIA…`, Slack `xox…`, JWT e `Bearer …`;
- valores numéricos, booleanos e vazios não são redigidos (preserva `OLLAMA_MAX_OUTPUT_TOKENS=1200`, etc.).

**Redação no envio ao modelo (etapa 2 da adaptação, `app/core/redaction.py` e `app/core/llm/guard.py`):**
- todo prompt enviado ao modelo passa por `redact_unambiguous_secrets`: chave PEM, `sk-…`, tokens GitHub, AWS `AKIA…` e Slack, formatos que ninguém inventa como dado de exemplo;
- **não** redige no envio atribuições (`password=…`), credencial em URL (`socks5://user:pass@host`, `postgresql://user:pass@localhost/test`), JWT nem `Bearer …`, porque aparecem como dados de teste legítimos (ex.: casos de `parse_telethon_proxy` no `eclipsee_backend`) e virariam o marcador, estragando os testes gerados. A redação completa continua onde o conteúdo vem do repositório, de logs e relatos;
- o texto livre de `POST /agents/qa-analyst/run` (`project_context` e `objective`) passa pela redação completa antes do modelo (`input_redacted` na auditoria).

**Evoluções de segurança em fases posteriores:**
- **Fase 5 (`TestDesigner`):** primeira fase a enviar código de implementação (redigido, ≤ 1.500 bytes por unidade) ao modelo local; links simbólicos e arquivos > 200 KB são pulados.
- **Fase 7 (`BugInvestigator`):** `git log` executado sem shell, com timeout, sem config global/sistema e com `log.showSignature`, pager e `core.fsmonitor` desligados; autor dos commits não é coletado.
- **Fase 7b (`SecurityTester`):** evidência de `hardcoded-secret` mostra apenas `nome = <REDACTED_SECRET>`; evidência de URL com credencial mostra `URL com credencial embutida: <REDACTED_SECRET>`; prompt explica o significado do marcador.
- **Fase 8 (`QAReviewer`):** após vazamento detectado na 1ª rodada da etapa 3, o código e os achados enviados ao modelo são sempre redigidos, as respostas passam por segunda limpeza com os literais conhecidos e o marcador usado no prompt passou a ser descritivo (`<SEGREDO_REAL_OCULTO: senha em URL>`).

### 3.3 Classificação de afirmações

- **Fato:** diretamente observado em uma fonte verificável.
- **Hipótese:** interpretação que precisa de investigação.
- **Recomendação:** ação sugerida, não executada.
- **Evidência:** log, arquivo, resultado ou artefato verificável (`EV-…`, `arquivo:linha`, `commit`).

---

## 4. Decisões Técnicas e Roteiro

### 4.1 Decisões confirmadas

| Tema | Decisão |
|---|---|
| Escopo | QA completo |
| Autonomia | Controlada |
| Interface inicial | API REST local |
| Runtime | Ollama |
| Modelo de trabalho | `qwen3:4b-instruct` (substituiu `qwen3:4b`, que expunha raciocínio em inglês e tinha baixa aderência ao formato) |
| Framework HTTP / linguagem | FastAPI / Python |
| Persistência inicial | SQLite (`sqlite3` da biblioteca padrão), desde a Fase 3 |
| Aprovação humana | `APPROVAL_TOKEN` via `X-Approval-Token`; desabilitada sem token |
| Execução de comandos | Allowlist `python -m <ferramenta>`, sem shell, ambiente mínimo e `setrlimit` |
| Quality Gate | Determinístico (`qg-1` → `qg-2` com segurança desde a Fase 7b); o modelo apenas explica o veredito |
| Orquestração atual | Grafo **LangGraph** (`app/orchestration/graph.py`, `StateGraph(QAOrchestrationState)`) com checkpoints em SQLite; aciona `BugInvestigator` automaticamente quando `quality_gate.verdict == "FAIL"` (`include_bug_investigation`) |
| Planejamento de verificações | Determinístico a partir do inventário; o modelo não propõe comandos |
| Test Designer | Unidades por AST (Python) ou padrões determinísticos (outras stacks); JSON Schema (`format` do Ollama); IDs, validação e lacunas determinísticos |
| Automation Engineer | Apenas propõe diff; validação estática por AST; modelos de código prontos no prompt |
| Security Tester | Regras determinísticas encontram, IA apenas faz triagem; casos gerados por modelos fixos |
| QA Reviewer | Regras determinísticas decidem; modelo apenas eleva `aprovado → ajustar` ou aponta contradição com prova obrigatória; originais intactos |
| Fluxo principal (15/12/2026) | **Agentes não executam os testes do projeto analisado:** o fluxo principal é análise → Test Designer → Automation Engineer (execução das Fases 3 e 4 usa o Python do orquestrador e falha em projetos com dependências próprias; código permanece fora do fluxo principal) |
| Integração entre agentes (atualizado na Fase 9) | Cada agente tem endpoint, saída estruturada e IDs próprios (`RUN-`, `EXR-`, `EV-`, `TD-`, `TC-`, `AP-`, `BI-`, `SS-`, `SF-`, `RV-`, `PA-`). Na orquestração LangGraph, o `QAOrchestrator` já encadeia `QAAnalyst`, `CommandExecutor`, `QualityGateEvaluator` e aciona o `BugInvestigator` automaticamente em caso de `FAIL` |
| Memória semântica | Posterior (Fase 11), se houver caso de uso |
| Público e forma de uso (atualizado em 29/12/2026) | QA com noção de terminal; ferramenta **individual e local** primeiro. Decisão confirmada: **CLI com TUI (`Textual`)** e **interface web fluida** (stack web ainda em definição) consumindo jobs assíncronos + SSE |
| Ordem modelo local × provedores remotos (16/12 e 19/12/2026) | Concluir primeiro todo o escopo (incluindo a orquestração) com modelo local via Ollama; provedores remotos só depois (Seção 4.3). **Antes da Fase 9**, tornar o lado local adaptável a modelos mais fortes e mais fracos (perfis por modelo) |

### 4.2 Decisões adiadas

- **PostgreSQL:** se houver necessidade de concorrência ou centralização.
- **ChromaDB:** quando houver dados e casos reais de busca semântica.
- **Interface web:** fora do escopo inicial (CLI vem antes).
- **Versão compartilhada (servidor de equipe):** ideia futura, sem arquitetura definida e fora dos planos atuais.
- **Isolamento por container/namespace:** evolução pendente para execuções.
- **Autenticação de usuários:** obrigatória antes de expor a API fora de `127.0.0.1` ou ter múltiplos aprovadores.

### 4.3 Requisito confirmado: múltiplos provedores de modelo (15/12/2026) — Pendente

O sistema deverá funcionar com **Ollama (local), Gemini, Anthropic e OpenAI**, escolhidos pelo QA por configuração e chave própria.

**Ordem decidida (16/12, reafirmada em 19/12/2026):** concluir primeiro todo o escopo com modelo local; provedores remotos vêm depois, começando pelo **Gemini**. Ao mexer nos agentes até lá, não aumentar o acoplamento ao `ollama_client`.

**Princípios** (detalhes técnicos, mapa de acoplamento e passos em [`PLANO-MULTI-PROVIDER-LLM.md`](PLANO-MULTI-PROVIDER-LLM.md)):
- Interface única `LLMProvider` com um arquivo por integração; particularidades de modelo (ex.: `/no_think` do Qwen) ficam só no adaptador.
- Envio a provedor remoto exige **opt-in explícito** (bloqueado por padrão), redação de segredos em todo envio e registro de provedor/modelo na auditoria.
- Regras determinísticas, Quality Gate e validações continuam decidindo, independentemente do modelo.

**A confirmar antes de implementar:** a assinatura "Google Gemini Pro" (app) não inclui chave da API Gemini, que é cobrada à parte (Google AI Studio).

### 4.4 Ordem das fases e roteiro

A execução controlada (Fase 3) e o orquestrador com Quality Gate (Fase 4) foram antecipados na concepção original para fundamentar análises em fatos executados; as fases seguintes foram renumeradas.

| Fase | Tema | Status |
|---|---|---|
| 1 | API e QA Analyst | **Concluída** |
| 2 | Inspeção segura de repositórios | **Concluída** |
| 3 | Execução controlada de testes e evidências | **Concluída** |
| 4 | Orquestrador de QA e Quality Gate determinístico | **Concluída** |
| 5 | Test Designer | **Concluída** |
| 6 | Automation Engineer | **Concluída** |
| 7 (a) | Bug Investigator | **Concluída** |
| 7b | Security Tester | **Concluída** |
| 8 | QA Reviewer (etapas 1, 2 e 3) | **Concluída** |
| Antes da 9 | Adaptação a modelos locais de portes diferentes: interface `LLMProvider` só com Ollama, perfis por modelo, redação no envio, auditoria de provider/modelo ([plano](PLANO-MULTI-PROVIDER-LLM.md), passos 1, 2 e 5) | Etapas 1, 2 e 3 concluídas; calibração da etapa 4 adiada |
| Antes da 9 | **Agente de análise do projeto inteiro** (linguagens, frameworks, dependências, código, documentação e testes, incluindo a auditoria da suíte existente). Ordem (19/12/2026, revista no mesmo dia): **antecipado para antes da etapa 3**, porque o usuário precisa de análise de código já; os tamanhos de leitura ficam num lugar só, com os valores do 4B, para a etapa 3 ajustar depois. A etapa 4 (calibração) passa a incluí-lo no benchmark. O modelo faz as detecções e o sistema confere a prova: cada afirmação cita arquivo e linha, conferidos no arquivo real; o que não se confirma fica marcado como "não verificado" (não é apagado). A proporção confirmada serve de medida de qualidade por modelo | Incremento 1 concluído (`772c755`); próximo: incremento 2 (Seção 11.3) |
| 9 | Orquestração multiagente com LangGraph | **Concluída** |
| 10 | Jobs assíncronos e **CLI com TUI (`Textual`)** concluídos; interface web fluida permanece como evolução futura | **Concluída** |
| 11 | Memória semântica (ChromaDB) e integrações (GitHub, CI/CD) | Planejada |
| — | Provedores remotos de modelo (Gemini, Anthropic, OpenAI) | Planejado, depois do escopo local ([plano](PLANO-MULTI-PROVIDER-LLM.md)) |

---

## 5. Fases 1 e 2 — API, QA Analyst e Inspeção Segura

### 5.1 Fase 1 — API e QA Analyst (`Concluída`)

- **Objetivo:** validar comunicação FastAPI ↔ Python ↔ Ollama com um único agente recebendo contexto textual.
- **Fora do escopo inicial:** leitura automática de repositórios, execução de comandos, escrita em arquivos, LangGraph, banco de dados e UI web.
- **Contrato comportamental do `QAAnalyst`:**
  - Responder em português brasileiro;
  - Separar `FATO OBSERVADO`, `HIPÓTESE`, `INFORMAÇÃO AUSENTE` e `RECOMENDAÇÃO`;
  - Usar `Risco identificado` somente com evidência explícita e `Risco a investigar` para possibilidades não confirmadas;
  - Usar impacto e probabilidade `não determinável` sem evidência;
  - Marcar cenários como `recomendado, não executado`;
  - *(Correção posterior em 15/12/2026)*: removida regra acoplada ao exemplo de login; regra genérica obriga usar apenas funcionalidades/arquivos informados no contexto.
- **Resposta estruturada (`QAAnalysisStructured`):** `summary`, `problems`, `risks`, `test_scenarios`, `recommendations`, `investigations`, `evidence_references` (adicionada na Fase 3) e `raw_text`.
- **Critérios concluídos:** venv, cliente Ollama, API, agente, testes básicos, chamada real validada, contrato Pydantic, logs/auditoria, `/metrics` e `requirements.lock`.

### 5.2 Fase 2 — Inspeção segura de repositórios (`Concluída`)

- **Objetivo:** analisar projeto autorizado em modo somente leitura, tratando conteúdo do repositório como dado não confiável.
- **Fluxo:** validar caminho contra `REPOSITORY_ALLOWED_ROOTS` → detectar linguagens/frameworks → listar arquivos relevantes ignorando sensíveis e gerados (`.venv`, `__pycache__`, `.pytest_cache`, `dist`, `build`, `.mypy_cache`, `.tox`) → ler documentação, configurações e testes (com redação) → coletar metadados Git sem subprocessos → produzir inventário com `skipped_breakdown` (sem expor nomes sensíveis) → enviar ao `QAAnalyst`.
- **Limites e lotes em `/repositories/analyze`:**
  - Por padrão (ajustado em `1965081`), `include_content=true` com até **18 KB** de conteúdo controlado (antes: 2.000 bytes).
  - Conteúdo > ~6.000 bytes é dividido em lotes (análise intermediária até 300 tokens); apenas os resultados intermediários vão para a consolidação final.
  - Consolidação padrão usa uma chamada de até **1.200 tokens**; `max_consolidation_blocks` (1–3) habilita blocos fixos de 800 tokens (resumo/problemas; riscos/cenários; recomendações/investigações).
- **Validação realizada:** inventário real de `/home/esquilage/qa_orchestrator` (identificou Python e Pytest sem alterar arquivos) e análise real consolidada com `structured_analysis` completo.
- **Lista de arquivos (19/12/2026):** em repositórios Git, o inventário usa `git ls-files --cached --others --exclude-standard` (sem shell, com timeout, sem configuração global e com `core.fsmonitor` desligado; `app/repositories/git_files.py`). Assim respeita o `.gitignore` do projeto e deixa de fora outros repositórios Git aninhados. Fora do Git, ou se o git falhar, volta a varrer as pastas, também ignorando subpastas com `.git` próprio. O campo `file_listing` do inventário informa `git` ou `filesystem`. Motivo: no `collector-core-primary`, a varredura enchia o limite de 1.000 arquivos com `app/data/` (dados ignorados pelo projeto, ~29 mil arquivos) e com um repositório aninhado (`umu-launcher`), e chegava a 0 testes; com o Git, são 132 arquivos e 26 testes.
- **Limites conhecidos:** detecção de frameworks por nomes simples de arquivo; redação por padrões; leitor Git não lê `packed-refs`; a amostra de `/repositories/analyze` é escolhida em ordem alfabética (documentação, configuração e testes até 18 KB, pulando arquivos acima de 4 KB) e nunca inclui o código da aplicação.

---

## 6. Fases 3 e 4 — Execução Controlada, Orquestrador e Quality Gate

*(Nota: conforme decisão de 15/12/2026 em `07-decisoes-tecnicas.md`, os módulos das Fases 3 e 4 permanecem implementados e funcionais, mas fora do fluxo principal sem execução.)*

### 6.1 Fase 3 — Execução controlada de testes e coleta de evidências (`Concluída`)

- **Componentes:** `CommandExecutionPolicy` (`app/execution/policy.py`), `AuditStore` (`app/storage/audit_store.py`), `ApprovalService` (`app/execution/approvals.py`), `CommandExecutor` (`app/execution/executor.py`), `app/api/executions.py`.
- **Ciclo de vida da solicitação (`EXR-…`):**
  ```text
  pending --aprovar (token)--> approved --run--> running --> executed (processo terminou)
     |                            |                     \--> failed   (timeout ou erro ao iniciar)
     +--rejeitar (token)--> rejected <--rejeitar--+
                                  approved --prazo vencido--> expired
  ```
  - Transições atômicas (`UPDATE ... WHERE status IN (...)`): aprovação de **uso único**, com TTL (`APPROVAL_TTL_SECONDS`, padrão 900 s).
  - Revalidação do `argv` contra a política antes de executar; divergência recusa a execução.
- **Aprovação humana:** header `X-Approval-Token` comparado em tempo constante a `APPROVAL_TOKEN`. Sem token configurado → `503` (bloqueado por padrão).
- **Comandos permitidos (`<python da API> -m <módulo>`):**

  | Comando | Argumentos fixos | Flags permitidas | Disponível |
  |---|---|---|---|
  | `pytest` | `-p no:cacheprovider --color=no` | `-q -v -x -rA -rf --no-header --collect-only --tb=… --maxfail=N -k <expr>`, caminhos/IDs `arquivo::teste` | Sim |
  | `ruff` | `check --no-fix --no-cache --output-format=concise` | `--statistics`, caminhos | Não instalado |
  | `mypy` | `--cache-dir=/dev/null --no-color-output` | `--ignore-missing-imports --strict`, caminhos | Não instalado |

- **Isolamento e limites:** `create_subprocess_exec` (nunca `shell=True`), `stdin` fechado, nova sessão/grupo de processos, ambiente mínimo (`HOME`/`TMPDIR` temporários, `PYTHONDONTWRITEBYTECODE=1`), `setrlimit` (`RLIMIT_AS`, CPU, `RLIMIT_FSIZE`, core 0), timeout, saída limitada e redigida, concorrência (`EXECUTION_MAX_CONCURRENCY`), instantâneo antes/depois (`repository_modified` e `repository_changes`; ignora `.git`, `.venv`, `venv`, `node_modules`).
- **Evidência (`EV-xxxxxxxxxxxx`):** `argv`, `cwd`, `exit_code`, `timed_out`, duração, timestamps, `stdout`/`stderr` redigidos e truncados, `output_sha256`, alterações e limites aplicados.
- **Integração com `QAAnalyst` (`POST /executions/analyze`):** até 5 `evidence_ids`; retorna `execution_facts` determinísticos (fonte confiável), análise, `cited_evidence_ids`, `uncited_evidence_ids`, `unknown_evidence_references` e `citations_complete`. O objetivo enviado ao modelo já inclui linhas de citação prontas.
- **Validação real (15/12/2026, porta 8013):** `pytest -q tests` → `EV-2c4f34d4b875` (`exit_code 0`, `58 passed`, 3,4 s), bloqueios `409`/`403` confirmados, `pytest -p evil` auditado como `command_denied`, nenhum arquivo alterado, `citations_complete: true`.

### 6.2 Fase 4 — Orquestrador de QA e Quality Gate (`Concluída`)

- **Componentes:** `QARunStore` (`qa_runs`, `qa_run_steps`), `VerificationPlanner`, `QualityGateEvaluator`, `QAOrchestrator`, `evidence_analysis.py`, `app/api/runs.py`.
- **Ciclo de vida da sessão (`RUN-…`):**
  ```text
  created -> inspecting -> analyzing_context -> awaiting_approval
    -> executing -> evaluating_gate -> completed (PASS | FAIL | INCONCLUSIVE)
    (ou evaluating_gate sem verificações válidas; ou cancelled / expired; ou failed em erro interno)
  ```
  - Cada transição é gravada em `qa_run_steps` na mesma transação SQLite e gera evento de auditoria (`operation = qa_run`).
  - O orquestrador não conhece `APPROVAL_TOKEN`: cria solicitações com `requested_by = qa-orchestrator:<RUN-id>`.
  - `POST /qa-runs/{id}/advance` é retomável; `asyncio.Lock` protege por processo e `UPDATE` atômico entre processos (`409`).
- **Planejamento determinístico:** sem `verifications`, se houver testes Python propõe `pytest -q --tb=short` (obrigatória). Com `verifications`, valida até 10 itens na política (inválidas viram `valid: false` sem solicitação). O modelo não propõe comandos.
- **Regras do Quality Gate (`qg-1`, evoluído para `qg-2` na Fase 7b):**
  - Precedência: **`FAIL > INCONCLUSIVE > PASS`**.
  - `FAIL`: qualquer evidência com `exit_code != 0`, `timed_out` ou `repository_modified` (mesmo opcional), violação crítica de política ou *(qg-2)* achado de segurança **crítico** aberto (`security_critical`).
  - `INCONCLUSIVE`: nenhuma verificação obrigatória planejada; obrigatória sem evidência aprovada; *(qg-2)* achado de segurança **alto** aberto (`security_review`) ou análise apontada inexistente (`security_scan_missing`).
  - `PASS`: todas as obrigatórias (ao menos uma) com `EV-*`, `exit_code == 0`, sem timeout, sem modificação e sem achados críticos/altos abertos.
- **Relatório (`GET /qa-runs/{id}/report`):** chaves `run`, `inventory_summary` (com `skipped_breakdown` e `skipped_note`), `plan`, `approvals`, `evidences`, `quality_gate` (determinístico), `analysis` (complementar) e `steps`.
- **Validações reais e testes manuais (15/12/2026):**
  - `RUN-f803a2619470`: PASS (1/1 obrigatória, `EV-68997189acef`, `citations_complete: true`, sem alteração no repo).
  - Ajustes após testes manuais (`RUN-6a14ef01d095`, `RUN-58001b48b636`, `RUN-42a948fcf11e`, `RUN-73ebe09f45dc`): limite da análise de contexto elevado de 600 → 1.200 tokens; adição de `skipped_breakdown`/`skipped_note`; recomendação de `OLLAMA_TIMEOUT_SECONDS=600` em CPU.

---

## 7. Fase 5 — Test Designer (`Concluída`)

- **Objetivo:** analisar código autorizado e propor casos estruturados (positivos, negativos e de borda) com rastreabilidade até unidades reais do projeto.
- **Linguagens:** Python, Java, C#, JavaScript/TypeScript, Go, Elixir e Ruby. Python usa AST; as demais stacks usam extração determinística por declarações e blocos.
- **Fluxo:**
  1. Extração de baseline (`app/test_design/units.py`): endpoints Python com prefixos completos de `APIRouter`/`include_router`, funções e métodos públicos; nas demais linguagens, funções/métodos públicos por padrões; trecho redigido até 1.500 bytes; referência a testes existentes; prioridade `endpoints > funções > métodos` (sem teste primeiro).
  2. Descoberta opcional pelo modelo (`discover_units: true`, padrão): o modelo recebe os arquivos redigidos e sugere arquivo, símbolo, tipo e linhas; o filtro determinístico confirma o candidato contra o baseline, descarta símbolos inventados/linhas incompatíveis e só então atribui `U-*`. Se a resposta falhar, o baseline determinístico é usado como fallback.
  3. Geração em dois modos:
     - `batch` (padrão): lotes de até 3 unidades / ~3.000 bytes, até 2.000 tokens de resposta; se JSON vier truncado, aproveita casos completos (`batch_warnings`, status `partial`).
     - `per_type`: 1 chamada por unidade e tipo (`positivo`, `negativo`, `borda`), até 1.200 tokens, exigindo `minItems: 1` no JSON Schema (`max_cases_per_type` 1–4, padrão 2); registro em `generation_calls`.
  4. Validação determinística (`app/test_design/service.py`): descarta `unit_id` desconhecido, tipo inválido, título/resultado vazio, sem passos, duplicados e excesso por unidade.
  5. Numeração `TC-001…`, cobertura por unidade, lacunas (`gaps`), gravação em `test_designs` e exportação JSON/Markdown.
- **Contrato do caso (`TC-…`):** `id`, `unit_id`, `title`, `type` (`positivo`/`negativo`/`borda` ou `seguranca` na Fase 7b), `priority` (`alta`/`media`/`baixa`), `preconditions`, `steps`, `test_data`, `expected_result`, `status` (sempre `proposto, não executado`), `trace` (`file`, `symbol`, `route`, `line_start`, `line_end`). `source_note` explicita que comportamentos são inferidos do código.
- **Status do desenho:** `completed`, `partial`, `failed` ou `extracted` (`generate: false`).
- **Validações reais (15/12/2026) em `app/core/metrics.py`:**
  - `TD-6ea45eeceb95` (`batch`, ~1 min 48 s): 4 casos válidos, 0 rejeitados, sem negativos (lacunas visíveis).
  - `TD-98acc97ddde6` → correção do limite para 2.000 tokens, aproveitamento parcial e renomeação dos módulos `test_*` → repetição `TD-e572a1f2d5bd` (~1 min 5 s, 4 casos válidos).
  - `per_type`: com lista vazia permitida gerou só 3 positivos (~1 min 50 s); com `minItems: 1` gerou 16 casos sem lacunas (~4 min), porém com qualidade mista (parte inventada → revisão humana obrigatória).

---

## 8. Fase 6 — Automation Engineer (`Concluída`)

- **Objetivo:** converter casos `TC-…` escolhidos por um humano em testes automatizados **Pytest** ou **Playwright (endpoints)**, entregues como **diff aplicável com `git apply`**, sem escrever nem executar nada.
- **Fluxo:** casos escolhidos → 1 chamada por caso (`TestGenerator`/`AutomationEngineer`, JSON Schema `imports` + `test_code`) com contexto (trecho da unidade, import do módulo, app FastAPI e rotas com prefixos, `__init__` da classe, trecho de `conftest.py` e de um teste existente, regras/modelo do framework) → validação estática AST → montagem de `tests/generated/test_ap_<id>.py` (+ `__init__.py` se `tests/` for pacote) → diff unificado → SQLite (`automation_proposals`).
- **Validação estática (`app/automation/codegen.py`):**

  | Regra | Efeito |
  |---|---|
  | Exatamente uma função de teste e nada mais no corpo | Rejeita |
  | `async def` | Rejeita |
  | Ao menos uma verificação (`assert`, `pytest.raises`, `expect`) | Rejeita |
  | Imports permitidos: stdlib, `pytest`, `playwright`, `httpx`, `fastapi`, `starlette`, `pydantic`, pacotes do projeto e dependências declaradas (`requirements*.txt`, `pyproject.toml`) | Outros rejeitados |
  | Módulos proibidos: `subprocess`, `socket`, `ctypes`, `multiprocessing`, `shutil`, `pty`, `requests`, `urllib` | Rejeita |
  | Chamadas proibidas: `eval`, `exec`, `compile`, `__import__`, `os.system`, `os.popen`, `os.remove` etc. | Rejeita |
  | Playwright: fixture `playwright` e uso da constante `BASE_URL` | Rejeita se ausente |
  | Nomes não definidos nem importados | Rejeita (completa imports óbvios: `pytest`, nomes de `unittest.mock` como `patch`/`MagicMock`/`AsyncMock`, stdlib, símbolo testado; normaliza nome nu de módulo) |
  | Import do próprio projeto inexistente | Rejeita se usado; remove se sem uso |
  | Fixtures fora das padrão (`tmp_path`, `monkeypatch`, `capsys`, `caplog`) | Aviso |
  | `TestClient` sem `with` (lifespan não roda) | Aviso |

  Cada teste recebe nome `test_tc_<n>` e docstring de rastreabilidade. Rejeições guardam motivo e `raw_excerpt`. Falha inesperada na validação rejeita apenas aquele caso (`1965081`). Na Fase 8, `POST /automation-proposals` passou a retornar `review_warnings` para casos rejeitados na revisão mais recente do desenho.
- **Validações reais:**
  - **Pytest (cópia do `qa_orchestrator`, 15/12/2026):** `AP-3d8d740ae582` (2/4 passam; construtor inventado) → com `__init__` no prompt `AP-efd8798b4530` (**3/4 passam**; TC-006 falha por supor tempo fixo).
  - **Playwright (15/12/2026):** com modelo de código no prompt (`AP-f725dca83c0f`), teste síncrono com `BASE_URL` válido (não executado por falta de Playwright).
  - **Aplicação real pelo usuário (15/12/2026):** `AP-b7032ef059c7` (TC-005, TC-008, TC-015) aplicada com `git apply` em `tests/generated/test_ap_b7032ef059c7.py` (**3 passed**).
  - **Demonstração em repositório externo (`eclipsee_backend`, FastAPI + SQLModel, 15–16/12/2026, commit `1965081`):** desenho `TD-9813e8bef1c7` (19 casos); 18 não-borda enviados em 4 rodadas iterativas (9 → 13 → 15 → 14+4 aceitos), resultando em **7/18 corretos** na revisão manual. Achado real: em `import_dictionary`, `decode("latin-1")` nunca falha, tornando o erro 400 inalcançável.

---

## 9. Fase 7 — Bug Investigator e Security Tester (7b)

### 9.1 Fase 7a — Bug Investigator (`Concluída`, commit `6c4f2a0`)

- **Objetivo:** investigar falha relatada pelo QA (sem executar nada) e propor hipóteses de causa raiz fundamentadas no código e no `git log` (somente leitura).
- **Fluxo:** relato (`description`, `test_output`, `logs` — ao menos um) → limpeza (remove cores ANSI, redige segredos, preserva o **fim** de saída e log) → localização (traceback Python último quadro primeiro → `caminho:linha` → funções/classes/rotas citadas; rota exata vence parametrizada; caminhos de container resolvidos pelo sufixo; ignora bibliotecas/sensíveis) → até 5 trechos numerados / 4,5 KB (função inteira ou a partir da definição) → `git log` seguro (até 10 commits, sem autor) → `BugInvestigator` (7 seções) → checagem determinística de citações → SQLite (`bug_investigations`, ID `BI-…`).
- **Checagem de citações (`citation_check`):** valida `[código: arquivo:linha]` contra os trechos entregues e `[commit: hash]` contra os commits coletados; verifica seções ausentes e se hipóteses citam código. Relatório Markdown exibe aviso se houver citação inválida.
- **Validação real (`eclipsee_backend`, 16/12/2026):** bug real do `decode("latin-1")` em `POST /api/dictionaries/import`.
  - Rodada 1 (`BI-2d6cdb78fdb3`, 7 min 47 s): rota parametrizada casou errado e trecho foi cortado antes do `decode`.
  - Rodada 2 (`BI-1cd3606b1641`, 4 min 29 s), após correção: localizou `import_dictionary` (linhas 175–204) e linhas 184–189; 4 citações válidas, 7 seções. Limite observado: modelo 4B não deduziu que `latin-1` nunca falha, mas apontou o local exato para confirmação humana.

### 9.2 Fase 7b — Security Tester (`Concluída`, commits `d90223f`, `cbbe493`)

- **Princípio:** **regras encontram, IA explica** (o modelo faz apenas triagem dos achados, sem procurar vulnerabilidades novas e sem alterar severidade nem veredito).
- **Fora do escopo:** configuração (`DEBUG`, `.env` versionado), CVEs em rede, frameworks além de FastAPI nas regras de rota/auth, rastreamento de SQL em variáveis intermediárias.
- **Regras determinísticas (`app/security/rules.py` — 15 regras):**

  | Regra | Severidade | Detecção |
  |---|---|---|
  | `code-injection` | crítica | `eval`/`exec` com argumento não constante |
  | `command-injection` | crítica (média se constante) | `subprocess.*(shell=True)`, `os.system`/`os.popen` |
  | `sql-injection` | alta | `execute`/`executemany`/`executescript`/`raw`/`text()` com f-string, `%`, `+` ou `.format()` |
  | `unsafe-deserialization` | alta | `pickle`/`marshal`/`dill`/`shelve`, `yaml.load` sem SafeLoader |
  | `jwt-verification-disabled` | alta | `jwt.decode` com `verify_signature: False` |
  | `hardcoded-secret` | alta | nome sensível com texto fixo, formato conhecido de token ou URL com credencial |
  | `path-traversal` | alta | `open`/`FileResponse`/`send_file`/`os.remove`… em rota com parâmetro da rota no caminho |
  | `route-without-auth` | alta (escrita) / média (leitura) | rota sem `Depends`/`Security` de autenticação quando o projeto autentica outras rotas |
  | `no-authentication` | média | nenhuma rota autenticada no projeto (achado único) |
  | `cors-wildcard` | alta (com `allow_credentials`) / média | `CORSMiddleware` com `allow_origins=["*"]` |
  | `upload-without-size-limit` | média | `UploadFile` sem checagem de tamanho nem 413 na rota |
  | `tls-verification-disabled` | média | `verify=False` |
  | `insecure-temp-file` | média | `tempfile.mktemp` |
  | `weak-hash` | baixa | `hashlib.md5`/`sha1` sem `usedforsecurity=False` |
  | `unpinned-dependency` | baixa | dependência sem `==` (por arquivo; `pyproject.toml` com lockfile não conta) |

  Rotas públicas por natureza (`health`, `docs`, `login`, `token`, `register`, `status`…) são isentas; autenticação é detectada no parâmetro, decorador, `APIRouter`, `FastAPI` ou `include_router`.
- **Triagem pelo modelo:** lotes de 2 achados (1.200 tokens, ajustado após lote truncado na rodada 1) com nova tentativa achado a achado em caso de truncamento; trecho numerado ±8 linhas; achados sem trecho (`unpinned-dependency`, `no-authentication`) usam recomendação determinística. Classificação: `provável`, `possível falso positivo` ou `incerto`. Máximo de 30 achados (padrão 9).
- **Casos de teste de segurança (modelos fixos, salvos em `TD-…` com `source: "security-tester"`):**
  - `sql-injection` → `' OR '1'='1` (sem 500 / registros extras);
  - `path-traversal` → `../../../../etc/passwd` (400/404, sem conteúdo);
  - `route-without-auth` → sem credenciais (401/403);
  - `upload-without-size-limit` → 11 MB em memória (413/400);
  - `cors-wildcard` → `Origin` não autorizada (sem `Access-Control-Allow-Origin`).
  *(Regras fora de rota não geram caso.)*  
  *(Correção `cbbe493`: adicionado campo `status` ausente em desenhos de segurança para exportação correta.)*
- **Integração com Quality Gate (`qg-2`):** `POST /qa-runs` aceita `security_scan_id` (mesmo repositório; lido na hora da avaliação). Crítico aberto → `FAIL` (`security_critical`); alto aberto → `INCONCLUSIVE` (`security_review`). Descarte humano via `POST /security-scans/{id}/findings/{fid}/dismiss` com `X-Approval-Token` e motivo (auditado como `security_finding_dismissed`).
- **Validação real (`eclipsee_backend`, 18/12/2026):** 27 arquivos, 26 rotas → 8 achados (4 altos, 2 médios, 2 baixos). Rodada 1 (lotes de 3, 900 tokens, 6,8 min): 1 lote cortado. Rodada 2 (lotes de 2, 1.200 tokens + retry, 7,5 min): **8/8 triados**. Cadeia até teste validada para `upload-without-size-limit` (`test_tc_001` esperando 413). Corrigida atribuição anotada em `redact_secrets` e explicado marcador `<REDACTED_SECRET>` no prompt após falso negativo no `SF-004`.

---

## 10. Fase 8 — QA Reviewer (`Concluída`)

- **Objetivo:** fornecer segunda opinião sob demanda (`POST /reviews`) sobre artefatos gerados (`AP-`, `TD-`, `BI-`, `SS-`), sem executar nada e sem alterar os originais (correções saem em novo diff ou nova versão).
- **Regra central:** regras determinísticas decidem o veredito (`aprovado` / `ajustar` / `rejeitar`); o modelo apenas compara/explica e só eleva `aprovado → ajustar`. Correções são geradas **apenas** quando as regras apontam problema e aceitas somente se reduzirem os problemas pelas regras.

### 10.1 Etapa 1 — Testes gerados (`AP-…`, commit `7657e20`)

Regras em `app/review/generated_tests.py` (com `TestGenerator` extraído para compartilhamento com o Automation Engineer; diff das correções em `GET /reviews/{id}/diff`, arquivo `tests/generated/test_rv_….py`):

| Regra | Severidade | O que detecta |
|---|---|---|
| `no-assertion` | rejeitar | teste sem `assert`/`pytest.raises` |
| `weak-assertion` | ajustar | apenas `assert obj`, `is not None`, `isinstance` |
| `status-mismatch` | rejeitar | status verificado incompatível com o caso |
| `status-not-checked` | ajustar | caso de rota com status esperado, teste não verifica |
| `route-not-called` / `route-mismatch` | rejeitar | não chama método + caminho (com prefixos) da rota |
| `declared-status-mismatch` | rejeitar | espera 2xx diferente do `status_code` declarado na rota (qualquer chamada, inclusive setup) |
| `async-client-in-sync-with` | rejeitar | `httpx.AsyncClient` em `with` síncrono |
| `wrong-framework-client` | rejeitar | `app.test_client()` (Flask) |
| `missing-precondition` | ajustar | sucesso em rota com `{id}` sem criar recurso; 409 sem criar primeiro registro |
| `test-data-missing` | ajustar | dado entre aspas do caso ausente no teste |
| `exception-not-checked` | ajustar | caso espera `XError`, teste sem `pytest.raises` |
| `swallowed-exception` / `sleep` | ajustar | `try/except` sem relançar; espera fixa |
| `generation-warning` | ajustar | avisos da geração (ex.: `TestClient` sem `with`) |

**Validação (`AP-66280bff1023`, 9 testes, `eclipsee_backend`):** só regras pegaram todos os erros reais sem falso alarme nos aprovados; rodada 1 (26,8 min, 5 correções, 1 boa) → ajustes (sem correção sem regra; "aderente" como normal; `declared-status-mismatch`) → rodada 2 (10,8 min, 1 aprovado, 2 correções).

### 10.2 Etapa 2 — Casos de teste (`TD-…`, commit `ca4bd51`)

Regras em `app/review/cases.py` (código até 3.000 caracteres enviado ao modelo; saída em novo desenho `TD-…` com `source: "qa-reviewer"`, `reviewed_from`, `review_id`; Automation Engineer emite `review_warnings` ao automatizar caso rejeitado):

| Regra | Severidade | O que detecta |
|---|---|---|
| `contradicts-code` | rejeitar / ajustar | status fora dos possíveis (`HTTPException`/`HTTP_xxx`, `status_code`, 422 se há parâmetros, 401/403 se há auth) ou exceção não levantada/tratada (implícitas aceitas). Isento para `seguranca`. |
| `missing-precondition` | ajustar | sucesso em `{id}` sem criação; conflito sem 1º registro; conflito em PUT/PATCH sem **dois** registros |
| `unverifiable-expected` | ajustar | "com sucesso", "corretamente", "como esperado" sem critério concreto |

Status no texto: restritos a 200–599, ignorando números de ID (`id 123`, `#404`).  
**Validação (`TD-9813e8bef1c7`, 19 casos, 14,1 min):** regras pegaram pré-condições de TC-002/005/007/008 e texto vago de TC-005/008; reescritas boas para TC-002/005/008; criada regra dos 2 registros a partir da reescrita falha de TC-007.

### 10.3 Etapa 3 — Relatórios (`BI-…` e `SS-…`, commits `372a2cc`, `2c36173`)

Regras em `app/review/reports.py` (nova versão `BI-…` ou `SS-…`; achados de segurança **nunca** são removidos):

**Investigações (`BI-…`):** `citation-invalid` (rejeitar), `citation-out-of-context` (rejeitar), `citation-mismatch` (ajustar), `fact-without-evidence` (ajustar/rejeitar), `hypothesis-without-evidence` (ajustar), `invented-name` (ajustar). Modelo aponta `contradicao`, `correcao_inventada` ou `sem_base` com trecho exato.

**Análises de segurança (`SS-…`):** `secret-leak` (rejeitar; redação automática sem modelo), `invented-fix` (ajustar; valida símbolos/parâmetros no projeto, virtualenv e stdlib segura, versões fixadas e parâmetro de driver `%s`/`?`/`:nome`/`$1` como identificador SQL — ex.: `CREATE DATABASE %s`). Segunda opinião só eleva quando achado em dúvida/descartado parece real.

**Ajustes pós-validação (`2c36173`):**
1. **Segredos:** rodada 1 vazou segredos porque o código ia sem redação; corrigido com redação na entrada (código **e** achado/triagem), limpeza na saída e marcador descritivo `<SEGREDO_REAL_OCULTO: senha em URL>`.
2. **Contexto da segunda opinião:** envia a função inteira que contém a linha (sem corte de 1.500 caracteres que escondia a linha).
3. **Prova obrigatória:** `contradicao`/`correcao_inventada` (investigações) e `"é real"` (segurança) só contam com arquivo, linha e trecho literal conferidos no código; sem prova são descartados e contabilizados.

---

## 11. Agente de Análise do Projeto — Project Analyst (`Concluído`)

- **Objetivo:** o modelo lê o projeto (ou um escopo de pastas e arquivos) e detecta linguagens, frameworks, dependências, configuração, componentes, testes, documentação e riscos; o sistema confere a prova de cada afirmação. Decisões do usuário (19/12/2026): **o modelo faz as detecções** (funciona em qualquer linguagem) e **o sistema confere a prova** (pensando também em quem usa modelos locais mais robustos).
- **Estado:** incrementos 1, 2 e 3 concluídos e validados (23/12/2026), com auditoria determinística de suíte estendida para Java, C#, JavaScript/TypeScript, Elixir e Ruby além de Python. A etapa 3 da adaptação a modelos locais (perfis por modelo), a Fase 9 (LangGraph) e a base da Fase 10 (jobs, SSE e CLI/TUI) também foram concluídas; a calibração da etapa 4 segue adiada. Próximos trabalhos: interface web, Fase 11 e provedores remotos.

### 11.1 Incremento 1 — leitura, detecção por pedaço e conferência (`Concluído`)

- **Código:** `app/project_analysis/chunking.py` (categorias, leitura redigida, pedaços), `app/project_analysis/verification.py` (conferência), `app/project_analysis/service.py` (fluxo, cobertura, relatório `render_report`), `app/agents/project_analyst.py` (prompt e JSON Schema), `app/api/project_analyses.py` (rotas), `ProjectAnalysisStore` em `app/storage/audit_store.py` (tabela `project_analyses`), testes em `tests/test_project_analyses.py`.
- **Fluxo:** inventário pelo Git (respeita `.gitignore`) → escopo (`paths`, relativos à raiz; `..` e caminhos absolutos recusados) → categorias (dependências, configuração, README, código, testes, documentação; binários, lockfiles e gerados ficam de fora) → leitura com redação completa → pedaços de até 3.500 caracteres com número de linha (arquivos pequenos juntos, grandes divididos sem quebrar linha) → uma chamada por pedaço com JSON Schema (`file` restrito aos arquivos do pedaço; até 6 constatações; ordem `file, line, evidence, statement, kind` — o tipo vem **depois** da frase, porque o modelo escreve na ordem do schema e, com o tipo primeiro, nunca usava `risco`) → conferência → SQLite (`PA-…`, constatações `F-…`).
- **Conferência:** `verificada` se o trecho existe no arquivo mostrado — na linha citada, a até 2 linhas (linha ajustada, guarda `cited_line`), em outra linha do arquivo ou atravessando linhas. Compara conteúdo, não formatação: ignora marcação Markdown (`*`, `_`, `` ` ``), espaços e quebras de linha, `\n` escrito por extenso, número de linha copiado e o `…` que a leitura acrescenta em linhas longas. Senão fica `não verificada` com o motivo. Nada é apagado; a proporção verificada é a medida de qualidade por modelo.
- **Limites (`ChunkLimits`, valores do 4B; a etapa 3 vai ajustá-los por modelo):** 3.500 caracteres por pedaço, 300 por linha, arquivos até 200 KB, `max_chunks` padrão 12 (máx. 300). Ordem de leitura: dependências, configuração, README, código, testes, documentação; o que não coube aparece na cobertura (`files_not_analyzed`). Para após 3 pedaços seguidos com erro.
- **Validação real (`collector-core-primary`, escopo `app/api/routes/auth.py`, `app/api/routes/siconfi.py`, `requirements.txt`, `README.md`, 6 pedaços):**

  | Rodada | Constatações | Verificadas | Tipadas como `risco` | Tempo por pedaço |
  |---|---|---|---|---|
  | `PA-e9e888ba4009` (prompt inicial, 8 por pedaço, tipo antes da frase) | 48 | 71% (83% reaplicando a conferência atual) | 0 | 3,3 min |
  | `PA-87fb5c92a936` (6 por pedaço, tipo depois da frase, frases ≤ 25 palavras) | 36 | 81% | 9 | 1,9 min |

  Os riscos de injeção de SQL apontados são reais (`uf`, `cod_ibge`, `codigos_ibge` em f-strings de consultas DuckDB no `siconfi.py`). Limitações observadas no 4B: riscos exagerados quando falta contexto de outro arquivo (F-021/F-026 tratam `indicador.value`, que é um `Enum` fixo, como possível injeção), uma classificação errada (F-024 `GOLD_PATH` como dependência), e a rota `/me` atribuída ao arquivo errado nas duas rodadas (barrada pela conferência). As não verificadas restantes são, em geral, consultas que o modelo "reescreveu" com `...`.
- **Custo no 4B em CPU:** ~1,9 min por pedaço. `app/api/routes` = 23 pedaços (~45 min); `collector-core-primary` inteiro = 188 pedaços (~6 h). Para projetos grandes, analisar por escopo.

### 11.2 Como testar

```bash
curl -s -X POST http://127.0.0.1:8002/project-analyses -H "Content-Type: application/json" \
  -d '{"repository_path":"/home/esquilage/datacrypt/collector-core-primary","requested_by":"voce","paths":["app/api/routes/auth.py","app/api/routes/siconfi.py","requirements.txt","README.md"],"max_chunks":6}' \
  | jq '{id, status, summary}'
curl -s http://127.0.0.1:8002/project-analyses/PA-…/report
```

### 11.3 Incremento 2 — síntese final (`Concluído`)

**Objetivo:** depois da leitura por pedaços, o modelo junta as constatações **verificadas** numa análise geral do projeto, sem ler o código de novo e sem acrescentar fatos.

**Entrada da síntese (montada de forma determinística):**
- constatações verificadas em forma compacta: `F-012 [risco] frase — arquivo:linha` (sem o trecho, para caber);
- resumos por pedaço (`chunk_summaries`), cortados;
- inventário determinístico e cobertura (pedaços lidos de quantos, arquivos não lidos, número de não verificadas).

**Caber no 4B (contexto de 4.096 tokens):** se a entrada passar de um teto (ex.: 3.500 caracteres, num `SynthesisLimits` ao lado de `ChunkLimits` para a etapa 3 ajustar), fazer em dois níveis: uma chamada por grupo de tipos (riscos; componentes e configuração; frameworks, dependências e linguagens; testes e documentação), cada uma devolvendo um resumo curto que **já cita os `F-…`**; depois uma chamada final que combina esses resumos. Projetos pequenos: uma chamada só.

> **Como ficou (23/12/2026):** a especificação abaixo foi implementada em `5001155` (síntese em texto livre). A validação real mostrou que o 4B junta citações no fim do parágrafo e mistura temas, e o padrão passou a ser a **síntese estruturada** (`app/project_analysis/structured_synthesis.py`), descrita no fim desta seção. O texto livre continua disponível com `SynthesisLimits(structured=False)`.

**Saída (texto com títulos fixos, como o Bug Investigator):**
1. Visão geral do projeto
2. Linguagens, frameworks e dependências
3. Arquitetura e componentes
4. Testes
5. Documentação
6. Riscos priorizados — cada risco com prioridade (alta/média/baixa) e justificativa; riscos repetidos agrupados numa entrada que cita todos os `F-…` (ex.: os vários pontos de injeção de SQL do `siconfi.py` viram um risco só)
7. Recomendações (recomendado, não executado)
8. Limites desta análise (cobertura, não verificadas, o que não foi lido)

**Regras e conferência determinística (mesmo espírito do `check_citations` do Bug Investigator):**
- toda afirmação cita `[F-012]`; conferir que cada `F-…` citado existe e é **verificado** (citar não verificado ou inexistente = citação inválida, listada no relatório);
- seções 2, 3 e 6 sem nenhuma citação geram aviso;
- a síntese não pode trazer arquivo, rota ou biblioteca que não apareça nas constatações citadas (aviso de "nome sem base", como `invented-name` do QA Reviewer);
- quando um risco depender de contexto que o modelo não viu (caso do `Enum` acima), pedir que marque "a confirmar" em vez de afirmar.

**API e persistência:**
- `POST /project-analyses` ganha `synthesize: bool = true`; se a síntese falhar, a leitura por pedaços continua salva e o status fica `partial`;
- `POST /project-analyses/{id}/synthesis` refaz só a síntese de uma análise existente, **sem reler o código** — permite iterar o prompt da síntese em minutos sobre `PA-87fb5c92a936`, em vez de repetir os ~12 min de leitura;
- campo `synthesis` no registro: `report`, `sections`, `citation_check`, `calls`, `duration_seconds`;
- relatório Markdown: a síntese vem primeiro; as seções atuais por tipo viram apêndice ("Constatações detalhadas").

**Testes esperados:** modelo simulado com citações válidas e inválidas; caminho em dois níveis quando há muitas constatações; falha da síntese preservando a leitura; refazer a síntese de uma análise salva; nenhuma constatação não verificada usada como base.

**Validação real sugerida:** refazer a síntese sobre `PA-87fb5c92a936` e conferir se os vários pontos de injeção viram um risco agrupado e priorizado, se o token em cabeçalho aparece e se o `Enum` vira "a confirmar".

**Síntese estruturada (padrão desde 23/12/2026):**
- **Formato configurável:** `SynthesisLimits.structured` (`True` por padrão). Os perfis da etapa 3 e os provedores externos escolhem entre estruturada e texto livre junto com os demais limites.
- **O modelo escreve itens, o sistema monta o texto:** JSON Schema (`synthesis_schema` em `app/agents/project_analyst.py`) com uma lista por parte (`visao_geral`, `stack`, `arquitetura`, `testes`, `documentacao`, `riscos`, `recomendacoes`). Cada item tem `statement` e `citations`, com no mínimo 1 citação e as citações restritas por `enum` aos IDs **verificados** daquela chamada. Riscos trazem também `justification`, `to_confirm` e `priority` (a prioridade vem por último, depois da justificativa).
- **O que o sistema já sabe é escrito sem o modelo:** "Limites desta análise" (cobertura, verificadas e não verificadas, arquivos de teste lidos, arquivos não lidos) e as seções sem constatações (ex.: "Nenhum arquivo de teste foi lido nesta análise (26 no inventário)"). Essas seções ficam isentas da exigência de citação.
- **Chamadas:** se tudo couber em `max_input_chars`, uma chamada só (`structured_single`); senão, uma por grupo (riscos e recomendações; arquitetura; stack; testes e documentação), divididas em lotes se preciso, mais uma para a visão geral feita a partir dos itens já escritos (`structured_groups`). Sem constatações verificadas, nenhuma chamada (`structured_empty`).
- **Pós-processamento determinístico:** remove itens repetidos; ordena os riscos por prioridade e descarta o risco cujas citações já estão contidas em outro mais prioritário (aviso "risco(s) repetido(s) descartado(s)"). Uma parte com JSON inválido vira aviso e as outras seguem.
- **Conferência:** a mesma da síntese em texto (`check_synthesis_citations`), mais os avisos `uncited_sentences` (frases sem citação) e `tests_citing_other_kinds` (a seção "Testes" citando constatações que não são de teste). Esses avisos não invalidam a síntese. O registro guarda os itens em `synthesis.items` (útil para a Fase 9).

**Validação real em `PA-87fb5c92a936` (6 pedaços, 29 verificadas):**

| Versão | Tempo | Frases sem citação | Seção "Testes" | Riscos duplicados | Avisos |
|---|---|---|---|---|---|
| Texto v1 (`5001155`) | 4,9 min | várias (14 IDs no fim de um parágrafo) | ✗ política de contribuição tratada como teste | não | 1 (`/docs` sem base) |
| Texto v2 (prompt ajustado, `533ad50`) | 9,1 min | 3 | ✓, mas com citação à toa | sim (F-021 e F-026 duas vezes) | 3 |
| **Estruturada** | **5,7 min** | **0** | ✓ escrita pelo sistema | não | **0** |

O resultado: dois riscos "Alta" (injeção de SQL agrupando 7 pontos; tokens nos cabeçalhos da resposta), um item por ponto na arquitetura e na stack, "Testes" e "Limites" exatos.

**Limitações observadas no 4B (comparar na calibração da etapa 4):**
- `to_confirm` nunca usado: F-021 e F-026 (valor vindo de um `Enum`) entram no risco de injeção como certos. A constatação não diz que é um `Enum`, então a síntese não tem como saber. Possível melhoria futura: a leitura por pedaços ou uma regra AST marcar valores vindos de `Enum`.
- Recomendações rasas: "criptografar os tokens no cabeçalho" em vez de HTTPS e não devolver o token em dois cabeçalhos.
- A visão geral repete a arquitetura, e algumas frases citam até 8 IDs (corretas, mas pouco específicas).

### 11.4 Incremento 3 — auditoria da suíte de testes existente (`Concluído`)

- **Código:** `app/project_analysis/suite_audit.py` (o nome não começa com `test_` para o inventário não classificá-lo como teste). Roda dentro de `POST /project-analyses` (`audit_tests`, padrão `true`), **sem modelo**, em ~3 s no `collector-core-primary` inteiro. Nada é executado.
- **Regras por teste existente** (funções `test*` e métodos `test*` de classes), reaproveitando `app/review/generated_tests.py`: sem verificação (`no-assertion`), só verificações fracas (`weak-assertion`), `try/except` sem relançar, espera fixa (`sleep`), `AsyncClient` em `with` comum, `app.test_client()` do Flask, status de sucesso divergente do declarado na rota. Regras próprias de suíte existente: rota chamada que não existe no projeto (`unknown-route`, teste desatualizado), teste pulado (`skip`/`skipif`/`xfail`) e arquivo com nome de teste sem nenhum teste. Contam como verificação: `assert`, `pytest.raises`, `self.assert…`, `mock.assert_…` e helpers `check_`/`verify_`/`expect`/`validate_`. Chamada com URL absoluta é serviço externo (ex.: mock com `respx`) e não entra no cruzamento com as rotas.
- **Cruzamento testes × unidades** (extração por AST da Fase 5, no escopo `paths`; os testes são sempre os do projeto inteiro): **rota chamada por teste** (algum teste faz a requisição, casando método e caminho com o prefixo do router), **só mencionada** (o nome aparece num arquivo de teste, o que não prova verificação) e **sem nenhuma referência**.
- **Saída:** `test_audit` no registro (resumo, problemas por teste, listas completas) e constatações já verificadas, com `source: "regra"`, a prova sendo a própria linha do arquivo. Elas são agregadas por regra e arquivo, os scripts sem teste juntos e "sem referência" limitado aos 10 arquivos mais relevantes (rotas primeiro), para não afogar a síntese. A entrada da síntese e "Limites desta análise" recebem a linha-resumo da auditoria; o relatório ganha a seção "Auditoria da suíte de testes (regras, sem modelo)".
- **Validação real (`collector-core-primary`):** só as regras, no projeto inteiro: 92 testes em 25 arquivos; 5 arquivos `test_*.py` na raiz sem nenhum teste (scripts soltos); 3 testes só com verificações fracas (`assert mock.called`, `assert isinstance(limit, int)`, conferidos no código); 86 de 100 rotas sem nenhuma referência nos testes (só as 5 do SICONFI são chamadas). O primeiro rascunho acusava como rota inexistente um teste que simula a API externa do Portal da Transparência, o que motivou a regra da URL absoluta. Análise completa `PA-43750bcd915c` (escopo de 4 arquivos, 19,8 min): 40 constatações, 87,5% verificadas, 4 da auditoria; síntese com 0 avisos, e a seção "Testes" passou de "nenhum teste lido" a 4 itens corretos (verificações fracas, scripts sem teste, `POST /login` e `GET /me` sem teste). Primeira vez que o 4B usou "a confirmar". Variação entre rodadas: desta vez a leitura não registrou o token nos cabeçalhos do `auth.py`, que as duas rodadas anteriores tinham registrado (assunto para a calibração da etapa 4).
- **Limites e suporte multi-linguagem:** `suite_audit.py` audita também **Java** (`.java`), **C#** (`.cs`), **JavaScript/TypeScript** (`.js`, `.jsx`, `.ts`, `.tsx`), **Elixir** (`.ex`, `.exs`) e **Ruby** (`.rb`) para regras `skipped`, `no-assertion`, `sleep`, `swallowed-exception` e arquivos de teste vazios. O `TestDesigner` também extrai unidades de Go e das demais stacks por padrões; no `suite_audit`, o cruzamento detalhado com rotas permanece exclusivo para Python e referências não equivalem a cobertura de linhas.

### 11.5 Ajustes menores observados (não bloqueiam)

- Normalizar barras invertidas na conferência (F-031: o modelo copiou `\.` onde o arquivo tem `\\.`).
- Classificação: `GOLD_PATH` (variável de caminho) saiu como `dependencia`; avaliar exemplos no prompt.
- O inventário não detecta FastAPI por nome de arquivo; a síntese deve se apoiar nas constatações do modelo.

## 12. Referência de API, Configuração e Operação Local

### 12.1 Inicialização local

```bash
cd ~/qa_orchestrator
source .venv/bin/activate
pip install -r requirements.txt     # ou requirements.lock
cp .env.example .env                # ajuste REPOSITORY_ALLOWED_ROOTS e APPROVAL_TOKEN
ollama pull qwen3:4b-instruct
python -m app.main                  # usa API_HOST e API_PORT do .env (padrão 127.0.0.1:8000)
# ou em desenvolvimento:
uvicorn app.main:app --host 127.0.0.1 --port 8002 --reload
pytest --collect-only -q            # confirma a coleta da suíte (306 testes)
```

Em outro terminal, com o mesmo `.venv` ativado, inicie a CLI/TUI:

```bash
python -m app.cli --base-url http://127.0.0.1:8000 --token "$APPROVAL_TOKEN"
# se a API estiver em 8002:
python -m app.cli --base-url http://127.0.0.1:8002 --token "$APPROVAL_TOKEN"
```

> **Observação sobre portas:** `8000` é o padrão de `API_PORT`; use `8002` apenas quando a porta padrão estiver ocupada.

### 12.2 Variáveis de ambiente (`app/core/config.py` e `.env.example`)

| Variável | Padrão em `config.py` | Observação |
|---|---|---|
| `APP_NAME` / `APP_VERSION` | `QA Agent Ecosystem` / `0.1.0` | Metadados da API |
| `LLM_PROVIDER` | `ollama` | Provedor de modelo; por enquanto só `ollama` (valor inválido impede a API de iniciar) |
| `LLM_MAX_CONCURRENCY` | `1` | Chamadas simultâneas ao modelo; as excedentes esperam na fila |
| `LLM_PROFILE` | `auto` | Perfil por modelo: `auto` (pelo tamanho informado pelo Ollama), `pequeno`, `medio` ou `grande` (Seção 12.5) |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Endereço local do Ollama |
| `OLLAMA_MODEL` | `qwen3:8b` | Modelo padrão (`qwen3:4b-instruct` como opção leve) |
| `OLLAMA_TEMPERATURE` | `0.1` | Temperatura de amostragem (`0.0`–`2.0`); baixa para reduzir variações e alucinações |
| `OLLAMA_TIMEOUT_SECONDS` | `240.0` (`.env.example`: `600`) | Recomendado `600` em CPU |
| `OLLAMA_HEALTH_TIMEOUT_SECONDS` | `5.0` | Timeout de `/api/tags` |
| `OLLAMA_THINK` | `false` | Desativa raciocínio exposto |
| `OLLAMA_MAX_OUTPUT_TOKENS` | `1200` | Limite padrão de saída |
| `API_HOST` / `API_PORT` | `127.0.0.1` / `8000` | Aplicados por `python -m app.main` |
| `REPOSITORY_ALLOWED_ROOTS` | `""` (negado por padrão) | Raízes separadas por `:` |
| `AUDIT_DB_PATH` | `data/qa_orchestrator.db` | Banco SQLite |
| `APPROVAL_TOKEN` | `""` (desabilitado / `503`) | Exigido em `X-Approval-Token` |
| `APPROVAL_TTL_SECONDS` | `900` | Validade de uma aprovação |
| `EXECUTION_TIMEOUT_SECONDS` | `300.0` | Timeout de parede da execução |
| `EXECUTION_MAX_OUTPUT_BYTES` | `64000` | Limite por fluxo (stdout/stderr) |
| `EXECUTION_MAX_MEMORY_MB` | `1024` | `RLIMIT_AS` |
| `EXECUTION_MAX_CPU_SECONDS` | `300` | `RLIMIT_CPU` |
| `EXECUTION_MAX_FILE_SIZE_MB` | `50` | `RLIMIT_FSIZE` |
| `EXECUTION_MAX_CONCURRENCY` | `1` | Excedente retorna `429` |
| `EXECUTION_SANDBOX_MODE` | `local` | Sandbox: `local` (cópia temporária + `setrlimit`), `podman` (container por runtime) ou `auto` |
| `EXECUTION_PODMAN_CACHE_DIR` | `data/podman_cache` | Diretório persistente no host para caches de dependências por stack |
| `EXECUTION_PODMAN_PREPARE_DEPS` | `true` | Prepara dependências em cache no Podman quando o marcador do manifesto não existe |
| `EXECUTION_PODMAN_NETWORK_ON_PREP` | `true` | Permite rede apenas na etapa de preparo de dependências (testes rodam sempre com `--network=none`) |
| `EXECUTION_PODMAN_PREP_TIMEOUT_SECONDS` | `600.0` | Timeout da etapa de preparo de dependências no Podman |

### 12.3 Mapa completo de endpoints (46 rotas)

| Área | Método e caminho | Notas / códigos principais |
|---|---|---|
| Sistema | `GET /`, `GET /health`, `GET /metrics` | Swagger em `/docs`; `/health` informa `llm_provider`, `llm_model`, `llm_remote` e `llm` (mantém `ollama` e `model` por compatibilidade) |
| QA Analyst | `POST /agents/qa-analyst/run` | `structured_analysis`, `request_id`, `X-Request-ID` |
| Repositórios | `POST /repositories/inspect`, `POST /repositories/analyze` | `400` leitura, `403` allowlist, `503` Ollama, `502` modelo |
| Execuções | `GET /executions/policy` | Comandos e limites |
| Execuções | `POST /executions/requests`, `GET /executions/requests`, `GET /executions/requests/{id}` | `400` ferramenta ausente, `403` política/allowlist |
| Execuções | `POST /executions/requests/{id}/approve`, `.../reject`, `.../run` | `approve`/`reject`: `X-Approval-Token` (`403`/`503`); `run`: `409`/`429` |
| Evidências | `GET /evidences/{id}`, `POST /executions/analyze` | `EV-…` + `execution_facts` + citações |
| Sessões QA | `POST /qa-runs`, `GET /qa-runs`, `GET /qa-runs/{id}`, `POST /qa-runs/{id}/advance`, `GET /qa-runs/{id}/report` | Aceita `security_scan_id`, `verifications`, `include_*_analysis`, `include_bug_investigation` |
| Test Designer | `POST /test-designs`, `GET /test-designs`, `GET /test-designs/{id}`, `GET /test-designs/{id}/export?format=markdown\|json` | `generate: false`, `discover_units`, `paths`, `max_units`, `mode: "batch"\|"per_type"`; com `discover_units: true`, o modelo seleciona unidades e o filtro determinístico confirma os símbolos |
| Automação | `POST /automation-proposals`, `GET /automation-proposals`, `GET /automation-proposals/{id}`, `GET /automation-proposals/{id}/diff`, `POST /automation-proposals/{id}/validate-sandbox`, `POST /automation-proposals/{id}/apply` | `framework: "pytest"\|"playwright"`, `validate-sandbox` testa no sandbox; `apply` exige `X-Approval-Token` |
| Investigação | `POST /bug-investigations`, `GET /bug-investigations`, `GET /bug-investigations/{id}`, `GET /bug-investigations/{id}/report` | `422` sem campo de relato; `BI-…` |
| Segurança | `POST /security-scans`, `GET /security-scans`, `GET /security-scans/{id}`, `GET /security-scans/{id}/report`, `POST /security-scans/{id}/findings/{fid}/dismiss` | `triage`, `max_triage`, `generate_cases`; `dismiss` exige token |
| Revisão | `POST /reviews`, `GET /reviews`, `GET /reviews/{id}`, `GET /reviews/{id}/report`, `GET /reviews/{id}/diff` | `target_id` (`AP-`/`TD-`/`BI-`/`SS-`), `use_model`, `suggest_fixes` |
| Análise do projeto | `POST /project-analyses`, `POST /project-analyses/{id}/synthesis`, `GET /project-analyses`, `GET /project-analyses/{id}`, `GET /project-analyses/{id}/report` | `paths` (escopo relativo à raiz; vazio = projeto inteiro), `max_chunks` (1–300, padrão 12), `synthesize` (padrão `true`), `audit_tests` (padrão `true`) |
| Jobs assíncronos | `GET /jobs`, `GET /jobs/{id}`, `GET /jobs/{id}/events`, `POST /jobs/{id}/cancel` | SSE em `/events` com heartbeat a cada 15s para evitar timeouts durante períodos sem progresso; `?async=true` nos `POST` pesados retorna `202 Accepted` com `Location: /jobs/{id}` |

### 12.4 Exemplos rápidos de uso (`curl`)

```bash
# QA Analyst
curl -X POST http://127.0.0.1:8002/agents/qa-analyst/run -H "Content-Type: application/json" \
  -d '{"project_name":"Sistema","objective":"Riscos","project_context":"Login e cadastro."}'

# Inspeção e análise de repositório
curl -X POST http://127.0.0.1:8002/repositories/analyze -H "Content-Type: application/json" \
  -d '{"repository_path":"/home/esquilage/qa_orchestrator","project_name":"QA","objective":"Riscos","include_content":true}'

# Sessão de QA (com security_scan_id opcional) e aprovação humana
curl -X POST http://127.0.0.1:8002/qa-runs -H "Content-Type: application/json" \
  -d '{"repository_path":"/home/esquilage/qa_orchestrator","project_name":"QA","objective":"Avaliar","requested_by":"voce"}'
curl -X POST http://127.0.0.1:8002/executions/requests/EXR-…/approve \
  -H "X-Approval-Token: $APPROVAL_TOKEN" -H "Content-Type: application/json" -d '{"decided_by":"voce"}'
curl -X POST http://127.0.0.1:8002/qa-runs/RUN-…/advance
curl http://127.0.0.1:8002/qa-runs/RUN-…/report

# Test Designer e Automation Engineer -> diff
curl -X POST http://127.0.0.1:8002/test-designs -H "Content-Type: application/json" \
  -d '{"repository_path":"/home/esquilage/qa_orchestrator","requested_by":"voce","paths":["app/core/metrics.py"],"max_units":3,"discover_units":true,"mode":"per_type"}'
curl -X POST http://127.0.0.1:8002/automation-proposals -H "Content-Type: application/json" \
  -d '{"design_id":"TD-…","case_ids":["TC-005"],"requested_by":"voce"}'
curl -s http://127.0.0.1:8002/automation-proposals/AP-…/diff > /tmp/proposta.diff
git apply --check /tmp/proposta.diff && git apply /tmp/proposta.diff

# Bug Investigator, Security Tester e QA Reviewer
curl -X POST http://127.0.0.1:8002/bug-investigations -H "Content-Type: application/json" \
  -d '{"repository_path":"/caminho/do/repo","requested_by":"voce","description":"POST /api/x retorna 500"}'
curl -X POST http://127.0.0.1:8002/security-scans -H "Content-Type: application/json" \
  -d '{"repository_path":"/caminho/do/repo","requested_by":"voce","triage":false}'
curl -X POST http://127.0.0.1:8002/reviews -H "Content-Type: application/json" \
  -d '{"target_id":"AP-…","requested_by":"voce"}'
```

---

### 12.5 Perfis por modelo (`LLM_PROFILE`, etapa 3, 23/12/2026)

Os limites de cada agente continuam no próprio agente, calibrados para o `qwen3:4b-instruct` em CPU. O perfil só **multiplica** esses valores, então o perfil `pequeno` reproduz exatamente o comportamento anterior (fatores 1 e sem `num_ctx`).

| Perfil | Quando (auto) | `num_ctx` | Entrada | Saída | Lotes | Timeout | Constatações por pedaço |
|---|---|---|---|---|---|---|---|
| `pequeno` | até 7B ou tamanho desconhecido | padrão do servidor | ×1 | ×1 | ×1 | ×1 | 6 |
| `medio` | 7B a 13B | 8.192 | ×2 | ×1,5 | ×2 | ×1,5 | 8 |
| `grande` | 13,5B ou mais | 16.384 | ×4 | ×2 | ×3 | ×2 | 10 |

- **Código:** `app/core/llm/profiles.py` (`ModelProfile`, `choose_profile`, `resolve_profile`). A guarda (`GuardedProvider`) resolve o perfil uma vez, na primeira chamada, e aplica o fator de saída a todo `max_output_tokens`. A auditoria `llm_call` registra o teto escalado e o original (`base_max_output_tokens`). O `OllamaProvider` envia `options.num_ctx`, sem o qual o Ollama cortaria a entrada em silêncio, e escala o timeout.
- **Escolha automática:** `/api/show` do Ollama (tamanho em parâmetros e contexto máximo do modelo). O perfil desce um nível enquanto o contexto máximo do modelo não comportar o `num_ctx`. Se o Ollama não responder, usa `pequeno` e tenta de novo depois de 60 s. `LLM_PROFILE=pequeno|medio|grande` fixa o perfil (útil para testar um modelo pequeno com mais contexto). Os testes fixam `pequeno` no `conftest.py`.
- **O que escala por entrada:** pedaços do Project Analyst (`chunk_limits_for`) e a entrada da síntese (`synthesis_limits_for`); trechos de código do desenho de testes; contexto de classe e de testes do Automation Engineer; descrição, saída, logs, trechos e linhas do Bug Investigator; código, relatório e achados enviados ao QA Reviewer; linhas por função na revisão. **Por lote:** unidades por lote no desenho de testes, achados por lote na triagem de segurança e número de trechos na investigação. **Por saída:** as 15 chamadas, via guarda.
- **Rastreabilidade:** `/health` traz `llm_profile` (fatores, origem, motivo e capacidade lida); o campo `llm` de todo registro e evento ganha `profile`; `options.profile` nas análises do projeto.
- **Validação real:** com `LLM_PROFILE=auto`, o `qwen3:4b-instruct` é identificado como 4B (contexto máximo de 262.144 tokens) → `pequeno`. Forçando `medio`, o Ollama recarregou o modelo com contexto de 8.192 tokens (3,9 GB) e respondeu normalmente. Trocar de perfil recarrega o modelo no Ollama na primeira chamada.
- **Pendente (etapa 4):** os fatores de `medio` e `grande` são estimativas proporcionais ao contexto e precisam ser calibrados com modelos de 7–8B e 14B. A amostra do `/repositories/analyze` (18 KB) e os limites do QA Analyst ainda não escalam.

## 13. Histórico de Commits, Evolução e Reconciliação

### 13.1 Histórico completo de commits do Git

| # | Hash | Data/hora (`-0300`) | Autor | Resumo | Volume |
|---|---|---|---|---|---|
| 1 | `0de90e4` | `2026-12-15 20:04:27` | Lucas | **Versão inicial do QA Agent Ecosystem (fases 1 a 6)**: API FastAPI, `QAAnalyst`, `RepositoryInspector`, execução controlada com aprovação e SQLite, orquestrador/Quality Gate (`qg-1`), `TestDesigner`, `AutomationEngineer`, docs `01`–`12`, `qa-agent-ecosystem-context.md` e 123 testes (incluindo `test_ap_b7032ef059c7.py`). | 72 arqs, +10.057 |
| 2 | `1965081` | `2026-12-16 09:58:28` | Lucas | **Ajustes da demonstração com repositório externo**: conteúdo padrão 18 KB em `/repositories/analyze`; prefixos `APIRouter`/`include_router`; deps declaradas, conferência de imports do projeto, nomes indefinidos, imports óbvios, padrão de testes no prompt e `with TestClient(app)`; falha de validação isola o caso; decisão de não executar testes do projeto. *(142 testes)* | 11 arqs, +828 / -13 |
| 3 | `6c4f2a0` | `2026-12-16 10:45:33` | Lucas | **Fase 7: Bug Investigator**: `/bug-investigations`, localização (traceback/caminho:linha/símbolo/rota), `git log` protegido, relatório em 7 seções, checagem de citações e `docs/13-fase-7.md`. *(156 testes)* | 15 arqs, +1.151 / -5 |
| 4 | `d90223f` | `2026-12-18 18:14:29` | Lucas | **Fase 7b: Security Tester**: regras AST/rotas/CORS/upload/deps, triagem local, casos fixos em `TD-…`, Quality Gate `qg-2` com descarte humano, correção de redação em atribuições anotadas e `docs/14-fase-7b.md`. *(172 testes)* | 23 arqs, +2.193 / -18 |
| 5 | `b90189b` | `2026-12-18 18:14:34` | Lucas | **README: contagem de testes atualizada**. | 1 arq, +1 / -1 |
| 6 | `cbbe493` | `2026-12-18 18:25:52` | Lucas | **Corrige exportação de desenhos de segurança (campo `status` ausente)** em `app/security/service.py`, `app/test_design/export.py` e `tests/test_security_scans.py`. | 3 arqs, +9 / -2 |
| 7 | `7657e20` | `2026-12-18 20:55:42` | Lucas | **Fase 8, etapa 1: QA Reviewer de testes gerados**: `/reviews` para `AP-…`, regras determinísticas (incl. `declared-status-mismatch`), extração de `TestGenerator`, correção aceita só se reduzir problemas e `docs/15-fase-8.md`. *(193 testes)* | 17 arqs, +1.415 / -27 |
| 8 | `ca4bd51` | `2026-12-18 21:29:18` | Lucas | **Fase 8, etapa 2: QA Reviewer de casos de teste**: revisão de `TD-…`, `contradicts-code`, `missing-precondition` (incl. 2 registros em conflito de atualização), `unverifiable-expected`, novo `TD-…` e `review_warnings` no Automation Engineer; status restrito a 200–599 sem IDs. *(205 testes)* | 12 arqs, +628 / -20 |
| 9 | `372a2cc` | `2026-12-18 22:29:23` | Lucas | **Fase 8, etapa 3: QA Reviewer de relatórios (BI e SS)**: checagem de citações/evidências/nomes, `secret-leak` com redação automática, `invented-fix` (projeto/venv/stdlib), segunda opinião sobre triagem, redação na entrada e limpeza na saída. *(219 testes)* | 10 arqs, +1.202 / -15 |
| 10 | `2c36173` | `2026-12-18 22:55:00` | Lucas | **QA Reviewer: provas obrigatórias, regra de identificador SQL e contexto do modelo**: `invented-fix` para parâmetro de driver em identificador SQL, marcador descritivo de segredo, função inteira sem corte na segunda opinião, prova literal obrigatória e achado sempre redigido. *(227 testes)* | 7 arqs, +226 / -19 |
| 11 | `a4fc09b` | `2026-12-19` | Lucas | **Documentação consolidada e plano de adaptação de modelos**: 16 documentos de `docs/` compilados em `DOCUMENTACAO-COMPLETA.md`; `PLANO-MULTI-PROVIDER-LLM.md` com as lacunas da revisão; decisões de ordem (modelo local primeiro, adaptação local antes da Fase 9). *(227 testes)* | branch `adaptacao-modelos-locais` |
| 12 | `e18c79a` | `2026-12-19` | Lucas | **Adaptação a modelos locais, etapa 1**: `app/core/llm/` (`LLMProvider`, `LLMError`, `factory`, `OllamaProvider`), `/no_think` só no provedor (família Qwen3), `LLM_PROVIDER` e `LLM_MAX_CONCURRENCY`; remove `app/core/ollama.py`. Validado com o Ollama real (fila de chamadas confirmada). *(234 testes)* | branch `adaptacao-modelos-locais` |
| 13 | `09e9857` | `2026-12-19` | Lucas | **Documentação**: devolve a pendência da auditoria da suíte de testes existente e registra o histórico da etapa 1. | branch `adaptacao-modelos-locais` |
| 14 | `a5e6253` | `2026-12-19` | Lucas | **Roteiro**: ordem etapa 2 → etapa 3 → agente de análise do projeto → etapa 4 → Fase 9; o modelo detecta e o sistema confere a prova. | branch `adaptacao-etapa-2` |
| 15 | `d49150f` | `2026-12-19` | Lucas | **Adaptação a modelos locais, etapa 2**: `GuardedProvider` (redação no envio de PEM/`sk-`/GitHub/AWS/Slack e evento `llm_call` por chamada), `app/core/redaction.py`, redação completa do texto livre do QA Analyst, `/health` com provedor e campo `llm` nos registros. Validado com o Ollama real no `eclipsee_backend` (`TD-94d3ee203b83`, `AP-dd97cb6e4225`, `TD-cf4a728cc715`). *(240 testes)* | branch `adaptacao-etapa-2` |
| 16 | `42932f2` | `2026-12-19` | Lucas | **Documentação**: histórico dos commits da etapa 2. | branch `adaptacao-etapa-2` |
| 17 | `10fb3e9` | `2026-12-19` | Lucas | **Imports de `unittest.mock` e `request_id` em todos os eventos**: validador completa `patch`/`MagicMock`/`AsyncMock` e afins; `RequestIdMiddleware` liga cada `llm_call` à requisição (`X-Request-ID` em todas as rotas). *(244 testes)* | branch `adaptacao-etapa-2` |
| 18 | `e4dd4e0` | `2026-12-19` | Lucas | **Documentação**: histórico dos ajustes pós-etapa 2. Branch `adaptacao-etapa-2` incorporado à `main` (fast-forward). | `main` |
| 19 | `96eccf5` | `2026-12-19` | Lucas | **Inventário respeita `.gitignore` e ignora repositórios aninhados** (`git ls-files`, `file_listing`). *(247 testes)* | `main` |
| 20 | `772c755` | `2026-12-19` | Lucas | **Project Analyst, incremento 1**: `/project-analyses`, pedaços, detecção tipada, conferência da prova, cobertura e relatório; validado em `PA-e9e888ba4009` e `PA-87fb5c92a936`. *(258 testes)* | `main` |
| 21 | `64402be` | `2026-12-19` | Lucas | **Documentação**: passagem de trabalho (Seção 1.5) e especificação do incremento 2. | `main` |
| 22 | `5001155` | `2026-12-21` | Lucas | **Project Analyst, incremento 2 (síntese final)**: `synthesis.py` (entrada compacta, dois níveis, `SynthesisLimits`), conferência de citações `F-…`, nomes sem base, `synthesize` e `POST /project-analyses/{id}/synthesis`. *(263 testes)* | `main` |
| 23 | `533ad50` | `2026-12-23` | Lucas | **Síntese: rastreabilidade**: prompt pede citação frase a frase e "Testes" só com constatações de teste; a entrada informa quantos arquivos de teste foram lidos; novos avisos `uncited_sentences` e `tests_citing_other_kinds` (não invalidam). Validado em `PA-87fb5c92a936`: "Testes" corrigida, mas o 4B segue juntando citações no fim do parágrafo (motiva a síntese estruturada). *(265 testes)* | `main` |
| 24 | `44518b2` | `2026-12-23` | Lucas | **Síntese estruturada (padrão)**: itens com frase e citações restritas aos IDs verificados por JSON Schema; o sistema monta o texto e escreve "Limites" e as seções sem constatações; riscos ordenados e repetidos descartados; `SynthesisLimits.structured` alterna com o texto livre. Validado em `PA-87fb5c92a936`: 0 avisos, 0 frases sem citação, 5,7 min. Incremento 2 concluído. *(267 testes)* | `main` |
| 25 | `7c73258` | `2026-12-23` | Lucas | **Project Analyst, incremento 3 — auditoria da suíte de testes existente**: `suite_audit.py` (regras do QA Reviewer em testes existentes, rota inexistente, testes pulados, arquivos sem teste; cruzamento testes × unidades), constatações `source: "regra"`, `audit_tests` no `POST /project-analyses`, seção no relatório e na síntese. Validado em `PA-43750bcd915c`. *(268 testes)* | `main` |
| 26 | `67d6720` | `2026-12-23` | Lucas | **Adaptação a modelos locais, etapa 3: perfis por modelo**: `profiles.py` (`pequeno`, `medio`, `grande`), `LLM_PROFILE=auto` pelo `/api/show` do Ollama, fator de saída na guarda, `num_ctx` e timeout no Ollama, limites de entrada e de lote escalados nos agentes; `pequeno` reproduz os valores anteriores. `/health` com `llm_profile`. *(277 testes)* | `main` |
| 27 | `0990039` | `2026-12-23` | Lucas | **Fase 9 — LangGraph, `.venv` alvo, Bug Investigator integrado e auditoria multi-linguagem**: corrige `StateGraph(QAOrchestrationState)` + `ainvoke` em `graph.py`/`orchestrator.py`; `CommandExecutionPolicy` prefere `.venv`/`venv` do repositório alvo; `_step_evaluating_gate` aciona `BugInvestigator` automaticamente em `FAIL` enviando `stdout`/`stderr` (`include_bug_investigation`, coluna `bug_investigation` em `qa_runs`); remove limite padrão de 200 arquivos no `RepositoryInspector`; amplia `suite_audit.py` e `_looks_like_test` para Java, C#, JS/TS, Elixir e Ruby. *(283 testes)* | `main` |
| 28 | `32fec3f` | `2026-12-26` | Lucas | **Documentação**: alinha `DOCUMENTACAO-COMPLETA.md` e `PLANO-MULTI-PROVIDER-LLM.md` ao estado pós-Fase 9. | `main` |
| 29 | `4f1ec67` | `2026-12-26` | Lucas | **Documentação**: adiciona seção de **Pontos a melhorar** no `README.md`. | `main` |
| 30 | `76efb42` | `2026-12-29` | Lucas | **Padrão `qwen3:8b`, temperatura baixa, pré-filtragem de logs, sandbox isolado por linguagem e revisão documental**: define `qwen3:8b` e `OLLAMA_TEMPERATURE=0.1`; `collector.py` prioriza falhas/tracebacks sobre warnings antes de truncar; `CommandExecutor` executa em cópia isolada (`sandbox_work`) com caches por stack (`sandbox_isolated` em `evidences`); reorganiza Fases 10 (UI Web + jobs) e 11 (memória/integrações) e alinha `README.md` e `DOCUMENTACAO-COMPLETA.md`. *(286 testes)* | `main` |
| 31 | `15e88d6` | `2026-12-29` | Lucas | **Detector de runtime Podman, validação de diffs no sandbox e aplicação controlada**: `runtime.py`, `EXECUTION_SANDBOX_MODE`, `apply.py` e endpoints `validate-sandbox` / `apply`. *(289 testes)* | `main` |
| 32 | `b214492` | `2026-12-29` | Lucas | **Documentação**: atualiza Roadmap e Pontos a melhorar no `README.md`. | `main` |
| 33 | `77a2ac7` | `2026-12-29` | Lucas | **Preparo automático de dependências em cache no Podman para todas as stacks**: `compute_manifest_hash`, caches persistentes por stack (`/cache/m2`, `/cache/gradle`, `/cache/pip` + `/cache/venv`, `/cache/npm` + `/cache/node_modules`, `/cache/gomod`/`/cache/gocache`, `/cache/bundle`, `/cache/mix`/`/cache/hex`/`/cache/deps`, `/cache/nuget`), etapa de preparo com rede opcional e execução offline (`--network=none`), `sandbox_deps` em `evidences`, novas variáveis `EXECUTION_PODMAN_*` e remoção de symlinks do host no modo Podman. *(293 testes)* | `main` |
| 34 | `8c1bcac` | `2026-12-29` | Lucas | **Fase 10 (base): jobs assíncronos com SQLite, progresso e SSE**: `JobStore`, `JobManager` (`app/core/jobs.py`), recuperação de jobs órfãos no `lifespan`, endpoints `GET /jobs`, `GET /jobs/{id}`, `GET /jobs/{id}/events` (SSE), `POST /jobs/{id}/cancel`, `?async=true` (`202 Accepted`) em `/qa-runs`, `/qa-runs/{id}/advance`, `/project-analyses`, `/bug-investigations`, `/security-scans`, `/test-designs`, `/automation-proposals`, `/validate-sandbox` e `/reviews`, e callbacks `on_progress` no `QAOrchestrator` e `ProjectAnalyst`. *(298 testes)* | `main` |
| 35 | _este commit_ | `2026-12-29` | Lucas | **Fase 10: CLI com TUI (`Textual`)**: `app/cli/` (`client.py`, `tui.py`, `main.py`, `__main__.py`), subcomandos `tui`/`status`/`jobs`/`runs`, 5 abas (Painel, Sessões QA, Aprovações, Jobs com SSE ao vivo, Relatórios `PA-*`/`BI-*`/`SS-*`/`AP-*` com `validate-sandbox` e `apply`), dica/botão de `ProjectAnalyst` em `INCONCLUSIVE` e dependência `textual` em `requirements.txt`. *(306 testes coletados)* | `main` |
| 36 | _este commit_ | `2026-12-29` | Lucas | **Test Designer multi-linguagem e descoberta híbrida**: extração de unidades em Python, Java, C#, JavaScript/TypeScript, Go, Elixir e Ruby; `discover_units` solicita seleção semântica ao modelo e confirma arquivo, símbolo e linhas com filtro determinístico; fallback para baseline, testes e documentação atualizados. *(309 testes coletados)* | `main` |

### 13.2 Marcos cronológicos pré-commit inicial (conforme `docs/08-changelog.md`)

Como as Fases 1 a 6 entraram juntas no commit `0de90e4` (`2026-12-15`), o detalhamento interno de sua evolução está preservado em `08-changelog.md` (todos datados em `2026-12-15`):
- **Fase 1 (6 testes):** API FastAPI, cliente Ollama, `QAAnalyst`, `qwen3:4b-instruct`, `/no_think`, Pydantic estruturado, auditoria, `/metrics`, `requirements.lock`.
- **Fase 2 (8 → 11 → 14 testes):** `RepositoryInspector`, allowlist, exclusão/redação, metadados Git sem subprocessos, `/repositories/analyze`, lotes com consolidação (1.200 tokens padrão / blocos de 800).
- **Revisão documental e hardening (30 testes):** redação ampliada (prefixos, JSON/YAML, URLs, PEM, tokens), novos arquivos sensíveis, `400`/`503` em `/repositories/analyze`, `API_HOST`/`API_PORT` via `python -m app.main`.
- **Fase 3 (58 testes):** política de comandos, `AuditStore` SQLite, `ApprovalService` com `APPROVAL_TOKEN`, `CommandExecutor`, `evidences`, `/executions/analyze` com `execution_facts`.
- **Fase 4 (82 → 83 testes):** `QARunStore`, `VerificationPlanner`, `QualityGateEvaluator` (`qg-1`), `QAOrchestrator`, `/qa-runs`, limite de contexto 600 → 1.200 tokens e `skipped_breakdown`.
- **Fase 5 (96 → 99 → 102 testes):** extração AST, JSON Schema, renomeação `case_designs.py`/`case_designer.py`, `testpaths = tests`, limite 2.000 tokens, aproveitamento parcial e modo `per_type`.
- **Fase 6 (122 → 123 testes):** `AutomationEngineer`, validação AST, diff `git apply`, `__init__` da classe, modelo Playwright, aplicação `AP-b7032ef059c7` e remoção da regra específica de login no `QAAnalyst`.

### 13.3 Reconciliação e divergências encontradas (registro da compilação de 19/12/2026)

Ao cruzar os 16 arquivos de `docs/` com o histórico Git e o código atual, foram identificadas e reconciliadas neste documento as seguintes divergências:

1. **`docs/01-estado-atual.md` desatualizado:** registra apenas até a **Fase 6** e **123 testes**, sem listar Bug Investigator (7a), Security Tester (7b), QA Reviewer (8) nem `qg-2`. → *Reconciliado com Fases 1–8 e 227 testes.*
2. **`docs/02-arquitetura.md` incompleto:** inclui `app/investigation/` (Fase 7a), mas não lista `app/security/` (Fase 7b), `app/review/` (Fase 8), `app/api/security_scans.py`, `app/api/reviews.py` nem `SecurityScanStore`/`ReviewStore`. → *Reconciliado na Seção 2.*
3. **`docs/05-governanca-e-seguranca.md` parcialmente defasado:** ainda descrevia algumas regras (como privilege/envio de código/citações) referenciando apenas `QAAnalyst` e Fase 5, sem mencionar descarte por token da Fase 7b, correção de atribuições anotadas, `git log` endurecido da Fase 7a nem a redação/limpeza de segunda camada da Fase 8. → *Reconciliado na Seção 3.*
4. **Datas dos commits vs. textos de `08-changelog.md` e `15-fase-8.md`:** os commits `ca4bd51`, `372a2cc` e `2c36173` têm horário local `2026-12-18` (21:29, 22:29 e 22:55 `-0300`, equivalentes à madrugada de `2026-12-19` em UTC), enquanto o changelog/doc registram `2026-12-19`. O mesmo ocorre com `1965081` (`2026-12-16 09:58 -0300` vs. entrada `2026-12-15` no changelog). → *Ambas as referências preservadas com timestamps reais do Git.*
5. **Commit `cbbe493` ausente nos `.md` individuais:** a correção do campo `status` na exportação de desenhos de segurança não constava em `docs/08-changelog.md` nem em `docs/14-fase-7b.md`. → *Incluída nas Seções 9.2 e 12.1.*
6. **`README.md` na raiz (fora de `docs/`):** o cabeçalho na linha 11 dizia "Fases 1 a 7 concluídas", embora a própria tabela e o roadmap já marcassem a Fase 8 como concluída. → *Atualizado para Fases 1 a 8 e links apontando para `docs/DOCUMENTACAO-COMPLETA.md` (assim como o aviso no topo de `qa-agent-ecosystem-context.md`). Os 16 arquivos `.md` anteriores de `docs/` foram removidos, permanecendo preservados no histórico Git.*

### 13.4 Como manter este documento

- **Nova fase ou etapa:** ganha seção própria antes da referência (hoje Seção 12; ex.: Fase 9 → nova Seção 12; a referência e o histórico são renumerados). Cada seção de fase traz objetivo, fora do escopo, fluxo, regras e validações reais.
- **Changelog:** a cada commit relevante, acrescentar uma linha na tabela da Seção 13.1 (hash, data, resumo e contagem de testes). Não reescrever linhas antigas.
- **Estado atual:** atualizar as Seções 1.3 e 1.4, a tabela de regras (3.1) e o roteiro (4.4) no mesmo commit que muda o comportamento.
- **Planos ainda não implementados:** ficam em arquivo próprio nesta pasta (`PLANO-*.md`); aqui entram só o resumo e as decisões. Quando o plano for implementado, o conteúdo útil migra para a seção da fase e o arquivo do plano é removido.
- **Referências de configuração e API (Seção 12):** conferir contra `app/core/config.py` e as rotas FastAPI antes de cada atualização.
