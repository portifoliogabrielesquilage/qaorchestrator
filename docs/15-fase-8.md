# Fase 8 — QA Reviewer

## Objetivo

Dar uma segunda opinião, sob demanda, sobre o que os outros agentes
produziram, antes de o QA aplicar ou confiar no resultado. Nada é executado
(decisão de 15/12/2026) e o artefato revisado nunca é alterado: correções
saem como sugestão.

## Decisões de escopo (alinhadas com o usuário em 18/12/2026)

| Tema | Decisão |
|---|---|
| Alvo | Testes gerados (AP-), casos de teste (TD-) e relatórios dos agentes (BI-, SS-) |
| Papel do modelo | Regras determinísticas decidem; o modelo compara e explica (só eleva aprovado → ajustar) |
| Saída | Veredito por item (aprovado / ajustar / rejeitar) + correção sugerida |
| Disparo | Sob demanda (`POST /reviews`); encadeamento automático fica para a Fase 9 |

Entrega em etapas: **1. testes gerados (concluída)** · 2. casos · 3. relatórios.

## Etapa 1 — Revisão de testes gerados (`AP-…`)

```text
proposta AP-… -> desenho TD-… (casos e unidades) -> rota resolvida com prefixos
  -> por teste: regras (AST) + status declarado de todas as rotas do projeto
  -> opinião do modelo (caso x teste x código)
  -> veredito = regras; modelo só eleva aprovado -> ajustar
  -> se as REGRAS apontaram problema: Automation Engineer reescreve com o feedback;
     aceita só se passar na validação da Fase 6 e reduzir os problemas pelas regras
  -> correções aceitas viram novo diff (tests/generated/test_rv_….py)
```

### Regras

| Regra | Severidade | O que pega |
|---|---|---|
| `no-assertion` | rejeitar | teste sem assert/pytest.raises |
| `weak-assertion` | ajustar | só `assert obj`, `is not None`, `isinstance` |
| `status-mismatch` | rejeitar | status verificado incompatível com o do caso |
| `status-not-checked` | ajustar | caso de rota com status esperado, teste não verifica status |
| `route-not-called` / `route-mismatch` | rejeitar | teste não chama a rota do caso (método + caminho com prefixos) |
| `declared-status-mismatch` | rejeitar | teste espera 2xx diferente do `status_code` declarado na rota, **em qualquer chamada** (inclusive preparação) |
| `async-client-in-sync-with` | rejeitar | `httpx.AsyncClient` em `with` comum (quebra ao rodar) |
| `wrong-framework-client` | rejeitar | `app.test_client()` (Flask) |
| `missing-precondition` | ajustar | sucesso em rota com `{id}` sem criar o recurso; conflito (409) sem criar o primeiro registro |
| `test-data-missing` | ajustar | dado entre aspas do caso não aparece no teste |
| `exception-not-checked` | ajustar | caso espera `XError`, teste sem `pytest.raises` |
| `swallowed-exception` / `sleep` | ajustar | try/except sem relançar; espera fixa |
| `generation-warning` | ajustar | avisos da geração (ex.: TestClient sem `with`) |

## Endpoints

| Método | Caminho | Descrição |
|---|---|---|
| POST | `/reviews` | `target_id` (AP-…), `use_model` (padrão true), `suggest_fixes` (padrão true). 201; 404 alvo; 403 allowlist; 400 tipo não suportado; 503 Ollama |
| GET | `/reviews` | Lista com contagem por veredito |
| GET | `/reviews/{id}` | Revisão completa |
| GET | `/reviews/{id}/report` | Relatório Markdown |
| GET | `/reviews/{id}/diff` | Testes corrigidos aceitos (404 se não houver) |

## Validação realizada (18/12/2026)

Proposta `AP-66280bff1023` (rodada 1 da demo no `eclipsee_backend`, 9 testes),
comparada com a revisão manual feita antes.

**Só regras (segundos), em todas as 11 propostas da demo:** pegaram os erros
reais de cliente do Flask (TC-001), `AsyncClient` quebrado e conflito sem
pré-condição (TC-002), ids nunca criados (TC-005, TC-008) e 4 testes que
esperavam 200 em rotas de criação que declaram 201. Nenhum falso alarme nos
testes aprovados na revisão manual.

| | Rodada 1 | Rodada 2 (ajustada) |
|---|---|---|
| Tempo | 26,8 min | 10,8 min |
| Aprovados | 0 | 1 (TC-009, correto na revisão manual) |
| Falsos alarmes do modelo | 2 (TC-006, TC-009) | 1 (TC-006) |
| Correções aceitas | 5, só 1 boa | 2 (TC-002 boa; TC-005 com 200 em vez de 201) |

Ajustes feitos a partir da rodada 1:
- correções inventadas surgiam quando só o modelo apontava problema (nada
  para medir a melhora): agora correção só é gerada quando as regras apontam;
- o modelo não aprovava nada: o prompt passou a tratar "aderente" como veredito
  normal e a proibir melhorias opcionais;
- a correção do TC-005 da rodada 2 esperava 200 numa criação que devolve 201:
  nasceu a regra `declared-status-mismatch`, que agora a rejeita.

O modelo apontou corretamente que TC-003 ("criar com nome vazio") e TC-004
("exceção de banco") são **casos** que contradizem o código, insumo para a
etapa 2, e achou o erro do TC-007 (PUT em `id + 1`, que nunca chega ao 409).

Suíte: 193 testes.

## Limites conhecidos

- O modelo de 4B ainda dá falso alarme ocasional (TC-006), sem gerar correção.
- `declared-status-mismatch` só conhece rotas FastAPI com caminho literal.
- Cada teste custa uma chamada (revisão) e, se houver problema de regra, outra
  (correção): ~1 min por teste em CPU.

## Status

Etapa 1 concluída. Etapas 2 (casos) e 3 (relatórios): a seguir.
