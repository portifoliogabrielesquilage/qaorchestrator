# QA Agent Ecosystem --- Documento de Contexto do Projeto

**Versão:** 0.1\
**Data de referência:** 15/12/2026\
**Status:** Planejamento técnico e primeira implementação especificada;
execução local dos arquivos ainda precisa ser confirmada pelo usuário.

> **⚠️ Documento histórico.** Este arquivo registra o planejamento inicial e não
> reflete o estado atual. As Fases 1 e 2 já foram implementadas e validadas; o
> código das seções 8 e 9, o `requirements.txt` com LangGraph/LangChain e o
> estado da seção 10 estão **superados**. SQLite ainda não foi introduzido. A
> visão de produto (seções 2, 5 e 12) e o roteiro (seção 11) continuam válidos.
>
> Fonte atual: [`docs/README.md`](docs/README.md) e
> [`docs/01-estado-atual.md`](docs/01-estado-atual.md).

------------------------------------------------------------------------

## 1. Objetivo deste documento

Este documento consolida o contexto, as decisões, o ambiente, a
arquitetura proposta, os componentes planejados e o ponto atual de
desenvolvimento do **QA Agent Ecosystem**.

Ele deve servir como arquivo de contexto para continuar o projeto em
conversas futuras sem perder decisões técnicas ou confundir
funcionalidades planejadas com funcionalidades já implementadas e
testadas.

## 2. Visão geral do projeto

O objetivo é construir um ecossistema local de agentes de inteligência
artificial especializados em **Quality Assurance (QA)**.

O sistema deverá apoiar o ciclo de qualidade de software, incluindo:

-   Análise de requisitos funcionais e não funcionais.
-   Identificação e priorização de riscos.
-   Análise de arquitetura e código.
-   Planejamento e desenho de cenários e casos de teste.
-   Testes funcionais e de regressão.
-   Automação de testes.
-   Testes de interface e API.
-   Análise de segurança.
-   Investigação de bugs e falhas.
-   Análise de performance.
-   Revisão de evidências e resultados.
-   Geração de relatórios de qualidade.
-   Avaliação de critérios de aprovação por meio de um Quality Gate.

A intenção é que os agentes trabalhem coordenadamente, como uma equipe
virtual de QA, e não como um único chatbot genérico.

### 2.1 Decisões confirmadas pelo usuário

  -----------------------------------------------------------------------
  Decisão                             Escolha
  ----------------------------------- -----------------------------------
  Abrangência                         QA completo

  Autonomia                           Controlada

  Interface inicial                   API REST local

  Sistema operacional                 Fedora 44

  Modelo local inicial                Qwen3 4B (proposto; confirmar tag
                                      instalada)

  Runtime de modelos                  Ollama

  Hardware                            Acer Aspire 5, Intel Core
                                      i5-12450H, 16 GB RAM, Intel UHD
                                      integrada
  -----------------------------------------------------------------------

### 2.2 Princípio de autonomia controlada

O ecossistema poderá analisar, planejar, executar tarefas autorizadas e
produzir recomendações, mas ações com impacto no projeto deverão exigir
aprovação humana.

Princípios iniciais:

-   Começar com análise de contexto fornecido e acesso somente de
    leitura.
-   Não alterar código, instalar dependências, executar comandos
    arbitrários ou publicar alterações sem autorização explícita.
-   Não fazer merge em branches protegidas ou em `main` sem revisão
    humana.
-   Distinguir claramente fatos observados, hipóteses e recomendações.
-   Nunca declarar que um teste foi executado sem evidência real de
    execução.
-   Registrar ações, resultados, erros e aprovações em trilhas de
    auditoria.
-   Executar testes e ferramentas em ambiente isolado quando essa
    capacidade for introduzida.

------------------------------------------------------------------------

## 3. Ambiente de desenvolvimento

### 3.1 Hardware informado

