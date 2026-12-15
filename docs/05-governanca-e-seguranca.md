# Governança e segurança

## Autonomia controlada

O sistema pode analisar contexto, planejar tarefas e produzir recomendações.
Ações com impacto exigem aprovação humana explícita.

## Regras obrigatórias e status

| # | Regra | Status |
|---|---|---|
| 1 | Privilégio mínimo por agente. | **Parcial** — o `QAAnalyst` não tem ferramentas; execuções passam pelo `CommandExecutor` apenas com aprovação humana e allowlist. Sem permissões por agente ainda. |
| 2 | Allowlist para acesso a repositórios. | **Implementado** — `REPOSITORY_ALLOWED_ROOTS`; acesso negado por padrão. |
| 3 | Separação entre leitura e escrita. | **Implementado** — só existe leitura; nenhuma escrita é possível. |
| 4 | Aprovação para comandos, alterações, commits, pushes, PRs e deploys. | **Implementado para comandos** — aprovação por `X-Approval-Token`, de uso único e com prazo; bloqueado sem token configurado. Alterações e operações Git não existem. |
| 5 | Execução isolada quando ferramentas externas forem introduzidas. | **Parcial** — sem shell, ambiente mínimo, `HOME` temporário, `setrlimit`, timeout e grupo de processos; sem container/namespace (rede e sistema de arquivos acessíveis). |
| 6 | Exclusão de segredos antes de enviar conteúdo ao modelo. | **Implementado (por padrões)** — ver detalhes abaixo. |
| 7 | Proteção contra prompt injection em conteúdo externo. | **Parcial** — conteúdo marcado como não confiável no prompt; não há detecção ativa. |
| 8 | Registro de solicitante, agente, ferramenta, argumentos, aprovação, resultado e timestamp. | **Implementado** — persistido em SQLite (`audit_events`, `execution_requests`, `evidences`). Solicitante e aprovador são texto livre (sem autenticação). |
| 9 | Limites de CPU, memória, tempo, saída e concorrência. | **Implementado para execuções** — timeout, `RLIMIT_AS`, `RLIMIT_CPU`, `RLIMIT_FSIZE`, saída limitada e concorrência máxima. Chamadas ao modelo têm timeout e limite de tokens, sem limite de concorrência. |
| 10 | Evidências vinculadas a toda conclusão sobre execução. | **Implementado** — evidências `EV-…`; `execution_facts` determinísticos e verificação de citações (`citations_complete`) na análise. |

## Proteção de segredos — Implementado

Arquivos nunca lidos nem listados:

- `.env` e qualquer `.env.*` (exceto modelos `.env.example`, `.env.sample`,
  `.env.template`, `.env.dist`), `.envrc`;
- `.netrc`, `.pgpass`, `.npmrc`, `.pypirc`, `.htpasswd`;
- chaves SSH (`id_rsa`, `id_dsa`, `id_ecdsa`, `id_ed25519`);
- `credentials.json`, `secrets.json` e nomes contendo `secret`, `credential`
  ou `private_key`;
- extensões `.pem`, `.key`, `.p12`, `.pfx`, `.crt`, `.jks`, `.keystore`, `.kdbx`.

Redação aplicada ao conteúdo lido (`RepositoryInspector.redact_secrets`):

- atribuições cujo nome contém `password`, `passwd`, `pwd`, `secret`, `token`,
  `api_key`/`apikey`, `private_key`, `access_key` ou `credential`, em qualquer
  posição da linha e com ou sem aspas (`.env`, JSON, YAML, código);
- credenciais em URLs (`scheme://usuario:senha@host`);
- formatos conhecidos: blocos de chave privada PEM, `sk-…`, tokens GitHub
  (`ghp_`, `github_pat_` etc.), AWS `AKIA…`, Slack `xox…`, JWT e `Bearer …`.

Valores numéricos, booleanos e vazios não são redigidos, para não ocultar
limites de configuração como `OLLAMA_MAX_OUTPUT_TOKENS=1200`.

**Limite conhecido:** a redação é baseada em padrões. Segredos com nomes ou
formatos não previstos podem passar. A análise de repositório (Fase 2) não envia
arquivos de implementação ao modelo; o **Test Designer (Fase 5) envia** trechos
de funções e endpoints, redigidos e limitados a 1.500 bytes por unidade, ao
modelo local.

## Classificação de afirmações

- Fato: diretamente observado em uma fonte.
- Hipótese: interpretação que precisa de investigação.
- Recomendação: ação sugerida, não executada.
- Evidência: log, arquivo, resultado ou artefato verificável.
