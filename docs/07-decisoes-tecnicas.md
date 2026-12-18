# Decisões técnicas

## Confirmadas

| Tema | Decisão |
|---|---|
| Escopo | QA completo |
| Autonomia | Controlada |
| Interface inicial | API REST local |
| Runtime | Ollama |
| Modelo de trabalho | Qwen3 4B Instruct |
| Framework HTTP | FastAPI |
| Linguagem | Python |
| Persistência inicial | SQLite (`sqlite3` da biblioteca padrão), desde a Fase 3 |
| Aprovação humana | Token (`APPROVAL_TOKEN`) no header `X-Approval-Token`; desabilitada sem token |
| Execução de comandos | Allowlist com `python -m <ferramenta>`, sem shell, ambiente mínimo e `setrlimit` |
| Quality Gate | Regras determinísticas (`qg-2`, com segurança desde a Fase 7b); o modelo só explica o veredito |
| Orquestração | Máquina de estados própria em SQLite; LangGraph continua adiado |
| Planejamento de verificações | Determinístico a partir do inventário; o modelo não propõe comandos |
| Test Designer | Unidades extraídas por AST; modelo responde em JSON Schema (`format` do Ollama); IDs, validação e lacunas são determinísticos |
| Automation Engineer | Só propõe diff; validação estática por AST; modelos de código prontos no prompt para frameworks |
| Memória semântica | Posterior, se houver caso de uso |

## Decisões adiadas

- LangGraph será avaliado quando houver múltiplos agentes e estado compartilhado.
- PostgreSQL depende de necessidade de concorrência ou centralização.
- ChromaDB depende de dados e casos de busca semântica reais.
- Interface web não faz parte do escopo inicial.
- Isolamento por container/namespace para execuções: avaliar na Fase 6
  (Automation Engineer).
- Autenticação de usuários: necessária antes de expor a API fora de
  `127.0.0.1` ou de ter mais de uma pessoa aprovando.

## Provedores de modelo — Requisito confirmado (15/12/2026)

O sistema deve funcionar com Ollama (local), Anthropic, OpenAI e Gemini,
escolhidos por configuração e com a chave de API de cada provedor. O fluxo
básico (análise, sessões de QA, análise de evidências) precisa funcionar da
mesma forma em todos; ajustes finos por provedor são aceitáveis.

Diretrizes propostas:

- Interface única `LLMProvider` (`chat`, `health_check`), com um adaptador por
  provedor usando o SDK oficial de cada um.
- Configuração genérica (`LLM_PROVIDER`, `LLM_MODEL`) e chave própria de cada
  provedor (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`).
- Instruções específicas de modelo (como o `/no_think` do Qwen) ficam no
  adaptador, não no prompt compartilhado.
- Envio de conteúdo a provedores remotos exige opt-in explícito e registro na
  auditoria do provedor e do modelo usados.
- O Quality Gate continua determinístico e independente do provedor.

Pontos de acoplamento atuais: `ollama_client` usado diretamente em
`qa_analyst.py`, `evidence_analysis.py`, `orchestrator.py` e `main.py`;
`OllamaError`; `/no_think` no prompt; `think`/`num_predict`; health check via
`/api/tags`; variáveis `OLLAMA_*`.

## Integração entre agentes — Decidido (15/12/2026)

Cada agente é construído e validado de forma independente, com endpoint
próprio, saída estruturada e identificadores próprios (`RUN-`, `EXR-`, `EV-`,
`TD-`, `TC-`). A interdependência entre eles (ex.: sessão de QA → Test
Designer → Automation Engineer → nova execução) será construída na fase de
orquestração multiagente, quando todos os agentes estiverem funcionando.

## Quality Gate

Critério de PASS mais rigoroso que o da especificação: **todas** as
verificações obrigatórias precisam ter evidência aprovada; qualquer evidência
com falha (mesmo opcional) gera FAIL. Ver [Fase 4](./10-fase-4.md#regras-do-quality-gate-rules_version-qg-1).

## Ordem das fases

A execução controlada de testes (Fase 3) e o orquestrador com Quality Gate
(Fase 4) foram antecipados, antes do Test Designer (agora Fase 5), para que as
análises passassem a se basear em fatos executados.

## Modelo instrucional

O `qwen3:4b` respondeu com raciocínio exposto, em inglês e com baixa aderência
ao formato. A variante `qwen3:4b-instruct` apresentou resposta em português,
estruturada e mais adequada ao agente inicial.

## 2026-12-15 — Agentes não executam os testes do projeto analisado

O valor do ecossistema é analisar, desenhar casos e escrever os testes na
linguagem do projeto. A execução (Fases 3 e 4) usa o Python do orquestrador e
falha com projetos que têm dependências próprias. Decisão do usuário: o fluxo
principal é análise → Test Designer → Automation Engineer, sem execução. O
código das Fases 3 e 4 permanece, fora do fluxo principal.
