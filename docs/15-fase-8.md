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

Entrega em etapas: **1. testes gerados (concluída)** · **2. casos (concluída)** · **3. relatórios (concluída)**.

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

## Etapa 2 — Revisão de casos (`TD-…`)

Escopo alinhado em 18/12/2026: caso que contradiz o código, pré-condição
faltando e resultado não verificável; correção como **novo desenho TD**; o
Automation Engineer só **avisa** ao automatizar caso rejeitado.

```text
desenho TD-… -> por caso: código da unidade e do arquivo lidos do repositório
  -> regras + status declarados das rotas
  -> opinião do modelo (coerente / duvidoso / contradiz_codigo), código até 3.000 caracteres
  -> veredito = regras; modelo só eleva aprovado -> ajustar
  -> se as REGRAS apontaram: modelo reescreve; aceita se reduzir os problemas
  -> novo desenho TD-… (source "qa-reviewer", reviewed_from, review_id):
     reescritas aceitas aplicadas, rejeitados sem conserto retirados; original intacto
```

| Regra | Severidade | O que pega |
|---|---|---|
| `contradicts-code` | rejeitar (todos os status ausentes) / ajustar (parte) | status esperado fora dos possíveis: `HTTPException`/`HTTP_xxx` do arquivo, `status_code` declarado, 422 se há parâmetros, 401/403 se há dependência de autenticação |
| `contradicts-code` | rejeitar | exceção esperada que o código não levanta nem trata (exceções implícitas do Python, como `KeyError`, são aceitas) |
| `missing-precondition` | ajustar | sucesso em rota com `{id}` sem pré-condição que crie o registro; conflito sem criar o primeiro registro; conflito em PUT/PATCH sem **dois** registros |
| `unverifiable-expected` | ajustar | "com sucesso", "corretamente", "como esperado" sem nada concreto ao lado |

Casos `seguranca` ficam isentos de `contradicts-code`: descrevem o
comportamento seguro que o código ainda não tem.

Status citados no texto: só 200–599 e nunca números de id (`id 123`, `#404`).

Integração: `POST /automation-proposals` devolve `review_warnings` quando um
caso escolhido foi rejeitado na revisão mais recente do desenho.

## Etapa 3 — Revisão de relatórios (`BI-…` e `SS-…`)

Escopo alinhado em 19/12/2026: nas investigações, citação que confere com o
código, fato sem evidência, contradição e correção inventada; nas análises de
segurança, segunda opinião sobre a triagem, correção inventada e segredo
vazado; correção como **nova versão** do relatório (original intacto).

### Investigações (por linha de Fatos, Hipóteses e Caso de regressão)

| Regra | Severidade | O que pega |
|---|---|---|
| `citation-invalid` | rejeitar | `[código: arquivo:linha]` que não existe no repositório |
| `citation-out-of-context` | rejeitar | citação fora dos trechos que o investigador leu |
| `citation-mismatch` | ajustar | nomes da frase existem no arquivo, mas não nas linhas citadas (±2) |
| `fact-without-evidence` | ajustar / rejeitar | fato sobre o código sem citação; rejeitar se os nomes nem aparecem nos trechos lidos |
| `hypothesis-without-evidence` | ajustar | hipótese sem citação sobre nomes ausentes dos trechos lidos (inclui exceções nativas) |
| `invented-name` | ajustar | nome entre crases que não existe no projeto |

O modelo recebe o relatório e os trechos numerados e aponta `contradicao`,
`correcao_inventada` ou `sem_base` com um trecho exato da frase, mapeado
para a linha. Reescrita (ou remoção) só para linhas apontadas pelas regras;
linhas rejeitadas sem conserto saem da nova versão, que recebe
`citation_check` recalculado.

### Análises de segurança (por achado)

| Regra | Severidade | O que pega |
|---|---|---|
| `secret-leak` | rejeitar | valor de segredo em evidência, descrição ou triagem; corrigido por redação automática, sem modelo |
| `invented-fix` | ajustar | correção com função/parâmetro que não existe no projeto, nas bibliotecas importadas (virtualenv do projeto) nem na biblioteca padrão (lista segura de módulos), ou versão diferente da fixada |

Segunda opinião do modelo nos achados triados (`assessment` e `fix_valid`):
só eleva o veredito quando um achado posto em dúvida (falso positivo,
incerto ou descartado) parece real; o resto fica como anotação. Achados
nunca saem da nova versão: só o texto é corrigido.

**Segredos:** o código enviado ao modelo é redigido e as respostas passam por
uma segunda limpeza com os literais conhecidos (ver validação).

## Endpoints

