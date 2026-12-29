# QA Agent Ecosystem

Ecossistema de agentes de **Quality Assurance** que roda **localmente**:
analisa repositórios, desenha casos de teste, propõe testes automatizados e
executa verificações sob **aprovação humana**. Toda conclusão precisa ser
sustentada por uma evidência rastreável.

Feito com **FastAPI** e **LangGraph**, usando modelos locais via **Ollama**. Por
padrão utiliza o `qwen3:8b` (`OLLAMA_TEMPERATURE=0.1`), podendo ser ajustado
para modelos menores como `qwen3:4b-instruct` em CPU com pouca memória. Nenhum
código sai da sua máquina.

> Status: **Fases 1 a 9 concluídas + jobs assíncronos e CLI/TUI da Fase 10** (incluindo Bug Investigator, Security Tester, QA Reviewer, Project Analyst e orquestração LangGraph), com **309 testes automatizados** coletados.
> Projeto em desenvolvimento ativo.

---

## Por que este projeto

LLMs ajudam em QA, mas também inventam funcionalidades, afirmam ter executado
testes que nunca rodaram e sugerem comandos perigosos. Este projeto parte do
princípio oposto:

- **Nada é executado sem aprovação humana.** Comandos passam por uma
  allowlist, precisam de um token de aprovação de uso único e rodam em um
  processo isolado com limites de tempo, memória e saída.
- **Fato é diferente de hipótese.** O agente classifica cada afirmação como
  fato observado, hipótese, informação ausente ou recomendação. Resultados de
  execução só podem ser citados com um identificador de evidência
  (`EV-…`) gerado pelo sistema.
- **Vereditos são determinísticos.** O Quality Gate (PASS / FAIL /
  INCONCLUSIVE) é calculado por regras, não pelo modelo.
- **Código gerado é proposta, não escrita.** Testes automatizados chegam como
  um diff para você revisar e aplicar com `git apply`.
- **Segredos não vazam.** Arquivos sensíveis são ignorados, credenciais são
  mascaradas e o conteúdo do repositório é tratado como dado não confiável.

## O que ele faz

| Agente / módulo | O que entrega |
|---|---|
| **QA Analyst** | Análise de qualidade de um contexto ou de um repositório inteiro: problemas, riscos, cenários e lacunas |
| **Inspeção de repositório** | Inventário somente leitura, restrito a diretórios autorizados, com redação de segredos |
| **Execução controlada** | Roda comandos de teste aprovados em sandbox isolado por linguagem (cópia temporária do repo + caches isolados + `setrlimit`) e guarda a saída como evidência em SQLite |
| **QA Orchestrator** | Sessão de QA completa em grafo **LangGraph**: inspeção → plano → aprovação → execução (com `.venv` do projeto alvo) → Quality Gate → investigação automática de falhas (`Bug Investigator`) |
| **Project Analyst** | Análise do projeto inteiro ou de um escopo com citações verificadas, síntese estruturada e auditoria determinística de suíte multi-linguagem |
| **Test Designer** | O modelo seleciona unidades reais e um filtro determinístico confirma arquivos, símbolos e linhas antes de gerar casos estruturados (JSON Schema), com cobertura e lacunas; exporta JSON e Markdown |
| **Automation Engineer** | Converte casos escolhidos por você em testes Pytest ou Playwright, com validação estática, entregues como diff |
| **Bug Investigator** | A partir de uma falha relatada (descrição, saída de teste com pré-filtragem de ruído, log), localiza o código, consulta o Git e propõe hipóteses de causa raiz com citações verificadas |
| **QA Reviewer** | Revisa testes gerados, casos, investigações e análises de segurança contra o código (regras + modelo), com veredito por item e versão corrigida |
| **Security Tester** | Análise estática por regras (código, rotas/autenticação, dependências), triagem dos achados pelo modelo, casos de teste de segurança e integração com o Quality Gate |

## Fluxo

