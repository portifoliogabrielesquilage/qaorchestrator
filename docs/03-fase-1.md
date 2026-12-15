# Fase 1 — API e QA Analyst

## Objetivo

Validar a comunicação entre FastAPI, Python e Ollama por meio de um único
agente que recebe contexto textual fornecido na requisição.

## Escopo

- Receber projeto, objetivo e contexto.
- Consultar o Ollama.
- Retornar uma análise de QA.
- Informar indisponibilidade do Ollama.
- Testar a API sem depender de um modelo real.

## Fora do escopo

- Leitura automática de repositórios.
- Execução de comandos ou testes.
- Escrita em arquivos.
- Multiagentes e LangGraph.
- Banco de dados e interface web.

## Contrato comportamental

O agente deve usar português brasileiro; separar `FATO OBSERVADO`, `HIPÓTESE`,
`INFORMAÇÃO AUSENTE` e `RECOMENDAÇÃO`; usar `Risco identificado` somente com
evidência explícita; usar `Risco a investigar` para possibilidades não
confirmadas; usar impacto e probabilidade `não determinável` sem evidência; e
marcar cenários como `recomendado, não executado`.

## Critérios de conclusão

- [x] Ambiente virtual, dependências, cliente Ollama, API e agente.
- [x] Testes automatizados básicos passando.
- [x] Chamada real ao endpoint validada.
- [x] Resposta estruturada com Pydantic.
- [x] Logs e auditoria mínimos.
- [x] Métricas básicas de desempenho.
- [x] Versões fixadas em `requirements.lock`.

## Status

**Fase 1 encerrada.** A API, o agente, o contrato estruturado, os testes,
auditoria mínima, métricas e o ambiente reproduzível foram implementados.
