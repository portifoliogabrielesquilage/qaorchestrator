# Registro de evolução

## 2026-12-15 — Fase 1 validada

- Criada a aplicação FastAPI.
- Criado o cliente Ollama assíncrono.
- Criado o agente `qa-analyst`.
- Criados testes unitários e de API.
- Validada a comunicação real com Ollama.
- Ajustado o modelo de trabalho para `qwen3:4b-instruct`.
- Desativado o modo de raciocínio padrão.
- Adicionadas regras para fatos, hipóteses, lacunas e recomendações.
- Adicionado contrato estruturado Pydantic para as seis seções da análise.
- Adicionados logs JSON e auditoria mínima em memória.
- Adicionado endpoint `/metrics` com contadores e duração média.
- Criado `requirements.lock` com versões testadas.
- Confirmada a execução de 6 testes automatizados.

## Fase 1 encerrada

Os critérios técnicos definidos para a primeira fase foram concluídos. O
próximo trabalho pertence à Fase 2: inspeção segura de repositórios.

## Início da Fase 2

- Criado `RepositoryInspector` somente leitura.
- Criada allowlist por `REPOSITORY_ALLOWED_ROOTS`.
- Adicionado `POST /repositories/inspect`.
- Adicionada exclusão de segredos, chaves e diretórios gerados.
- Adicionados testes de allowlist e inventário seguro.
- Suíte passou a ter 8 testes.
- Validado inventário real do projeto local.
- Refinada a exclusão de `.pytest_cache`, `dist`, `build`, `.mypy_cache` e `.tox`.
- Implementada leitura controlada com redação de segredos.
- Implementados metadados Git por leitura direta, sem subprocessos.
- Adicionado `POST /repositories/analyze` com integração ao `QAAnalyst`.
- Integrada a auditoria do endpoint de inspeção.
- Adicionado teste de integração do endpoint `/repositories/analyze`.
- Suíte passou a ter 11 testes.
- Adicionada análise em lotes com consolidação final para repositórios maiores.
- Consolidação final passou a usar uma chamada de 1200 tokens por padrão para
  reduzir falhas; o modo opcional de 2 ou 3 blocos de 800 tokens evita respostas
  longas em uma única chamada.
- Análise intermediária reduzida para 300 tokens e conteúdo padrão para 2.000
  bytes devido ao tempo de inferência em CPU.
- Validada análise real do repositório com conteúdo controlado, consolidação em
  lotes e resposta estruturada completa sem truncamento.
- Suíte passou a ter 14 testes.

## Correção do prompt do QAAnalyst (2026-12-15)