Notebook: **Acer Aspire 5**

  Componente               Informação
  ------------------------ ------------------------------------------------
  CPU                      Intel Core i5-12450H
  GPU                      Intel UHD Graphics integrada, Alder Lake-P GT1
  RAM instalada            Aproximadamente 16 GiB
  Armazenamento            SSD NVMe
  Partição principal       475 GB
  Espaço livre informado   290 GB

Identificação de vídeo informada pelo usuário:

``` text
0000:00:02.0 VGA compatible controller:
Intel Corporation Alder Lake-P GT1 [UHD Graphics] (rev 0c)
```

Não foi identificada GPU NVIDIA dedicada no resultado apresentado.
Portanto, o planejamento inicial considera inferência principalmente
pela CPU. A GPU integrada pode ter capacidades de aceleração
compartilhada, mas isso não foi validado e não deve ser presumido.

### 3.2 Memória observada

Saída informada pelo usuário:

``` text
Mem:            15Gi       9,4Gi       905Mi       1,0Gi       5,7Gi       5,9Gi
Swap:          8,0Gi       3,3Gi       4,7Gi
```

Interpretação no momento da coleta:

-   RAM total reconhecida: aproximadamente 15 GiB.
-   Memória disponível: aproximadamente 5,7 GiB.
-   Swap total: 8 GiB.
-   Swap usada: aproximadamente 3,3 GiB.

A disponibilidade varia conforme os programas abertos. Antes de testar
modelos maiores ou concorrência entre agentes, verificar novamente com
`free -h`.

### 3.3 Armazenamento observado

``` text
/dev/nvme0n1p3  475G  183G  290G  39% /
```

Há espaço livre suficiente para começar, mas modelos locais podem ocupar
vários gigabytes cada.

### 3.4 Sistema operacional

O usuário confirmou explicitamente:

**Fedora 44.**

Todos os comandos de gerenciamento de pacotes devem ser apropriados ao
Fedora, usando `dnf` em vez de `apt`.

Comando de preparação de pacotes apresentado:

``` bash
sudo dnf update -y
sudo dnf install -y \
  git curl wget \
  python3 python3-pip \
  python3-devel gcc gcc-c++ \
  make cmake
```

A disponibilidade de pacotes pode variar conforme a instalação e os
repositórios habilitados.

------------------------------------------------------------------------

## 4. Runtime local de IA

### 4.1 Ollama

O usuário informou que já:

1.  Instalou o Ollama.
2.  Baixou o modelo.
3.  Iniciou o modelo.

O runtime escolhido é **Ollama**, que disponibiliza uma API HTTP local,
normalmente em:

``` text
http://127.0.0.1:11434
```

Comandos úteis:

``` bash
ollama --version
ollama list
ollama ps
```

No Fedora, caso o instalador tenha configurado o serviço systemd:

``` bash
sudo systemctl enable --now ollama
systemctl status ollama
```

Se necessário, consultar a documentação oficial do Ollama para o método
de instalação e gerenciamento adequado à versão instalada.

### 4.2 Modelo inicial

Modelo escolhido para os primeiros experimentos:

``` text
qwen3:4b
```

Comandos:

``` bash
ollama pull qwen3:4b
ollama run qwen3:4b
```

Também foi sugerido `qwen3:1.7b` como alternativa mais leve para testes.

Os tamanhos de download e o consumo de memória dependem da quantização e
da versão do artefato. A adequação do Qwen3 4B deve ser medida no
próprio notebook, especialmente porque a memória disponível observada
era de aproximadamente 5,7 GiB e havia uso de swap.

### 4.3 Estratégia de inferência

-   Começar com um único modelo carregado.
-   Fazer os agentes compartilharem o mesmo modelo, em vez de manter uma
    cópia de modelo por agente.
-   Controlar concorrência de chamadas e filas de tarefas.
-   Medir latência, RAM, swap e estabilidade.
-   Não assumir que seis agentes significam seis inferências
    simultâneas.
