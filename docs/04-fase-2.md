# Fase 2 — Inspeção segura de repositórios

## Objetivo

Permitir análise de um projeto autorizado com acesso somente de leitura, sem
tratar conteúdo do repositório como instrução confiável.

## Ordem planejada

1. Receber um caminho de projeto.
2. Validar o caminho contra uma allowlist explícita.
3. Identificar linguagem, framework e estrutura.
4. Listar arquivos relevantes.
5. Ignorar segredos, chaves, tokens, `.env` e arquivos sensíveis.
6. Ler documentação, configurações e testes existentes.
7. Coletar metadados Git somente para leitura.
8. Produzir um inventário com caminhos e evidências.
9. Enviar ao agente apenas resumo controlado e trechos necessários.

## Restrições

- Nenhum caminho arbitrário do sistema.
- Nenhuma escrita no repositório.
- Nenhum comando arbitrário.
- Nenhum segredo enviado ao modelo.
- Conteúdo externo é dado não confiável.
- Limites de tamanho, tempo, profundidade e quantidade de arquivos.

## Primeiros entregáveis

- `RepositoryAccessPolicy` por allowlist de raízes autorizadas.
- `RepositoryInspector` somente leitura — implementado.
- Lista de padrões sensíveis.
- Relatório de inventário.
- Testes para allowlist, exclusão de segredos e limites.

## Estado atual

- [x] Allowlist explícita; acesso negado por padrão.
- [x] Inventário de arquivos e tamanhos.
- [x] Detecção básica de linguagens e marcadores de framework.
- [x] Identificação de arquivos de teste.
- [x] Exclusão de `.env` e variações `.env.*`, chaves, certificados, tokens e
  diretórios gerados (lista completa em
  [Governança](./05-governanca-e-seguranca.md#proteção-de-segredos--implementado)).
- [x] Limite de quantidade de arquivos.
- [x] Contagem de arquivos ignorados por motivo (`skipped_breakdown`), sem
  expor nomes de arquivos sensíveis.
- [x] Endpoint `POST /repositories/inspect`.
- [x] Testes de allowlist e exclusão de segredos.
- [x] Leitura controlada de documentação, configurações e testes existentes.
- [x] Coleta de metadados Git somente para leitura.
- [x] Integração do inventário com o `QAAnalyst`.
- [x] Auditoria dos endpoints `POST /repositories/inspect` e
  `POST /repositories/analyze`, incluindo falha de leitura (`400`) e Ollama
  indisponível (`503`).

## Validação realizada

O endpoint foi testado contra `/home/esquilage/qa_orchestrator` e retornou um
inventário sem conteúdo de arquivos. O resultado identificou Python e Pytest,
listou arquivos de aplicação, testes e documentação e excluiu arquivos
sensíveis e artefatos gerados.

Nenhum comando foi executado e nenhum arquivo foi alterado durante a inspeção.

## Limites atuais

- A detecção de frameworks usa marcadores simples de nomes de arquivos.
- A redação de segredos é baseada em padrões; formatos não previstos podem
  passar.
- Metadados Git leem `HEAD` e refs soltas, mas não `packed-refs`.
- Na validação real, `qa_orchestrator` não era um repositório Git, então os
  metadados Git foram validados apenas pelos testes automatizados.

## Critérios para concluir a Fase 2

1. [x] Ler apenas arquivos permitidos, com limites de tamanho e extensão.
2. [x] Bloquear arquivos sensíveis e redigir segredos em formatos conhecidos
   antes de qualquer conteúdo chegar ao modelo.
3. [x] Coletar metadados Git sem executar comandos arbitrários ou alterar o projeto.
4. [x] Enviar ao `QAAnalyst` um inventário e trechos controlados, identificados
   como dados não confiáveis.
5. [x] Registrar no audit log caminho autorizado, resultado, quantidade de arquivos,
   arquivos ignorados, duração e status.
6. [x] Ter testes para leitura, limites, segredos, Git, integração e auditoria.

## Status

Os critérios técnicos definidos para a Fase 2 foram implementados e testados.
A persistência histórica da auditoria e uma detecção de frameworks mais completa
ficam como evolução posterior.

O conteúdo enviado ao modelo é limitado a documentação, configurações e testes,
com limite padrão de 2.000 bytes. Arquivos de implementação só entram quando
estão identificados como testes, evitando exceder o contexto do modelo local.

Quando o conteúdo ultrapassa aproximadamente 6.000 bytes por lote, o endpoint
`/repositories/analyze` divide a entrada, analisa cada lote separadamente e
faz uma consolidação final apenas dos resultados das análises. O conteúdo bruto
não é reenviado inteiro na etapa de consolidação. Por padrão, a consolidação
usa uma chamada de até 1200 tokens para reduzir o custo de inferência. O cliente
pode solicitar até três blocos fixos de 800 tokens com
`max_consolidation_blocks`: resumo e problemas; riscos e cenários;
recomendações e investigações.

## Validação final

Foi realizada uma análise real do projeto com `include_content: true`. O
endpoint retornou com sucesso:

- `request_id` da execução;
- análise consolidada sem erro `502`;
- as seis seções esperadas;
- `structured_analysis` preenchido;
- cenários, recomendações e investigações sem truncamento;
- distinção entre conteúdo documentado e evidência operacional ausente.

O processamento em CPU foi mantido com lotes intermediários reduzidos e uma
consolidação final de até 1200 tokens.

## Configuração

O acesso só é habilitado quando `REPOSITORY_ALLOWED_ROOTS` contém uma ou mais
raízes autorizadas, separadas por `:` no Fedora:

```env
REPOSITORY_ALLOWED_ROOTS=/home/esquilage/qa_orchestrator
```

Várias raízes podem ser combinadas: `/home/esquilage/qa_orchestrator:/home/esquilage/projetos`.

Sem essa configuração, o endpoint rejeita qualquer caminho.
