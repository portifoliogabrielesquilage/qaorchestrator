# Fase 7 — Bug Investigator

## Objetivo

Investigar uma falha **relatada pelo QA** e propor hipóteses de causa raiz
fundamentadas no código e no histórico do repositório, separando fato de
hipótese. O sistema não executa nada (decisão de 15/12/2026, ver
`07-decisoes-tecnicas.md`).

O Security Tester, também da Fase 7, está documentado em [14-fase-7b.md](./14-fase-7b.md).

## Decisões de escopo (alinhadas com o usuário em 16/12/2026)

| Tema | Decisão |
|---|---|
| Entrada | Descrição em texto, saída de teste que falhou e trecho de log (ao menos um) |
| Histórico | Sim: `git log` dos arquivos envolvidos, somente leitura |
| Saída | Relatório em seções de texto, como o QA Analyst |
| Caso de regressão | Só sugerido no relatório; a ligação com o Automation Engineer fica para a fase de orquestração |

## Fluxo

```text
relato do QA (descrição, saída de teste, log)
  -> limpeza: cores de terminal, redação de segredos, limite de tamanho
     (saída e log preservam o FIM, onde ficam erro e traceback)
  -> localização:
       traceback Python (File "...", line N) -> último quadro primeiro
       caminho:linha (pytest, linters, outras linguagens)
       sem nenhum dos dois: funções/classes e rotas citadas no texto
       (rota exata vence rota parametrizada)
     caminhos de container/outra máquina resolvidos pelo sufixo;
     só arquivos do inventário (bibliotecas, segredos e ignorados ficam fora)
  -> trechos numerados (função que contém a linha; símbolo citado: a partir
     da definição), até 5 trechos / 4,5 KB
  -> git log dos arquivos (sem autor), até 10 commits
  -> BugInvestigator (7 seções) -> checagem de citações -> SQLite + auditoria
```

## Segurança

- Relato, logs, código e assuntos de commit são marcados como **dado não
  confiável** no prompt.
- Segredos são redigidos na entrada, no código e nos assuntos de commit.
- `git log` roda sem shell, com timeout, sem configuração global/sistema e com
  `log.showSignature`, pager e `core.fsmonitor` desligados: a configuração do
  próprio repositório não consegue fazer o git executar programas.
- O autor dos commits não é coletado.

## Checagem de citações

O modelo cita código como `[código: arquivo:linha]` e commits como
`[commit: hash]`. Cada citação é conferida contra o contexto entregue:
arquivo e linha precisam estar dentro de um trecho; o hash, entre os commits
coletados. O resultado fica em `citation_check` (citações inválidas, seções
ausentes, se as hipóteses citam código). O relatório Markdown mostra um aviso
quando há citação inválida.

## Endpoints

| Método | Caminho | Descrição |
|---|---|---|
| `POST` | `/bug-investigations` | Investiga (`repository_path`, `requested_by`, `description`, `test_output`, `logs`) |
| `GET` | `/bug-investigations` | Lista |
| `GET` | `/bug-investigations/{id}` | Investigação completa (localizações, trechos, commits, relatório, checagem) |
| `GET` | `/bug-investigations/{id}/report` | Relatório em Markdown |

Erros: `422` sem nenhum campo de relato, `403` repositório fora da allowlist,
`404` inexistente, `503` Ollama indisponível, `502` falha do modelo.
Auditoria: `operation = bug_investigation`. IDs: `BI-…`.

## Validação realizada (16/12/2026)

Repositório `eclipsee_backend`. Relato só em texto: "importar um arquivo
binário em `POST /api/dictionaries/import` não retorna o erro 400 de
codificação; cria dicionário com termos ilegíveis" (bug real encontrado na
demonstração da Fase 6).

| Rodada | Contexto coletado | Resultado |
|---|---|---|
| 1 (`BI-2d6cdb78fdb3`, 7 min 47 s) | 3 rotas: a rota parametrizada `/{dictionary_id}` casou com `import`; trecho de `import_dictionary` cortado antes do `decode` | Causa errada ("não há decodificação no código") |
| 2 (`BI-1cd3606b1641`, 4 min 29 s), após corrigir a localização | Só `import_dictionary`, linhas 175–204, com `decode("utf-8-sig")` e fallback `latin-1` | Localizou o trecho certo (linhas 184–189) e o mecanismo (erro 400 só se as duas decodificações falharem); 4 citações, todas válidas; 7 seções |

Limite observado: o modelo de 4B não chegou à causa exata — `latin-1` aceita
qualquer sequência de bytes, então nunca falha e o 400 é inalcançável. Ele
tratou como hipótese que a decodificação "pode falhar mas o erro não é
propagado". O relatório aponta o lugar certo para um humano confirmar.

## Critérios de conclusão

- [x] Entrada por descrição, saída de teste e log, com redação de segredos.
- [x] Localização determinística (traceback, caminho:linha, símbolos e rotas).
- [x] Histórico Git somente leitura e protegido contra execução.
- [x] Relatório em sete seções com fato × hipótese e confiança.
- [x] Checagem determinística de citações de código e commit.
- [x] Persistência, auditoria, endpoints e testes automatizados.
- [x] Validação real com repositório externo.

## Limites conhecidos

- Localização por nome ou rota depende de o relato citar o símbolo ou a rota;
  só código Python é extraído por AST (outras linguagens: janela de linhas).
- A checagem confirma que a citação existe, não que a hipótese esteja certa.
- ~4–8 min por investigação em CPU.

## Status

**Bug Investigator concluído.** Security Tester: concluído (ver `14-fase-7b.md`).