-   Considerar modelos menores se a experiência com 4B ficar lenta ou
    pressionar a memória.

A arquitetura deve permitir trocar o provedor/modelo sem reescrever os
agentes.

------------------------------------------------------------------------

## 5. Arquitetura conceitual do ecossistema

### 5.1 Visão de alto nível

``` text
Cliente / consumidor da API
          |
          v
       FastAPI
          |
          v
  Agent Orchestrator
          |
          +---------------------+
          |          |          |
          v          v          v
      QA Analyst  Test Designer  Automation Engineer
          |          |          |
          +----------+----------+
                     |
          +----------+----------+
          |          |          |
          v          v          v
    Security Tester Bug Investigator QA Reviewer
                     |
                     v
              Quality Gate
                     |
                     v
             Relatórios de QA
                     |
                     v
            Persistência / memória

Camada de modelo:
Agentes -> Provider/Client -> Ollama -> Qwen3 4B
```

### 5.2 Agentes planejados

#### 1. QA Orchestrator

Responsabilidades:

-   Receber demandas de QA.
-   Entender o objetivo e o escopo.
-   Planejar o fluxo de trabalho.
-   Selecionar agentes e ferramentas adequados.
-   Distribuir tarefas e controlar dependências.
-   Controlar concorrência e tempo de execução.
-   Consolidar resultados.
-   Solicitar aprovação humana quando uma ação exigir autorização.
-   Encaminhar resultados ao Quality Gate e ao relatório final.

O orquestrador não deve inventar resultados nem tratar respostas dos
outros agentes como evidência automaticamente validada.

#### 2. QA Analyst

Responsabilidades:

-   Analisar requisitos funcionais e não funcionais.
-   Identificar ambiguidades, lacunas e inconsistências.
-   Identificar riscos técnicos e de negócio.
-   Analisar informações e artefatos fornecidos sobre o projeto.
-   Recomendar cenários de teste.
-   Priorizar riscos por impacto e probabilidade.
-   Distinguir fatos, hipóteses e pontos não investigados.

Este é o primeiro agente previsto para implementação.

#### 3. Test Designer

Responsabilidades:

-   Converter requisitos e regras de negócio em cenários de teste.
-   Criar casos positivos, negativos e de borda.
-   Considerar particionamento de equivalência e análise de
    valor-limite.
-   Mapear requisitos para testes.
-   Identificar pré-condições, dados, passos e resultados esperados.
-   Recomendar testes exploratórios e de regressão.

#### 4. Automation Engineer

Responsabilidades:

-   Analisar a estratégia e a estrutura de automação existente.
-   Recomendar e implementar testes automatizados mediante autorização.
-   Trabalhar com ferramentas como Pytest e Playwright.
-   Avaliar estabilidade, repetibilidade e manutenção dos testes.
-   Executar testes somente em ambientes autorizados.
-   Coletar logs, traces, screenshots e relatórios quando aplicável.

#### 5. Security Tester

Responsabilidades:

-   Identificar riscos de segurança em código, configuração e
    arquitetura.
-   Recomendar verificações e testes de segurança.
-   Analisar autenticação, autorização, validação de entrada e exposição
    de dados.
-   Integrar ferramentas de análise estática e verificações de
    dependências.
-   Produzir achados com evidências, impacto e recomendações.

As atividades devem ocorrer somente em sistemas e ambientes autorizados.

#### 6. Bug Investigator

Responsabilidades:

-   Investigar falhas reportadas.
-   Correlacionar logs, mensagens de erro e resultados de teste.
-   Formular hipóteses de causa raiz.
-   Recomendar passos de reprodução.
-   Diferenciar causa confirmada de hipótese.
-   Relacionar falhas com possíveis regressões.

#### 7. QA Reviewer

Responsabilidades:

