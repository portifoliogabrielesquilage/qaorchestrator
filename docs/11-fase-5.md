# Fase 5 — Test Designer

## Objetivo

Analisar os arquivos de código de um repositório autorizado e propor casos de
teste estruturados (positivos, negativos e de borda), com rastreabilidade até
a unidade de código que motivou cada caso.

## Decisões de escopo (alinhadas com o usuário em 15/12/2026)

| Tema | Decisão |
|---|---|
| Fonte | Os arquivos de código do repositório (não texto na requisição) |
| Geração | JSON imposto por JSON Schema e validado de forma determinística |
| Integração | Endpoint próprio `/test-designs`; integração com `/qa-runs` fica para depois |
| Exportação | JSON e Markdown, pela API (nada é escrito no repositório) |

## Fora do escopo

- Escrever arquivos de teste ou qualquer arquivo no repositório.
- Executar os casos propostos (a execução continua sendo a da Fase 3).
- Linguagens além de Python (outros arquivos de código são contados em
  `unsupported_files`).
- Requisitos vindos de documentação ou de texto livre.

## Fluxo

```text
1. Extração (determinística)   app/test_design/units.py
   arquivos .py permitidos pela Fase 2 (sem testes, sensíveis ou ignorados)
   -> AST -> unidades: endpoints, funções públicas, métodos públicos
   -> assinatura, docstring, trecho redigido (até 1.500 bytes), linhas
   -> testes existentes que mencionam a unidade
   -> prioridade: endpoints > funções > métodos; sem teste existente primeiro
2. Lotes                        até 3 unidades / ~3.000 bytes por lote
3. Geração (modelo)            app/agents/case_designer.py
   JSON Schema no parâmetro `format` do Ollama; unit_id restrito às unidades do lote
4. Validação (determinística)  app/test_design/service.py
   descarta: unit_id desconhecido, tipo inválido, título/resultado vazio,
   sem passos, duplicado, acima do limite por unidade
5. Numeração TC-001…, cobertura por unidade, lacunas, gravação em SQLite
```

## Por que lotes pequenos

O Ollama local roda com contexto de 4.096 tokens. Prompt de sistema curto,
até ~3.000 bytes de código e até 2.000 tokens de resposta cabem nesse limite.

Se a resposta ainda vier cortada (JSON incompleto), os casos completos são
aproveitados, o lote recebe um aviso em `batch_warnings` e o status fica
`partial`. Só quando nenhum caso completo é recuperável o lote vai para
`batch_errors`.
Unidades com mais de 1.500 bytes têm o trecho truncado (`snippet_truncated`).

## Contrato do caso de teste

| Campo | Conteúdo |
|---|---|
| `id` | `TC-001`… (atribuído pelo sistema, não pelo modelo) |
| `unit_id` | Unidade testada (`U-001`…) |
| `title`, `type` | `positivo`, `negativo` ou `borda` |
| `priority` | `alta`, `media` ou `baixa` (valor inválido vira `media`) |
| `preconditions`, `steps`, `test_data` | Listas de texto |
| `expected_result` | Resultado verificável |
| `status` | Sempre `proposto, não executado` |
| `trace` | `file`, `symbol`, `route`, `line_start`, `line_end` |

Cada desenho também traz `units`, `coverage` (casos por tipo e testes
existentes por unidade), `gaps` (sem casos, sem negativo, sem borda),
`rejected_cases` com o motivo, `batch_errors` e `source_note`: os
comportamentos são **inferidos do código, não são requisitos confirmados**.

Status: `completed`, `partial` (algum lote falhou), `failed` (todos falharam)
ou `extracted` (`generate: false`, só extração, sem modelo).

## Segurança

Esta é a primeira fase que envia **código de implementação** ao modelo (a
Fase 2 enviava só documentação, configuração e testes). Proteções mantidas:

- Só arquivos permitidos pela allowlist e pela política da Fase 2; sensíveis
  e diretórios ignorados nunca são lidos; links simbólicos e arquivos acima de
  200 KB são pulados.
- Todo trecho passa pela redação de segredos antes de ir ao modelo e de ser
  gravado.
- O código é marcado como dado não confiável no prompt.
- O modelo continua local (Ollama). Com provedores remotos no futuro, este
  envio deve exigir o opt-in descrito em
  [Decisões técnicas](./07-decisoes-tecnicas.md).

## Endpoints

| Método | Caminho | Descrição |
|---|---|---|
| `POST` | `/test-designs` | Extrai unidades e gera casos (`generate: false` só extrai) |
| `GET` | `/test-designs` | Lista os desenhos |
| `GET` | `/test-designs/{id}` | Desenho completo |
| `GET` | `/test-designs/{id}/export?format=markdown\|json` | Exportação |

Parâmetros de `POST`: `repository_path`, `requested_by`, `paths` (arquivos ou
pastas relativos), `max_units` (1–40, padrão 6), `max_cases_per_unit` (1–8,
padrão 4), `include_private` e `generate`.

Erros: `403` fora da allowlist, `400` caminho inválido em `paths`, `503`
Ollama indisponível, `404` desenho inexistente. Cada geração é auditada
(`operation = test_design`).