| Método | Caminho | Descrição |
|---|---|---|
| POST | `/reviews` | `target_id` (AP-, TD-, BI- ou SS-), `use_model` (padrão true), `suggest_fixes` (padrão true). 201; 404 alvo; 403 allowlist; 400 tipo não suportado; 503 Ollama |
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

### Etapa 2 (19/12/2026)

Desenho `TD-9813e8bef1c7` (19 casos), 14,1 min, sem erros.

- Regras: pré-condição faltando em TC-002, TC-005, TC-007 e TC-008 (origem dos
  testes quebrados da etapa 1); TC-005 e TC-008 "com sucesso" sem nada a verificar.
- Reescritas aceitas: TC-002, TC-005 e TC-008 boas. A do TC-007 criava um só
  registro e atualizava um "id 2" inexistente: nasceu a regra dos dois
  registros, que agora a barra.
- Modelo: TC-003 e TC-004 "contradiz o código" (corretos) e TC-011 (o 400 de
  codificação é inalcançável por causa do `latin-1`, bug real). 7 aprovados.
  Falsos alarmes: TC-006, TC-009 (confusão do modelo) e TC-010. No TC-010 a
  primeira causa foi nossa (o `return` estava além dos 1.500 caracteres
  enviados; agora vão 3.000); depois disso, o 4B confunde a entidade
  "dicionário" com `dict`. Falsos alarmes só viram "ajustar", sem reescrita.
- Corrigido: "id 123" era lido como status HTTP 123.

Suíte: 205 testes.

### Etapa 3 (19/12/2026)

Investigações `BI-1cd3606b1641`, `BI-2d6cdb78fdb3` e análises
`SS-116e8cc53ff1`, `SS-246aea280d62` do `eclipsee_backend`.

**Rodada 1 — vazamento:** o código ia ao modelo sem redação e ele repetiu
a senha do Postgres e a chave da Evolution API nas explicações (só na cópia
do banco; registros apagados). Corrigido com redação na entrada e limpeza na
saída; a rodada 2 não teve nenhum segredo.

| | Rodada 1 | Rodada 2 |
|---|---|---|
| `BI-1cd…` | 1 reescrita boa + 3 falsos alarmes do modelo | 1 reescrita boa (citação 188-189), modelo "coerente" |
| `BI-2d6c…` | modelo aponta "sem base", nenhuma regra | regra nova pega a hipótese sobre `UnicodeDecodeError` (o investigador nunca leu as linhas 184-189); linha removida; modelo aponta mais 3 "sem base", corretos |
| `SS-246…` | 4 de 5 "ajustar", maioria por erro do modelo | 1 "ajustar": SF-004 (descartado) que a segunda opinião considera real |

A segunda opinião do 4B é fraca: chamou segredos reais de "exemplo",
considerou falso positivo o upload sem limite (provado real na demo) e
rejeitou correções com raciocínio errado. Por isso ela só conta na direção
perigosa. A correção inválida `CREATE DATABASE %s` não é pega de forma
confiável.

Suíte: 219 testes.

### Ajustes pós-validação (19/12/2026)

1. O que entregamos ao modelo:
   - regra `invented-fix` acusa parâmetro de driver (`%s`, `?`, `:nome`,
     `$1`) no lugar de nome de banco/tabela/coluna; pega o `CREATE DATABASE %s`;
   - marcador descritivo `<SEGREDO_REAL_OCULTO: senha em URL>` em vez de
     `<REDACTED_SECRET>`: os segredos chamados de "exemplo" passaram a ser
     reconhecidos como reais;
   - a segunda opinião recebe a função que contém a linha (se for grande, a
     parte a partir da linha), sem corte no payload; antes um corte de 1.500
     caracteres escondia a linha do achado.
2. Prova obrigatória: contradição e correção inventada nas investigações, e
   "é real" na segunda opinião, só contam com arquivo, linha e trecho literal
   conferidos no código; sem prova, descartados (e contados no relatório).
   Não vale para casos e testes, onde as contradições costumam ser de ausência.
3. Vazamento achado por teste: triagem que já continha o segredo ia ao
   modelo sem redação; agora o achado vai sempre redigido.

Suíte: 227 testes.

## Limites conhecidos

- O modelo de 4B ainda dá falso alarme ocasional (TC-006), sem gerar correção; a segunda opinião de
  segurança é só anotação, salvo na direção perigosa.
- A prova obrigatória elimina citações inventadas, não leituras erradas de uma linha real.
- `declared-status-mismatch` só conhece rotas FastAPI com caminho literal.
- Cada teste custa uma chamada (revisão) e, se houver problema de regra, outra
  (correção): ~1 min por teste em CPU.

## Status

Fase 8 concluída (etapas 1, 2 e 3). Próximo: auditoria da suíte de testes existente.