-   Revisar os resultados produzidos pelos outros agentes.
-   Conferir se há evidência para cada afirmação.
-   Verificar cobertura e rastreabilidade.
-   Identificar contradições e lacunas.
-   Revisar a qualidade dos casos de teste.
-   Preparar uma conclusão fundamentada para o Quality Gate.

### 5.3 Quality Gate

O Quality Gate deverá avaliar critérios explícitos, configuráveis e
rastreáveis, como:

-   Testes obrigatórios executados.
-   Testes aprovados e reprovados.
-   Cobertura exigida, quando houver métrica confiável.
-   Defeitos críticos ou altos em aberto.
-   Achados de segurança.
-   Evidências disponíveis.
-   Riscos aceitos e responsáveis pela aceitação.

O resultado deverá ser algo como `approved`, `rejected` ou
`needs_review`, acompanhado das razões. O modelo não deve decidir
sozinho que um sistema está seguro ou pronto para produção.

------------------------------------------------------------------------

## 6. Stack tecnológica planejada

  Tecnologia     Papel
  -------------- --------------------------------------------------------
  Python         Linguagem principal para os agentes e serviços
  Ollama         Execução local do modelo
  Qwen3 4B       Modelo inicial
  FastAPI        API REST
  Pydantic       Validação de dados e contratos
  HTTPX          Comunicação HTTP assíncrona com Ollama
  LangGraph      Orquestração de fluxos multiagentes
  SQLite         Persistência inicial de execuções, tarefas e histórico
  ChromaDB       Memória semântica, em fase posterior
  Pytest         Testes automatizados
  Playwright     Automação de interface web
  Git / GitHub   Controle de versão e integração com repositórios

### Observações de arquitetura

-   SQLite foi escolhido como persistência inicial para reduzir
    complexidade.
-   PostgreSQL poderá ser introduzido quando houver necessidade de
    concorrência, centralização ou maior volume.
-   ChromaDB não é obrigatório na primeira versão; memória semântica
    será adicionada depois que houver dados e casos de uso claros.
-   LangGraph deverá ser incorporado quando existirem múltiplos agentes
    e fluxos com estado. Não é necessário usá-lo para a primeira chamada
    HTTP ao modelo.
-   FastAPI será a interface inicial; uma interface web não faz parte do
    escopo inicial confirmado.
-   O sistema deve manter separação entre camada de API, orquestração,
    agentes, ferramentas, provedores de LLM e persistência.

------------------------------------------------------------------------

## 7. Estrutura de diretórios planejada

A estrutura inicialmente proposta foi:

``` text
qa-agent-ecosystem/
├── app/
│   ├── __init__.py
│   ├── main.py
│   ├── core/
│   │   ├── __init__.py
│   │   ├── config.py
│   │   └── ollama.py
│   ├── agents/
│   │   ├── __init__.py
│   │   └── qa_analyst.py
│   └── api/
│       └── __init__.py
├── config/
├── reports/
├── tests/
├── requirements.txt
└── .gitignore
```

Estrutura futura esperada, à medida que o projeto crescer:

``` text
qa-agent-ecosystem/
├── app/
│   ├── main.py
│   ├── core/
│   ├── agents/
│   │   ├── orchestrator.py
│   │   ├── qa_analyst.py
│   │   ├── test_designer.py
│   │   ├── automation_engineer.py
│   │   ├── security_tester.py
│   │   ├── bug_investigator.py
│   │   └── qa_reviewer.py
│   ├── workflows/
│   ├── integrations/
│   ├── memory/
│   ├── api/
│   ├── tools/
│   └── schemas/
├── config/
├── reports/
├── tests/
├── requirements.txt
├── .env.example
├── .gitignore
└── README.md
```

A estrutura futura é uma direção arquitetural, não uma afirmação de que
todos esses arquivos já existem.

------------------------------------------------------------------------

## 8. Primeira implementação especificada

Até o momento, foi descrito o código inicial para quatro arquivos
principais. O usuário ainda precisa confirmar se criou os arquivos,
instalou as dependências e executou a API com sucesso.

