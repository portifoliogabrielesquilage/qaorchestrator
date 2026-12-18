# Fase 7b — Security Tester

## Objetivo

Apontar riscos de segurança no repositório analisado **sem executar nada**
(decisão de 15/12/2026), com achados rastreáveis a `arquivo:linha`, casos de
teste de segurança para o Automation Engineer e efeito no Quality Gate.

## Decisões de escopo (alinhadas com o usuário em 18/12/2026)

| Tema | Decisão |
|---|---|
| Alvo | Código (padrões de risco), rotas e autorização, dependências. Configuração (DEBUG, `.env` versionado) ficou fora |
| Saída | Relatório + casos de teste de segurança (desenho `TD-…` pronto para o Automation Engineer) |
| Papel do modelo | **Regras encontram, IA explica**: o modelo só faz triagem dos achados; não procura vulnerabilidades novas |
| Quality Gate | Integrado: achado crítico aberto → FAIL; alto aberto → INCONCLUSIVE |

## Fluxo

```text
repositório (allowlist) -> inventário da Fase 2 (sem .env, chaves, testes, tests/generated)
  -> AST de cada .py (nada é importado nem executado)
       regras de código, rotas/autenticação (FastAPI), CORS
  -> requirements*.txt e pyproject.toml (sem lockfile)
  -> achados SF-001… ordenados por severidade (evidência redigida)
  -> triagem pelo modelo (opcional): lotes de 3, mais graves primeiro,
     trecho numerado ±8 linhas, JSON Schema com finding_id restrito
  -> casos de segurança por modelo fixo para achados em rotas -> desenho TD-…
  -> SQLite (security_scans) + auditoria
```

## Regras

| Regra | Severidade | Detecção |
|---|---|---|
| `code-injection` | crítica | `eval`/`exec` com argumento não constante |
| `command-injection` | crítica (média se o comando é constante) | `subprocess.*(shell=True)`, `os.system`/`os.popen` com argumento não constante |
| `sql-injection` | alta | `execute`/`executemany`/`executescript`/`raw`/`text()` com f-string, `%`, `+` ou `.format()` |
| `unsafe-deserialization` | alta | `pickle`/`marshal`/`dill`/`shelve`, `yaml.load` sem SafeLoader |
| `jwt-verification-disabled` | alta | `jwt.decode` com `verify_signature: False` |
| `hardcoded-secret` | alta | nome sensível (password, token, api_key…) com texto fixo, ou formato conhecido de token/URL com credencial |
| `path-traversal` | alta | `open`/`FileResponse`/`send_file`/`os.remove`… em rota, com parâmetro da rota no caminho |
| `route-without-auth` | alta (escrita) / média (leitura) | rota sem `Depends`/`Security` de autenticação, quando o projeto autentica outras rotas |
| `no-authentication` | média | nenhuma rota autenticada no projeto (um único achado, sem ruído por rota) |
| `cors-wildcard` | alta com `allow_credentials` / média | `CORSMiddleware` com `allow_origins=["*"]` |
| `upload-without-size-limit` | média | parâmetro `UploadFile` sem comparação de tamanho nem 413 na rota |
| `tls-verification-disabled` | média | `verify=False` |
| `insecure-temp-file` | média | `tempfile.mktemp` |
| `weak-hash` | baixa | `hashlib.md5`/`sha1` sem `usedforsecurity=False` |
| `unpinned-dependency` | baixa | dependência sem `==` (um achado por arquivo); `pyproject.toml` com lockfile não conta |

Autenticação é reconhecida por `Depends(x)`/`Security(x)` cujo alvo tem nome
de autenticação (`get_current_user`, `verify_token`, `require_admin`…), no
parâmetro, no decorador, no `APIRouter(dependencies=…)`, no
`FastAPI(dependencies=…)` ou no `include_router(…, dependencies=…)` de um
módulo resolvível. Rotas cujo último segmento é `health`, `docs`, `login`,
`token`, `register`, `status`… são públicas por natureza.

## Segurança do próprio agente

- Evidência de `hardcoded-secret` nunca reproduz a linha: só `nome = <REDACTED_SECRET>`.
- Trechos enviados ao modelo e respostas dele passam por `redact_secrets`.
- **Correção encontrada nesta fase:** `redact_secrets` não cobria atribuição
  anotada (`chave: str = "valor"`): trocava o tipo e mantinha o valor. Isso
  também afetava o conteúdo enviado ao QA Analyst. Corrigido no regex do
  inspector, com teste.
- Código e respostas do modelo são dados não confiáveis; o modelo não decide
  severidade nem veredito.

## Casos de teste

Gerados de **modelos fixos** (não pelo modelo de linguagem) para achados que
estão dentro de uma rota, com `type: "seguranca"`, `security_finding_id` e
`rule`. O desenho fica em `test_designs` com `source: "security-tester"` e
pode ser passado ao `POST /automation-proposals`.

| Regra | Caso |
|---|---|
| `sql-injection` | parâmetro = `' OR '1'='1` → sem 500 e sem registros extras |
| `path-traversal` | parâmetro = `../../../../etc/passwd` → 400/404, sem conteúdo do arquivo |
| `route-without-auth` | requisição sem credenciais → 401/403 |
| `upload-without-size-limit` | arquivo de 11 MB em memória → 413/400 |
| `cors-wildcard` | `Origin` não autorizada → sem `Access-Control-Allow-Origin` |