- Removida a regra feita para o exemplo de login ("use somente as três
  funcionalidades informadas" e "para recuperação de senha, não presuma
  e-mail..."), que podia distorcer análises de outros projetos. Substituída por
  regra genérica: usar só funcionalidades, componentes e arquivos informados no
  contexto, sem presumir canais, mecanismos, formatos ou tecnologias.
- Teste garante que o prompt não contém regras específicas do exemplo.
  Suíte com 123 testes.

## Fase 6 — Automation Engineer (2026-12-15)

- Agente `AutomationEngineer` (um teste por caso, JSON Schema com `imports` e
  `test_code`) e validação estática em `app/automation/codegen.py`.
- `AutomationProposalStore` (tabela `automation_proposals`) e endpoints
  `/automation-proposals`, com diff aplicável por `git apply`.
- Contexto do construtor da classe para métodos (corrigiu um construtor
  inventado na validação real) e modelo de código Playwright no prompt
  (corrigiu `async def` e `BASE_URL` ignorado).
- Rejeições guardam `raw_excerpt` da resposta do modelo.
- Validação real: 3 de 4 testes Pytest passam numa cópia; teste Playwright
  gerado corretamente. Suíte com 122 testes.

## Fase 5 — Test Designer (2026-12-15)

- Extração de unidades testáveis por AST (`app/test_design/units.py`), com
  referência a testes existentes e priorização de unidades sem teste.
- Agente `TestDesigner` com saída restrita por JSON Schema; `OllamaClient.chat`
  ganhou `response_schema` (parâmetro `format` do Ollama).
- Validação determinística, numeração `TC-…`, cobertura por unidade e lacunas.
- `TestDesignStore` (tabela `test_designs`) e endpoints `/test-designs` com
  exportação JSON e Markdown.
- Primeira fase a enviar código de implementação (redigido) ao modelo local.
- Geração real validada; suíte passou a ter 96 testes.
- Correções após o teste do usuário: módulos renomeados para
  `case_designs.py`/`case_designer.py` (o prefixo `test_` os fazia passar por
  testes), `testpaths = tests` no `pytest.ini`, limite de saída do lote para
  2.000 tokens e aproveitamento de casos completos em respostas cortadas
  (`batch_warnings`). Suíte com 99 testes.
- Modo `per_type` no Test Designer: uma chamada por unidade e tipo, com até
  1.200 tokens por resposta, um único tipo por chamada e ao menos 1 caso
  exigido pelo schema (com lista vazia permitida, o modelo deixava negativos e
  borda vazios). Registro por chamada em `generation_calls`. Suíte com 102
  testes.

## Fase 4 — Orquestrador de QA e Quality Gate (2026-12-15)

- Criados `QARunStore` (tabelas `qa_runs` e `qa_run_steps`),
  `VerificationPlanner`, `QualityGateEvaluator` e `QAOrchestrator`.
- Adicionados `POST /qa-runs`, `GET /qa-runs`, `GET /qa-runs/{id}`,
  `POST /qa-runs/{id}/advance` e `GET /qa-runs/{id}/report`.
- Análise de evidências extraída para `app/execution/evidence_analysis.py`,
  compartilhada entre `/executions/analyze` e o orquestrador.
- `ApprovalService.expire_if_due` marca aprovações vencidas antes da execução.
- Estado terminal adicional `failed` para erros internos da sessão.
- Roteiro renumerado: Test Designer passou a ser a Fase 5.
- Sessão real validada ponta a ponta com PASS e citações completas.
- Suíte passou a ter 82 testes.
- Limite da análise de contexto aumentado de 600 para 1.200 tokens após uma
  resposta real ser truncada.
- Inventário passou a informar arquivos ignorados por motivo
  (`skipped_breakdown`) e a sessão inclui uma nota de que não indicam falha;
  o modelo tratava a contagem sem explicação como risco.
- Suíte passou a ter 83 testes.

## Fase 3 — Execução controlada de testes (2026-12-15)

- Criados `CommandExecutionPolicy`, `AuditStore` (SQLite), `ApprovalService` e
  `CommandExecutor`.
- Adicionados endpoints `/executions/policy`, `/executions/requests` (criar,
  listar, consultar, aprovar, rejeitar, executar), `/evidences/{id}` e
  `/executions/analyze`.
- Aprovação humana por `APPROVAL_TOKEN`, de uso único, com prazo de validade;
  bloqueada por padrão.
- `AuditLog` passou a persistir eventos em SQLite.
- `QAAnalysisStructured` ganhou `evidence_references`; prompt do `QAAnalyst`
  passou a aceitar fatos de execução apenas com citação de evidência.
- Análise de evidências com `execution_facts` determinísticos e verificação de
  citações; o objetivo enviado ao modelo traz as linhas de citação prontas
  após a validação real mostrar que o modelo não citava apenas com a regra.
- Roteiro renumerado: Test Designer passou a ser a Fase 4.
- Validação ponta a ponta com a API real e o Ollama; nenhum arquivo alterado.
- Suíte passou a ter 58 testes.

## Revisão da documentação e correções (2026-12-15)

- Ampliada a redação de segredos: chaves com prefixo (`OPENAI_API_KEY`,
  `AWS_SECRET_ACCESS_KEY`), JSON/YAML com aspas, credenciais em URLs, blocos
  PEM e formatos conhecidos de tokens; valores numéricos e booleanos preservados.
- `.env.*` (exceto modelos como `.env.example`), `.envrc`, `.netrc`, `.pgpass`,
  `.npmrc`, `.pypirc`, `.htpasswd` e keystores passaram a ser sensíveis.
- `/repositories/analyze` passou a tratar falhas de leitura (`400`) e a
  verificar o Ollama antes da análise (`503`), com auditoria e métricas.
- `API_HOST` e `API_PORT` passaram a ter efeito via `python -m app.main`.
- Modelo padrão em `config.py` e `.env.example` alterado para
  `qwen3:4b-instruct`.
- Documentação atualizada: estado atual, arquitetura, governança com status
  por regra, README e documento de contexto marcado como histórico.
- Suíte passou a ter 30 testes.

## Escopo ampliado da Fase 2

Foram incluídos como critérios formais de conclusão:

- leitura controlada de documentação, configurações e testes;
- metadados Git somente leitura;
- integração do inventário com o `QAAnalyst`;
- auditoria do endpoint de inspeção.

## 2026-12-15 — Demonstração com repositório externo (`eclipsee_backend`)

- Decisão: os agentes analisam, desenham e codam casos de teste; não precisam
  executá-los (ver `07-decisoes-tecnicas.md`).
- `/repositories/analyze` passou a ler o conteúdo por padrão
  (`include_content=true`, 18 KB). Sem isso o modelo via só nomes de arquivos
  e inventava rotas.
- Test Designer: rotas FastAPI agora incluem os prefixos de `APIRouter(prefix=…)`
  e `include_router(prefix=…)`, resolvendo imports e constantes de configuração
  (ex.: `GET /api/dictionaries` em vez de `GET ""`). Propostas de desenhos
  antigos recalculam a rota.
- Automation Engineer: aceita imports das dependências declaradas pelo projeto
  analisado (`requirements*.txt`, `pyproject.toml`); módulos proibidos
  continuam bloqueados.
- Automation Engineer: rejeita nomes não definidos nem importados e acrescenta
  `import pytest` quando usado sem import.
- Automation Engineer: imports sem uso são removidos e imports do próprio
  projeto são conferidos (módulo e nome precisam existir); um import inventado
  usado pelo teste o rejeita. Motivo: imports ficam no topo do arquivo e um
  único `ImportError` derrubava todos os testes da proposta.
- Automation Engineer: recebe um trecho do `conftest.py` e de um teste
  existente do projeto (`padrao_de_testes_do_projeto`, até 1,8 KB, com
  redação de segredos) e a regra `with TestClient(app) as client:` para que o
  lifespan rode; `TestClient` sem `with` gera aviso.
- Falha inesperada na validação de um caso rejeita só esse caso, sem perder
  a proposta.
- Automation Engineer: acrescenta imports óbvios esquecidos pelo modelo
  (`pytest`, módulos da biblioteca padrão como `io`, e o próprio símbolo
  testado) e normaliza import escrito só como nome de módulo (`"pytest"`).
- Suíte: 142 testes.

## 2026-12-16 — Fase 7: Bug Investigator

- Criado `POST /bug-investigations`: o QA relata a falha (descrição, saída de
  teste, log); o sistema localiza o código, coleta trechos numerados e o
  histórico Git (somente leitura) e gera relatório em sete seções.
- Checagem determinística de citações `[código: arquivo:linha]` e
  `[commit: hash]`.
- Validação real no `eclipsee_backend`: após corrigir a localização (rota exata
  vence parametrizada; trecho do símbolo a partir da definição), o relatório
  apontou o trecho certo da falha de importação.
- Suíte: 156 testes.

## 2026-12-18 — Fase 7b: Security Tester

- Criado `POST /security-scans`: regras determinísticas (AST, sem executar
  nada) para código, rotas/autenticação (FastAPI), CORS, upload e
  dependências; achados `SF-…` com `arquivo:linha`, severidade, CWE e
  evidência redigida.
- Triagem dos achados pelo modelo local (provável / possível falso positivo /
  incerto), em lotes de 2 com nova tentativa por achado; não altera severidade
  nem gate.
- Casos de teste de segurança por modelos fixos para achados em rotas, salvos
  como desenho `TD-…` utilizável pelo Automation Engineer.
- Quality Gate `qg-2`: `POST /qa-runs` aceita `security_scan_id`; crítico aberto
  → FAIL, alto aberto → INCONCLUSIVE. Descarte humano com `X-Approval-Token`.
- Corrigida a redação de segredos em atribuição anotada (`chave: str = "valor"`),
  que vazava o valor (afetava também o QA Analyst).
- Suíte: 172 testes.

## 2026-12-18 — Fase 8, etapa 1: QA Reviewer de testes gerados

- Criado `POST /reviews` para propostas `AP-…`: veredito por teste (aprovado,
  ajustar, rejeitar) por regras determinísticas, opinião do modelo (só eleva
  aprovado para ajustar) e correção sugerida pelo Automation Engineer, aceita
  só se reduzir os problemas apontados pelas regras.
- Regra `declared-status-mismatch`: lê o `status_code` declarado de todas as
  rotas do projeto e confere toda chamada do teste.
- Gerador de testes extraído para `TestGenerator`, compartilhado entre
  Automation Engineer e QA Reviewer.
- Validação real em 2 rodadas no `eclipsee_backend` (26,8 → 10,8 min; correções
  inventadas eliminadas).
- Suíte: 193 testes.

## 2026-12-19 — Fase 8, etapa 2: QA Reviewer de casos

- `POST /reviews` aceita desenhos `TD-…`: regras `contradicts-code`,
  `missing-precondition` (inclui conflito em atualização com dois registros) e
  `unverifiable-expected`, opinião do modelo e reescrita aceita pelas regras.
- Correções saem num novo desenho `TD-…` (original intacto), utilizável pelo
  Automation Engineer, que agora devolve `review_warnings` para casos rejeitados.
- Leitura de status no texto restrita a 200–599 e sem números de id.
- Validação real: 19 casos em 14,1 min.
- Suíte: 205 testes.

## 2026-12-19 — Fase 8, etapa 3: QA Reviewer de relatórios

- `POST /reviews` aceita investigações `BI-…` (citações conferidas no código,
  fato e hipótese sem evidência, nomes inventados, contradições pelo modelo) e
  análises `SS-…` (segredo vazado com redação automática, correção inventada
  conferida no projeto, no virtualenv e na biblioteca padrão, segunda opinião
  sobre a triagem).
- Correções saem numa nova versão (BI/SS); achados de segurança nunca saem.
- Código enviado ao modelo é redigido e as respostas são limpas: a 1ª rodada
  real mostrou o modelo repetindo segredos.
- Suíte: 219 testes. Fase 8 concluída.

## 2026-12-19 — Fase 8: ajustes do QA Reviewer após validação

- Regra para parâmetro de driver no lugar de identificador SQL.
- Marcador descritivo de segredo e função inteira para a segunda opinião.
- Prova obrigatória (linha + trecho literal) para contradições e para "é real".
- Achado sempre redigido antes de ir ao modelo.
- Suíte: 227 testes.