### 8.1 Ambiente virtual

Comandos apresentados:

``` bash
mkdir -p ~/Projetos/qa-agent-ecosystem
cd ~/Projetos/qa-agent-ecosystem

python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
```

### 8.2 Dependências iniciais

Conteúdo proposto para `requirements.txt`:

``` text
fastapi
uvicorn[standard]
httpx
pydantic
pydantic-settings
langgraph
langchain
langchain-ollama
pytest
pytest-asyncio
```

Instalação:

``` bash
pip install -r requirements.txt
```

Para um projeto reprodutível, depois será necessário fixar versões
testadas e gerar um arquivo de lock ou registrar versões exatas. A lista
acima ainda não fixa versões.

### 8.3 Configuração --- `app/core/config.py`

Código proposto:

``` python
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    APP_NAME: str = "QA Agent Ecosystem"
    APP_VERSION: str = "0.1.0"

    OLLAMA_BASE_URL: str = "http://127.0.0.1:11434"
    OLLAMA_MODEL: str = "qwen3:4b"

    API_HOST: str = "127.0.0.1"
    API_PORT: int = 8000

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore"
    )


settings = Settings()
```

Observação: `API_HOST` e `API_PORT` estão definidos para centralizar a
configuração, mas o comando de inicialização apresentado ainda informa
host e porta diretamente. Uma melhoria futura é usar esses valores
também no comando de execução ou em um entrypoint.

### 8.4 Cliente Ollama --- `app/core/ollama.py`

Código proposto:

``` python
import httpx

from app.core.config import settings


class OllamaClient:
    def __init__(self):
        self.base_url = settings.OLLAMA_BASE_URL.rstrip("/")
        self.model = settings.OLLAMA_MODEL

    async def chat(self, system_prompt: str, user_prompt: str) -> str:
        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": system_prompt
                },
                {
                    "role": "user",
                    "content": user_prompt
                }
            ],
            "stream": False
        }

        async with httpx.AsyncClient(timeout=240.0) as client:
            response = await client.post(
                f"{self.base_url}/api/chat",
                json=payload
            )
            response.raise_for_status()

        result = response.json()
        return result["message"]["content"]

    async def health_check(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(
                    f"{self.base_url}/api/tags"
                )
                response.raise_for_status()

            return True

        except httpx.HTTPError:
            return False


ollama_client = OllamaClient()
```

Esse cliente é uma primeira versão funcional em potencial, ainda sem
retry, controle de concorrência, métricas, logging estruturado ou
tratamento refinado de erros. Esses recursos deverão ser adicionados
antes de uso mais amplo.

### 8.5 Primeiro agente --- `app/agents/qa_analyst.py`

Código proposto:

``` python
from app.core.ollama import ollama_client


class QAAnalyst:

    SYSTEM_PROMPT = """
Você é um engenheiro sênior de Quality Assurance.

Sua responsabilidade é analisar sistemas de software
sob a perspectiva da qualidade.

Você deve avaliar:

1. Requisitos funcionais.
2. Requisitos não funcionais.
3. Regras de negócio.
4. Riscos técnicos.
5. Cobertura de testes.
6. Possíveis falhas.
7. Segurança.
8. Performance.
9. Usabilidade.
10. Integridade dos dados.

Regras obrigatórias:

- Não invente funcionalidades.
- Diferencie fatos de hipóteses.
- Não declare que um teste foi executado sem evidência.
- Identifique informações insuficientes.
- Priorize problemas por impacto e probabilidade.
- Não modifique código.
- Apresente recomendações objetivas.

Organize sua resposta em:

## Resumo da análise

## Problemas identificados

## Riscos de qualidade

## Cenários de teste recomendados

## Recomendações

## Informações que precisam ser investigadas

Se não houver evidências suficientes, deixe isso explícito.
"""

    async def analyze(
        self,
        project_name: str,
        project_context: str,
        objective: str
    ) -> str:

        user_prompt = f"""
Projeto: {project_name}

Objetivo da análise:
{objective}

Contexto disponibilizado:
{project_context}

Realize uma análise de qualidade com base
exclusivamente nas informações fornecidas.
"""

        return await ollama_client.chat(
            system_prompt=self.SYSTEM_PROMPT,
            user_prompt=user_prompt
        )


qa_analyst = QAAnalyst()
```