Regras de código fora de rota (eval, pickle, segredos…) não geram caso: um
teste com payload de execução de código seria perigoso e o risco já está no
relatório.

## Quality Gate (`qg-2`)

`POST /qa-runs` aceita `security_scan_id` (precisa ser do mesmo repositório;
senão 400). O gate lê a análise **na hora da avaliação**, então descartes
feitos depois da criação da sessão contam.

| Situação | Efeito |
|---|---|
| Achado **crítico** aberto | `FAIL` (`security_critical`) |
| Achado **alto** aberto | `INCONCLUSIVE` (`security_review`), salvo se já houver FAIL |
| Análise apontada não encontrada | `INCONCLUSIVE` (`security_scan_missing`) |
| Médio e baixo | só no resumo `quality_gate.security.open_by_severity` |

"Aberto" = não descartado por humano. A triagem do modelo (provável / possível
falso positivo) **não** altera o gate. Para tirar um achado do gate, um humano
usa `POST /security-scans/{id}/findings/{fid}/dismiss` com `X-Approval-Token`
e motivo; o descarte vai para a auditoria (`security_finding_dismissed`).

## Endpoints

| Método | Caminho | Descrição |
|---|---|---|
| POST | `/security-scans` | Varredura (+ triagem e casos, opcionais). 201; 403 fora da allowlist; 400 caminho inválido; 503 Ollama indisponível com triagem ligada |
| GET | `/security-scans` | Lista com contagem por severidade |
| GET | `/security-scans/{id}` | Análise completa |
| GET | `/security-scans/{id}/report` | Relatório Markdown |
| POST | `/security-scans/{id}/findings/{fid}/dismiss` | Descarte humano (token); 409 se já descartado |

Opções do POST: `paths`, `triage` (padrão `true`), `max_triage` (padrão 9,
máx. 30), `generate_cases` (padrão `true`).

## Validação realizada (18/12/2026)

Alvo: `eclipsee_backend` (27 arquivos, 26 rotas), modelo `qwen3:4b-instruct` em CPU.
Nada foi gravado no repositório analisado.

**Regras (segundos, sem modelo):** 8 achados, sendo 4 altos, 2 médios e 2 baixos.

| Achado | Avaliação manual |
|---|---|
| `hardcoded-secret` em `app/config.py:24` (chave de API com valor padrão fixo) | Real |
| `sql-injection` em `scripts/migrate_sqlite_to_postgres.py:44` e `:103` | Padrão real (f-string em SQL), mas os valores vêm do próprio script (baixo risco) |
| `hardcoded-secret` em `scripts/migrate_sqlite_to_postgres.py:125` (URL com senha como padrão) | Real |
| `no-authentication` (nenhuma das 26 rotas autentica) | Real; relevante se a API sair da máquina local |
| `upload-without-size-limit` em `POST /api/dictionaries/import` | Real: o arquivo é lido inteiro sem checar tamanho |
| `unpinned-dependency` em `requirements.txt` e `requirements-dev.txt` | Real |

**Triagem (rodadas):**

| Rodada | Configuração | Resultado |
|---|---|---|
| 1 | lotes de 3, 900 tokens | 1 lote com JSON cortado (3 achados sem triagem); 6,8 min |
| 2 | lotes de 2, 1.200 tokens, nova tentativa por achado | 8/8 triados (um lote cortado refeito achado a achado); 7,5 min |

Classificações coerentes: segredos e upload como "provável"; o SQL do
script de migração como "incerto", observando que o valor não parece vir de
fora; "nenhuma autenticação" como "incerto".

**Limitação do modelo:** mesmo com a regra no prompt, as correções sugeridas
inventaram APIs e versões: `File(max_size=…)` não existe no FastAPI, números de
versão foram chutados e houve parâmetros SQL para nomes de tabela, que não
funcionam. Por isso: (a) a triagem é rotulada como opinião e não altera nada;
(b) achados sem trecho de código (`unpinned-dependency`, `no-authentication`)
deixaram de ir para a triagem e ficam com a recomendação determinística.

**Cadeia até o teste:** o achado de upload virou o caso TC-001 (`TD-…`), e o
Automation Engineer gerou `test_tc_001`: `with TestClient(app)`, arquivo de
11 MB em memória, campos do formulário e `assert status_code == 413`. O teste
falha no código atual de propósito: documenta a vulnerabilidade até a correção.

**Teste manual pela API (curl):** análise com e sem triagem, relatório e
descarte do SF-004 com token funcionaram. A triagem chamou o SF-004 (URL com
senha) de "possível falso positivo" porque via só `<REDACTED_SECRET>` e
concluía que o valor "não aparecia". Correção: o prompt agora explica que o
marcador substitui um valor literal que existe no código. Depois disso, o
mesmo achado saiu como "provável", com o raciocínio correto. A evidência de
URL com credencial passou a ser `URL com credencial embutida: <REDACTED_SECRET>`.

Suíte: 172 testes.

## Limites conhecidos

- SQL montado numa variável antes do `execute()` não é rastreado.
- Rotas/autenticação só para FastAPI; Flask e Django não são cobertos.
- Dependências: só ausência de pin; não há consulta a base de CVEs (sem rede).
- Upload: a checagem de limite é heurística (comparação com size/len/max/limit
  ou 413 no corpo da rota).
- A triagem cobre até 30 achados por análise (padrão 9) para caber no tempo de CPU.

## Status

**Security Tester concluído.** Fase 7 encerrada.