## Critérios de conclusão

- [x] Extração determinística de unidades com rastreabilidade (arquivo, símbolo, rota, linhas).
- [x] Indicação de testes existentes que mencionam cada unidade.
- [x] Geração com JSON Schema e validação determinística.
- [x] Casos positivos, negativos e de borda, com lacunas apontadas.
- [x] Persistência em SQLite e exportação JSON/Markdown.
- [x] Testes automatizados (extração, lotes, validação, cobertura, API, exportação).
- [x] Geração real validada com o Ollama sem alterar arquivos do repositório.

## Validação realizada (15/12/2026)

API real (porta 8013, banco temporário, `OLLAMA_TIMEOUT_SECONDS=600`),
`paths: ["app/core/metrics.py"]`, `max_units: 3`:

| Item | Resultado |
|---|---|
| Tempo | ~1 min 48 s (1 lote) |
| Status | `completed`, `TD-6ea45eeceb95` |
| Casos | 4 válidos, 0 rejeitados |
| Exemplo útil | `TC-002` (borda): `snapshot()` com zero requisições deve retornar média 0.0 sem erro |
| Lacunas | Nenhum caso negativo; `start` e `finish` sem caso de borda |
| Markdown | Exportado com lacunas, tabela e detalhes por caso |
| Repositório | Nenhum arquivo alterado pelo Test Designer (só `__pycache__` da própria API ao iniciar) |

O modelo gerou menos casos do que o limite (4 de até 12) e nenhum negativo.
As lacunas tornam isso visível em vez de esconder.

## Modos de geração

| Modo | Chamadas ao modelo | Resposta por chamada | Uso |
|---|---|---|---|
| `batch` (padrão) | 1 por lote de até 3 unidades, todos os tipos | até 2.000 tokens | Mais rápido; o modelo quase só gera positivos |
| `per_type` | 1 por unidade **e** por tipo (positivo, negativo, borda) | até 1.200 tokens, contexto limpo a cada chamada | Mais lento; força negativos e borda |

No modo `per_type`, o JSON Schema restringe cada chamada a um único tipo e
exige **ao menos 1 caso** (`minItems: 1`); o limite por chamada é
`max_cases_per_type` (1–4, padrão 2). Cada chamada fica registrada em
`generation_calls` (unidade, tipo, status `ok`/`empty`/`truncated`/`error`,
casos aceitos e duração). Duplicados entre chamadas são descartados.

Validação real em `app/core/metrics.py` (3 unidades, 9 chamadas):

| Versão | Tempo | Casos | Observação |
|---|---|---|---|
| Lista vazia permitida | ~1 min 50 s | 3 (só positivos) | Negativos e borda vazios em ~5 s: o modelo usou a saída fácil |
| Mínimo de 1 caso | ~4 min | 16, todos os tipos, sem lacunas | Cobertura completa, mas qualidade mista |

Revisão manual dos 16 casos: corretos, por exemplo, `snapshot()` com zero
requisições → média 0.0 e `finish()` com `started_at` texto → `TypeError`.
Errados, por exemplo: "divisão por zero" em `snapshot()` (o código já
protege), `success` texto → `ValueError` (o código só avalia verdade),
`finish()` com início 0 → duração 0 (soma o relógio atual) e um valor
inventado (`123.456`). **Forçar o modelo de 4B aumenta a cobertura, mas parte
dos casos é inventada; a revisão humana é obrigatória.**

## Teste do usuário e correções (15/12/2026)

O primeiro teste do usuário (`TD-98acc97ddde6`) revelou dois problemas:

| Problema | Causa | Correção |
|---|---|---|
| Lote `failed` com "JSON inválido" após 183 s | Resposta cortada pelo limite de 1.200 tokens; o JSON inteiro era descartado | Limite elevado para 2.000 tokens, pedido de casos concisos e aproveitamento dos casos completos de respostas cortadas |
| `app/api/test_designs.py` listado como teste existente | Módulos nomeados `test_designs.py` e `test_designer.py` seguem a convenção de testes do pytest (`test_*.py`) | Renomeados para `app/api/case_designs.py` e `app/agents/case_designer.py`; `pytest.ini` com `testpaths = tests`; teste garante que só `tests/` é classificado como teste |

Repetição do mesmo pedido após as correções (`TD-e572a1f2d5bd`): `completed`
em ~1 min 5 s, 4 casos, 0 rejeitados, sem referências falsas a testes. O
modelo gerou apenas casos positivos; as lacunas apontam a falta de negativos e
de borda.

## Limites conhecidos

- Só Python; a heurística de "teste existente" procura o nome da unidade (ou o
  caminho da rota) no texto dos testes, o que não garante cobertura real.
- Requisição síncrona: cada lote leva cerca de 1–2 min em CPU. Use `paths` e
  `max_units` para limitar.
- O modelo de 4B tende a gerar poucos casos negativos e de borda (nas duas
  validações reais, 1 caso de borda e nenhum negativo em 8 casos).

## Status

**Fase 5 concluída.**