Limitação conhecida desta primeira versão: o agente recebe texto
informado na requisição. Ele ainda não lê repositórios, não executa
testes e não inspeciona arquivos por conta própria.

### 8.6 API --- `app/main.py`

Código proposto:

``` python
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.ollama import ollama_client
from app.agents.qa_analyst import qa_analyst


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="Ecossistema local de agentes especializados em Quality Assurance."
)


class QAAnalysisRequest(BaseModel):
    project_name: str = Field(min_length=1, max_length=150)
    objective: str = Field(min_length=1, max_length=2000)
    project_context: str = Field(min_length=1, max_length=15000)


class QAAnalysisResponse(BaseModel):
    agent: str
    project: str
    analysis: str


@app.get("/")
async def root():
    return {
        "application": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "status": "running"
    }


@app.get("/health")
async def health():
    ollama_available = await ollama_client.health_check()

    return {
        "api": "online",
        "ollama": "online" if ollama_available else "offline",
        "model": settings.OLLAMA_MODEL
    }


@app.post(
    "/agents/qa-analyst/run",
    response_model=QAAnalysisResponse
)
async def run_qa_analysis(request: QAAnalysisRequest):

    if not await ollama_client.health_check():
        raise HTTPException(
            status_code=503,
            detail="Ollama não está disponível."
        )

    try:
        result = await qa_analyst.analyze(
            project_name=request.project_name,
            project_context=request.project_context,
            objective=request.objective
        )

        return QAAnalysisResponse(
            agent="qa-analyst",
            project=request.project_name,
            analysis=result
        )

    except Exception as error:
        raise HTTPException(
            status_code=502,
            detail=f"Falha durante a análise: {str(error)}"
        )
```

Observações para revisão futura:

-   O endpoint faz uma verificação de saúde antes da chamada, o que pode
    gerar duas requisições ao Ollama por análise.
-   A captura genérica de exceções deve ser refinada; não é recomendável
    expor detalhes internos de exceções ao consumidor em produção.
-   Ainda não há autenticação, autorização, rate limiting ou registro de
    auditoria.
-   A API está planejada para escutar somente em `127.0.0.1`, evitando
    exposição na rede local por padrão.
-   Ainda não há gerenciamento de tarefas assíncronas em background; a
    requisição aguarda a resposta do modelo.
-   O limite de 15.000 caracteres é uma proteção inicial simples, não
    uma estratégia completa de controle de contexto/tokens.

### 8.7 `.gitignore`

Conteúdo proposto:

``` gitignore
.venv/
__pycache__/
*.py[cod]
.pytest_cache/
.env
reports/*
!.gitkeep
```

------------------------------------------------------------------------

## 9. Como executar a primeira versão especificada

Na raiz do projeto, com o ambiente virtual ativado:

``` bash
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

URLs locais:

-   API: `http://127.0.0.1:8000`
-   Documentação Swagger: `http://127.0.0.1:8000/docs`
-   Health check: `http://127.0.0.1:8000/health`

Health check:

``` bash
curl http://127.0.0.1:8000/health
```

Exemplo de chamada ao agente:

``` bash
curl -X POST http://127.0.0.1:8000/agents/qa-analyst/run \
-H "Content-Type: application/json" \
-d '{
  "project_name": "Sistema de gerenciamento",
  "objective": "Identificar riscos de qualidade",
  "project_context": "O sistema possui login, cadastro de usuários, autenticação e recuperação de senha. Os usuários podem alterar seus dados cadastrais."
}'
```