```text
repositório ──► inspeção segura ──► QA Analyst ──► plano de verificação
                                                        │
                                          humano aprova │ (token)
                                                        ▼
                         execução isolada ──► evidências EV-… ──► Quality Gate
                                                                      │
                                                                      ▼
                                                              relatório final

código ──► Test Designer ──► casos TC-… ──► humano escolhe ──► Automation Engineer
                                                                      │
                                                                      ▼
                                                      diff ──► git apply (humano)
```

## Começando

**Pré-requisitos:** Python 3.11 ou superior e [Ollama](https://ollama.com).

### Ollama e modelo padrão

No Linux ou macOS, instale o Ollama com o instalador oficial e baixe o modelo
usado por padrão pelo projeto (`qwen3:8b`):

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama pull qwen3:8b
```

Verifique se o serviço está disponível antes de iniciar a API:

```bash
ollama -v
ollama list
```

Em máquinas com pouca memória, use `qwen3:4b-instruct` e configure
`OLLAMA_MODEL=qwen3:4b-instruct` no `.env`.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt     # ou requirements.lock para o ambiente validado
cp .env.example .env                # ajuste REPOSITORY_ALLOWED_ROOTS e APPROVAL_TOKEN
python -m app.main
```

A documentação interativa fica em `http://<API_HOST>:<API_PORT>/docs`.

Em outro terminal, com o mesmo ambiente virtual ativado, inicie a TUI:

```bash
source .venv/bin/activate
python -m app.cli --base-url http://127.0.0.1:8000 --token "$APPROVAL_TOKEN"
```

O comando sem subcomando abre a TUI. Para consultas rápidas em JSON, use:

```bash
python -m app.cli --base-url http://127.0.0.1:8000 status
python -m app.cli --base-url http://127.0.0.1:8000 runs
python -m app.cli --base-url http://127.0.0.1:8000 jobs
```

Na TUI, use `1` para o painel, `2` para sessões, `3` para aprovações, `4`
para jobs com SSE ao vivo e `5` para relatórios. As ações de aprovação e
aplicação de diffs usam o token informado em `--token` ou no campo da aba
**Aprovações**. Pressione `r` para atualizar e `q` para sair.

Se a porta 8000 estiver ocupada, suba a API em outra porta e informe a mesma
URL ao CLI:

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8002 --reload
python -m app.cli --base-url http://127.0.0.1:8002 --token "$APPROVAL_TOKEN"
```

### Imagens do CLI/TUI

Painel principal:

![Painel principal da TUI](docs/images/cli/dashboard.jpeg)

Aprovações humanas:

![Aba de aprovações da TUI](docs/images/cli/approvals.jpeg)

Relatórios e validação de propostas:

![Aba de relatórios da TUI](docs/images/cli/reports.jpeg)

Sessões de QA:

![Aba de sessões da TUI](docs/images/cli/runs.jpeg)

### Exemplo: sessão de QA

```bash
# 1. Inicia a sessão (o repositório precisa estar em REPOSITORY_ALLOWED_ROOTS)
curl -s -X POST http://127.0.0.1:8000/qa-runs \
  -H 'Content-Type: application/json' \
  -d '{"repository_path": "/caminho/do/repo", "project_name": "meu-projeto",
       "objective": "avaliar a qualidade", "requested_by": "voce"}'

# 2. Aprova a execução proposta (passo humano)
curl -s -X POST http://127.0.0.1:8000/executions/requests/<EXR-id>/approve \
  -H "X-Approval-Token: $APPROVAL_TOKEN" -H 'Content-Type: application/json' \
  -d '{"decided_by": "voce"}'

