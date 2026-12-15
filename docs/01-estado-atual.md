# Estado atual do projeto

**Data de referência:** 15/12/2026  
**Versão:** 0.1

## Objetivo

Construir um ecossistema local de agentes especializados em Quality Assurance,
com autonomia controlada e aprovação humana para ações de impacto.

## Ambiente confirmado

- Fedora 44, Acer Aspire 5, Intel Core i5-12450H.
- Aproximadamente 16 GiB de RAM e Intel UHD integrada.
- Ollama instalado e acessível em `127.0.0.1:11434`.
- `qwen3:4b` inicialmente instalado.
- Modelo recomendado e padrão do agente: `qwen3:4b-instruct`.

## Implementado

- API FastAPI local.
- Cliente assíncrono para Ollama.
- Agente `qa-analyst`.
- Configuração por variáveis de ambiente, incluindo host e porta da API
  (`python -m app.main`).
- Endpoints `/`, `/health`, `/metrics`, `/agents/qa-analyst/run`,
  `/repositories/inspect` e `/repositories/analyze`.
- Regras para distinguir fatos, hipóteses, lacunas e recomendações.
- Resposta estruturada Pydantic com campos por seção.
- Auditoria em logs JSON, persistida em SQLite.
- Métricas de requisições, sucessos, falhas e duração.
- Inspeção de repositórios somente leitura, com allowlist, exclusão de arquivos
  sensíveis e redação de segredos.
- Execução controlada de `pytest` (e `ruff`/`mypy`, se instalados) com aprovação
  humana por token, limites de recursos e evidências `EV-…`.
- Persistência em SQLite (`data/qa_orchestrator.db`) de auditoria, solicitações
  de execução e evidências.
- Análise de evidências pelo `QAAnalyst` com verificação das citações.
- Sessões de QA (`/qa-runs`) que encadeiam inspeção, análise, aprovação humana,
  execução e Quality Gate determinístico (`PASS`/`FAIL`/`INCONCLUSIVE`), com
  relatório consolidado.
- Test Designer (`/test-designs`): extrai endpoints, funções e métodos do código
  Python e propõe casos de teste estruturados com rastreabilidade, lacunas e
  exportação JSON/Markdown.
- Automation Engineer (`/automation-proposals`): converte casos escolhidos em
  testes Pytest ou Playwright (endpoints), entregues como diff para `git apply`,
  sem escrever nem executar nada.
- Arquivo `requirements.lock` com versões testadas.

## Validado

- `pytest -q`: 123 testes passando.
- Automation Engineer validado com o Ollama real
  (ver [Fase 6](./12-fase-6.md#validação-realizada-15122026)).
- Test Designer validado com o Ollama real
  (ver [Fase 5](./11-fase-5.md#validação-realizada-15122026)).
- Sessão de QA real validada ponta a ponta com veredito PASS
  (ver [Fase 4](./10-fase-4.md#validação-realizada-15122026)).
- Fluxo da Fase 3 validado ponta a ponta pela API real, incluindo execução real
  do pytest sem alterar arquivos e análise com o Ollama
  (ver [Fase 3](./09-fase-3.md#validação-realizada-15122026)).
- Ollama respondeu a `/api/tags`.
- O endpoint de análise respondeu usando o modelo instrucional.
- A análise foi produzida em português e com as seções esperadas.
- O endpoint de inspeção gerou inventário real do projeto sem retornar conteúdo
  de arquivos.
- O inspetor identificou Python e Pytest e excluiu artefatos gerados e arquivos
  sensíveis.

## Pendências conhecidas

- Suporte a múltiplos provedores de modelo (Anthropic, OpenAI, Gemini além do
  Ollama) — requisito confirmado, ainda não implementado (ver
  [Decisões técnicas](./07-decisoes-tecnicas.md)).

- Autenticação de usuários: `requested_by`/`decided_by` são texto livre; a
  aprovação é protegida apenas pelo `APPROVAL_TOKEN`.
- Isolamento por container ou namespace: os testes executados podem acessar
  rede e sistema de arquivos (a alteração do repositório é detectada, não
  impedida).
- Limites de concorrência das chamadas ao modelo (as execuções de comandos já
  têm limite).
- `ruff` e `mypy` estão na política, mas não instalados.
- Detecção de frameworks baseada apenas em nomes de arquivos.
- Metadados Git não leem `packed-refs`; o diretório `qa_orchestrator` ainda não
  é um repositório Git.
- A redação de segredos é baseada em padrões; formatos não previstos podem
  passar. Arquivos de implementação (exceto testes) não são enviados ao modelo,
  o que reduz esse risco.

## Fase 2 — concluída

- [x] Política de acesso por allowlist.
- [x] Inventário somente leitura.
- [x] Exclusão de arquivos sensíveis (incluindo variações `.env.*`) e artefatos
  gerados.
- [x] Endpoint de inspeção.
- [x] Leitura controlada de conteúdo com redação de segredos.
- [x] Metadados Git somente leitura.
- [x] Integração do inventário com o agente.
- [x] Auditoria dos endpoints de inspeção e análise, incluindo falhas de
  leitura e indisponibilidade do Ollama.
- [x] Análise real de repositório com conteúdo controlado.
- [x] Processamento em lotes com consolidação.
- [x] Resposta final completa e estruturada.
- [x] Tratamento de documentação como conteúdo não verificado.

## Fase 3 — concluída

Execução controlada de testes e coleta de evidências. Detalhes, critérios e
validação em [Fase 3](./09-fase-3.md).

## Fase 4 — concluída

Orquestrador de fluxo de QA e Quality Gate. Detalhes, regras do gate e
validação em [Fase 4](./10-fase-4.md).

## Fase 5 — concluída

Test Designer. Detalhes, contrato dos casos e validação em
[Fase 5](./11-fase-5.md).

## Fase 6 — concluída

Automation Engineer. Detalhes, validação estática e resultados em
[Fase 6](./12-fase-6.md).

## Próximo passo

Ver roteiro em [Arquitetura](./02-arquitetura.md#roteiro).