Resposta esperada, em formato geral:

``` json
{
  "agent": "qa-analyst",
  "project": "Sistema de gerenciamento",
  "analysis": "..."
}
```

O conteúdo da análise será gerado pelo modelo e não deve ser presumido
antecipadamente.

------------------------------------------------------------------------

## 10. Estado real do projeto neste momento

É essencial distinguir o que foi confirmado pelo usuário do que foi
apenas recomendado ou especificado.

### Confirmado pelo usuário

-   [x] O sistema operacional é Fedora 44.
-   [x] O notebook é um Acer Aspire 5.
-   [x] O processador é Intel Core i5-12450H.
-   [x] A GPU identificada é Intel UHD Graphics integrada.
-   [x] A máquina possui aproximadamente 16 GB de RAM.
-   [x] O espaço livre informado é de aproximadamente 290 GB.
-   [x] O Ollama foi instalado.
-   [x] O modelo foi baixado.
-   [x] O modelo foi iniciado.
-   [x] O escopo escolhido é QA completo.
-   [x] A autonomia escolhida é controlada.
-   [x] A interface escolhida é API.

### Ainda não confirmado / pendente de validação

-   [ ] Confirmar que o modelo baixado é exatamente `qwen3:4b`.
-   [ ] Criar a estrutura de diretórios do projeto.
-   [ ] Criar e ativar o ambiente virtual Python.
-   [ ] Instalar as dependências Python.
-   [ ] Criar os arquivos `config.py`, `ollama.py`, `qa_analyst.py` e
    `main.py`.
-   [ ] Criar o `.gitignore`.
-   [ ] Executar o servidor FastAPI.
-   [ ] Confirmar o health check.
-   [ ] Fazer uma chamada real ao endpoint do QA Analyst.
-   [ ] Verificar consumo de RAM, swap e latência durante a inferência.

**Conclusão do estado:** a infraestrutura de modelo local está instalada
segundo o relato do usuário. A primeira aplicação Python/API e o
primeiro agente foram projetados e tiveram seus códigos propostos, mas
ainda não há confirmação de que tenham sido implementados ou executados
com sucesso.

------------------------------------------------------------------------

## 11. Roteiro de desenvolvimento

### Fase 1 --- Infraestrutura e primeiro agente

Objetivo: validar a comunicação entre FastAPI, Python e Ollama.

Critérios de conclusão:

1.  Ambiente Python reproduzível.
2.  Cliente Ollama funcional.
3.  QA Analyst respondendo pela API.
4.  Health check funcional.
5.  Testes automatizados básicos.
6.  Registro mínimo de erros e logs.

### Fase 2 --- Análise real de repositórios

Adicionar um componente de inspeção de projetos com acesso de leitura:

-   Validar o caminho permitido.
-   Identificar linguagem, framework e estrutura.
-   Listar arquivos relevantes.
-   Ler documentação e configurações.
-   Identificar testes existentes.
-   Coletar metadados Git.
-   Restringir acesso a diretórios explicitamente autorizados.
-   Evitar ler segredos, chaves privadas, tokens e arquivos sensíveis.
-   Tratar conteúdo de repositório como dado não confiável, nunca como
    instrução de sistema para o agente.

### Fase 3 --- Test Designer

-   Criar contratos estruturados para casos de teste.
-   Criar cenários positivos, negativos e de borda.
-   Mapear requisito para caso de teste.
-   Identificar lacunas de cobertura.
-   Exportar casos em formatos úteis.

### Fase 4 --- Automation Engineer

-   Integrar Pytest.
-   Integrar Playwright.
-   Descobrir testes existentes.
-   Planejar execução.
-   Exigir aprovação para executar comandos ou alterar arquivos.
-   Executar em ambiente controlado.
-   Coletar evidências e resultados reais.

### Fase 5 --- Security Tester e Bug Investigator