# 3. Avança a sessão e lê o relatório
curl -s -X POST http://127.0.0.1:8000/qa-runs/<RUN-id>/advance
curl -s http://127.0.0.1:8000/qa-runs/<RUN-id>/report
```

Mais exemplos, incluindo Test Designer e Automation Engineer, estão em
[docs/DOCUMENTACAO-COMPLETA.md](docs/DOCUMENTACAO-COMPLETA.md#124-exemplos-rápidos-de-uso-curl).

### CLI com TUI (`Textual`)

```bash
python -m app.cli --base-url http://127.0.0.1:8002 --token "$APPROVAL_TOKEN" # abre a TUI
python -m app.cli --base-url http://127.0.0.1:8002 status    # status rápido em JSON
python -m app.cli --base-url http://127.0.0.1:8002 runs      # lista sessões QA
python -m app.cli --base-url http://127.0.0.1:8002 jobs      # lista jobs assíncronos
```

Atalhos na TUI: `1` Painel · `2` Sessões QA · `3` Aprovações · `4` Jobs (SSE ao vivo) · `5` Relatórios (`PA-*`, `BI-*`, `SS-*`, `AP-*` com validação em sandbox e `apply`) · `r` Atualizar · `q` Sair.

## Endpoints principais

| Área | Endpoints |
|---|---|
| Sistema | `GET /health`, `GET /metrics`, `GET /docs` |
| Análise | `POST /agents/qa-analyst/run`, `POST /repositories/inspect`, `POST /repositories/analyze`, `POST /project-analyses`, `GET /project-analyses/{id}/report` |
| Execução | `POST /executions/requests`, `…/{id}/approve\|reject\|run`, `GET /evidences/{id}` |
| Sessões de QA | `POST /qa-runs`, `POST /qa-runs/{id}/advance`, `GET /qa-runs/{id}/report` |
| Casos de teste | `POST /test-designs`, `GET /test-designs/{id}/export?format=markdown\|json` |
| Automação | `POST /automation-proposals`, `GET /automation-proposals/{id}/diff`, `POST /automation-proposals/{id}/validate-sandbox`, `POST /automation-proposals/{id}/apply` |
| Investigação | `POST /bug-investigations`, `GET /bug-investigations/{id}/report` |
| Revisão | `POST /reviews`, `GET /reviews/{id}/report`, `GET /reviews/{id}/diff` |
| Segurança | `POST /security-scans`, `GET /security-scans/{id}/report`, `POST /security-scans/{id}/findings/{fid}/dismiss` |
| Jobs assíncronos | `GET /jobs`, `GET /jobs/{id}`, `GET /jobs/{id}/events` (SSE com heartbeat a cada 15s), `POST /jobs/{id}/cancel` (`?async=true` nos `POST` pesados retorna `202`) |

## Estrutura

```text
app/
├── agents/          # QA Analyst, Test Designer, Automation Engineer, Bug Investigator, Security Tester, QA Reviewer
├── api/             # rotas FastAPI por domínio
├── cli/             # CLI com TUI (Textual): painel, sessões, aprovações, jobs/SSE e relatórios
├── automation/      # validação estática (AST), montagem de arquivos e diffs
├── core/            # configuração, cliente Ollama, auditoria, métricas
├── execution/       # política de comandos, aprovações, executor isolado, evidências
├── investigation/   # Bug Investigator: localização da falha, trechos de código, histórico Git
├── orchestration/   # grafo LangGraph, orquestrador, planejador e Quality Gate
├── project_analysis/# Project Analyst e auditoria determinística de suíte multi-linguagem
├── repositories/    # inspeção segura e redação de segredos
├── review/          # QA Reviewer: regras de revisão, opinião do modelo e correções
├── security/        # Security Tester: regras estáticas, triagem, casos e relatório
├── storage/         # persistência SQLite
└── test_design/     # extração de unidades, geração e exportação de casos
docs/                # documentação completa consolidada (DOCUMENTACAO-COMPLETA.md)
tests/               # suíte automatizada (não depende de modelo real)
```

## Testes

```bash
pytest -q
```

A suíte usa um modelo simulado e um banco temporário, então roda sem Ollama.

## Roadmap

- [x] **1–2**: API, agente QA Analyst e inspeção segura de repositórios
- [x] **3**: execução controlada com aprovação humana e evidências
- [x] **4**: orquestrador de sessões de QA e Quality Gate determinístico
- [x] **5**: Test Designer
- [x] **6**: Automation Engineer
- [x] **7a**: Bug Investigator
- [x] **7b**: Security Tester
- [x] **8**: QA Reviewer
- [x] **9**: orquestração multiagente (LangGraph) com interdependência entre agentes (incluindo acionamento automático do Bug Investigator em falhas)
- [x] **9b**: Project Analyst (análise com prova conferida, síntese estruturada e auditoria de suíte multi-linguagem), `qwen3:8b` padrão (`OLLAMA_TEMPERATURE=0.1`), sandbox isolado por linguagem, backend Podman com preparo automático de dependências em cache e validação/aplicação controlada de diffs (`validate-sandbox` / `apply`)
- [x] **10**: jobs assíncronos + CLI com TUI `Textual` concluídos; interface web fluida permanece como evolução futura
- [ ] **11**: memória semântica e integrações (GitHub, CI/CD)
- [ ] Suporte a outros provedores (Anthropic, OpenAI, Gemini) além do Ollama

## Documentação

A documentação completa e consolidada — com arquitetura, decisões técnicas,
governança e segurança, referência de API e o histórico de cada fase e commit —
está em [docs/DOCUMENTACAO-COMPLETA.md](docs/DOCUMENTACAO-COMPLETA.md).

## Limitações conhecidas

- Com modelos locais em CPU (`4B` ou `8B`), chamadas analíticas mais longas
  podem levar de dezenas de segundos a vários minutos, e a revisão humana
  continua sendo parte obrigatória do fluxo.
- A extração de unidades do Test Designer cobre Python, Java, C#, JavaScript/TypeScript, Go, Elixir e Ruby; fora do Python, a identificação de funções e métodos usa padrões determinísticos e é menos semântica.
- Testes Playwright cobrem endpoints (API de requisições), não interface com
  navegador.

## Pontos a melhorar

1. **Engenharia de IA para contexto limitado e saídas extensas:** adotar
   estratégias de *map-reduce* hierárquico, compactação/rankeamento prévio de
   constatações e logs grandes, geração incremental por seção e recuperação
   resiliente de JSON truncado para reduzir latência e perda de qualidade em
   modelos locais menores.
2. **Jobs assíncronos e observabilidade:** a camada de jobs, progresso, polling,
   cancelamento e SSE já está implementada; faltam políticas de retry e métricas
   operacionais mais completas para produção.
3. **Execução multi-stack e ambientes gerenciados:** estender
   `CommandExecutionPolicy` e `VerificationPlanner` para outras linguagens
   (`mvn test`, `gradle test`, `npm test`, `dotnet test`, `mix test`, `rspec`)
   e suportar ambientes `pyenv`/Poetry/Conda além de `.venv`/`venv` na raiz.
4. **Cobertura multi-linguagem além da extração inicial:** aprofundar a
   resolução de classes, rotas, assinaturas e referências de testes nas
   linguagens não-Python e levar essa informação ao `AutomationEngineer` e às
   regras do `SecurityTester`.
5. **Execução em containers Podman para todas as stacks:** o detector de
   runtime (`runtime.py`), o preparo automático de dependências em cache por
   manifesto (Java Maven/Gradle, Python, Node, Go, Ruby, Elixir e C#), a
   execução offline (`--network=none`) e a rotina `validate-sandbox` / `apply`
   estão implementados; resta validar em projetos reais com imagens baixadas e
   integrar comandos multi-stack no `VerificationPlanner` (item 3).
6. **Perfis, calibração e provedores remotos:** calibrar empiricamente os
   perfis `medio` e `grande` (benchmark entre modelos) e implementar os
   adaptadores remotos (Gemini, Anthropic, OpenAI) sobre `LLMProvider`.
7. **Interface CLI com TUI (`Textual`):** *(implementada — `python -m app.cli`)*
   painel com status, lançamento assíncrono, aprovação interativa de `EXR-*`,
   acompanhamento de jobs/chunks via SSE, sugestão do `ProjectAnalyst` em
   `INCONCLUSIVE` e revisão/validação/aplicação de diffs `AP-*`.
8. **Autenticação e concorrência de persistência:** substituir identificação em
   texto livre e token único (`APPROVAL_TOKEN`) por autenticação por usuário e
   avaliar PostgreSQL caso haja uso compartilhado concorrente.

## Licença

Distribuído sob a licença MIT. Veja [LICENSE](LICENSE).