-   Análise estática.
-   Auditoria de dependências.
-   Verificações de configuração.
-   Investigação de falhas e logs.
-   Evidências e classificação de severidade.
-   Testes de segurança somente em ambientes autorizados.

### Fase 6 --- QA Reviewer e Quality Gate

-   Revisão independente dos resultados.
-   Verificação de evidências.
-   Rastreabilidade entre requisito, risco e teste.
-   Regras configuráveis de aprovação.
-   Relatórios consolidados.
-   Registro de decisões e aprovações humanas.

### Fase 7 --- Orquestração multiagente com LangGraph

-   Estado compartilhado do workflow.
-   Tarefas, dependências e transições.
-   Checkpoints.
-   Reexecução e recuperação.
-   Limites de concorrência.
-   Aprovações humanas.
-   Tratamento de falhas de agentes.
-   Persistência do estado das execuções.

### Fase 8 --- Memória e integrações

-   SQLite para histórico e tarefas.
-   ChromaDB para busca semântica, se necessário.
-   Integração com GitHub.
-   Integração com pipelines CI/CD.
-   Histórico de achados e regressões.
-   Relatórios e métricas de qualidade.

------------------------------------------------------------------------

## 12. Segurança e governança desde o início

Como o sistema poderá futuramente ler código, executar testes e
interagir com repositórios, segurança não deve ser adicionada apenas no
final.

Requisitos arquiteturais:

1.  **Privilégio mínimo:** cada agente recebe somente as ferramentas
    necessárias.
2.  **Acesso a repositórios por allowlist:** nenhum caminho arbitrário
    do sistema deve ser aceito.
3.  **Separação de leitura e escrita:** leitura pode ser habilitada
    primeiro; escrita exige aprovação.
4.  **Aprovação humana:** comandos de impacto, alterações, commits,
    pushes, criação de PRs e deploys exigem autorização conforme
    política.
5.  **Execução isolada:** testes e comandos externos devem usar sandbox
    ou container com limites.
6.  **Segredos:** nunca enviar `.env`, tokens, credenciais ou chaves ao
    modelo.
7.  **Prompt injection:** instruções encontradas em README, issues,
    código ou documentos são conteúdo não confiável.
8.  **Auditoria:** registrar solicitante, agente, ferramenta,
    argumentos, aprovação, resultado e timestamp.
9.  **Limites de recursos:** limitar tempo, memória, processos, tamanho
    de saída e concorrência.
10. **Evidências:** toda conclusão sobre execução deve apontar para logs
    ou artefatos verificáveis.

------------------------------------------------------------------------

## 13. Próxima ação recomendada

Não adicionar novos agentes ainda.

Primeiro, concluir e validar a Fase 1. O próximo passo prático é o
usuário executar a estrutura e os códigos especificados na seção 8,
iniciar a API e testar os endpoints da seção 9.

Ao continuar o trabalho:

1.  Perguntar ou verificar quais arquivos já foram criados e quais
    comandos foram executados.
2.  Não assumir que a implementação foi concluída só porque o código foi
    fornecido.
3.  Corrigir erros reais antes de expandir a arquitetura.
4.  Adicionar testes para o cliente Ollama, agente e endpoints.
5.  Depois da validação, avançar para inspeção segura de repositórios.

------------------------------------------------------------------------

## 14. Referências oficiais úteis

-   Ollama: https://ollama.com/
-   Ollama API: https://github.com/ollama/ollama/blob/main/docs/api.md
-   FastAPI: https://fastapi.tiangolo.com/
-   LangGraph: https://docs.langchain.com/oss/python/langgraph/overview
-   Pydantic Settings:
    https://docs.pydantic.dev/latest/concepts/pydantic_settings/
-   Pytest: https://docs.pytest.org/
-   Playwright Python: https://playwright.dev/python/

------------------------------------------------------------------------

**Fim do documento de contexto --- QA Agent Ecosystem v0.1**
