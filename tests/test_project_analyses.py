import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.llm import LLMError
from app.main import app, repository_inspector
from app.project_analysis.chunking import ChunkLimits, build_chunks, categorize, read_project_files
from app.project_analysis.service import parse_chunk_response, render_report, select_scope
from app.project_analysis.suite_audit import audit_test_suite
from app.project_analysis.synthesis import SynthesisLimits, check_synthesis_citations, run_synthesis
from app.project_analysis.verification import verify_finding
from app.repositories.inspector import RepositoryInspector

ROUTES = '''from fastapi import APIRouter, Depends

router = APIRouter(prefix="/itens")


@router.get("/{item_id}")
def obter_item(item_id: int):
    return {"id": item_id}


@router.post("/")
def criar_item(dados: dict):
    return dados
'''


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "app").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "app" / "routes.py").write_text(ROUTES, encoding="utf-8")
    (root / "app" / "config.py").write_text('DB_PASSWORD = "segredo-real"\nDEBUG = True\n', encoding="utf-8")
    (root / "tests" / "test_routes.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (root / "requirements.txt").write_text("fastapi==0.135.3\nhttpx\n", encoding="utf-8")
    (root / "README.md").write_text("# Itens\nAPI de itens.\n", encoding="utf-8")
    (root / "logo.png").write_bytes(b"\x89PNG")
    repository_inspector.allowed_roots = [root]
    return root


def client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# --- divisão em pedaços -------------------------------------------------------------


def test_files_are_categorized_and_generated_or_binary_files_skipped() -> None:
    assert categorize("requirements-dev.txt") == "dependencias"
    assert categorize("pyproject.toml") == "dependencias"
    assert categorize("app/main.py") == "codigo"
    assert categorize("tests/test_main.py") == "testes"
    assert categorize("tests/fixtures/dados.json") is None
    assert categorize("README.md") == "readme"
    assert categorize("docs/arquitetura.md") == "documentacao"
    assert categorize("docker-compose.yml") == "configuracao"
    assert categorize("Dockerfile") == "configuracao"
    assert categorize("poetry.lock") is None
    assert categorize("logo.png") is None


def test_chunks_respect_the_limit_cover_every_line_and_pack_small_files(repo: Path) -> None:
    big = "\n".join(f"valor_{i} = {i}  # linha de código número {i}" for i in range(1, 301))
    (repo / "app" / "grande.py").write_text(big, encoding="utf-8")
    limits = ChunkLimits(max_chunk_chars=1_500)
    files, _ = read_project_files(repo, ["requirements.txt", "README.md", "app/grande.py", "app/routes.py"], limits)
    chunks = build_chunks(files, limits)

    assert all(chunk.size() <= limits.max_chunk_chars for chunk in chunks)
    assert chunks[0].files[:2] == ["requirements.txt", "README.md"]  # pequenos juntos, dependências primeiro
    covered = sorted(
        line for c in chunks for s in c.segments if s.file == "app/grande.py" for line in range(s.start, s.end + 1)
    )
    assert covered == list(range(1, 301))


def test_secrets_are_redacted_before_chunking(repo: Path) -> None:
    files, _ = read_project_files(repo, ["app/config.py"])
    rendered = build_chunks(files)[0].render()
    assert "segredo-real" not in rendered and "<REDACTED_SECRET>" in rendered


# --- conferência da prova -------------------------------------------------------------


def chunk_of(repo: Path, relative: str):
    files, _ = read_project_files(repo, [relative])
    return build_chunks(files)[0]


def finding(**kwargs):
    return {"kind": "componente", "statement": "x", "file": "app/routes.py", **kwargs}


def test_verification_accepts_literal_excerpts_and_adjusts_nearby_lines(repo: Path) -> None:
    chunk = chunk_of(repo, "app/routes.py")

    exact = verify_finding(finding(line=6, evidence='@router.get("/{item_id}")'), chunk)
    assert exact["verified"] and exact["verification"] == "confere"

    nearby = verify_finding(finding(line=8, evidence="12: def criar_item(dados: dict):"), chunk)
    assert nearby["verified"] and nearby["line"] == 12 and nearby["cited_line"] == 8
    assert nearby["evidence"] == "def criar_item(dados: dict):"  # número da linha copiado é removido

    multiline = verify_finding(finding(line=11, evidence='@router.post("/") def criar_item'), chunk)
    assert multiline["verified"]


def test_verification_marks_invented_or_unprovable_claims(repo: Path) -> None:
    chunk = chunk_of(repo, "app/routes.py")

    invented = verify_finding(finding(line=6, evidence="Depends(get_current_user)"), chunk)
    assert not invented["verified"] and invented["verification"] == "trecho não encontrado no arquivo"

    other_file = verify_finding(finding(file="app/auth.py", line=1, evidence="def login"), chunk)
    assert not other_file["verified"]

    no_excerpt = verify_finding(finding(line=6, evidence=""), chunk)
    assert not no_excerpt["verified"] and no_excerpt["verification"] == "sem trecho literal para conferir"


# --- resposta do modelo e escopo -----------------------------------------------------


def test_truncated_response_keeps_complete_findings() -> None:
    raw = (
        '{"summary": "Rotas de itens.", "findings": ['
        '{"kind": "componente", "statement": "a", "file": "f.py", "line": 1, "evidence": "x"},'
        '{"kind": "risco", "statement": "b", "fi'
    )
    summary, items, truncated = parse_chunk_response(raw)
    assert truncated and summary == "Rotas de itens." and len(items) == 1

    with pytest.raises(ValueError):
        parse_chunk_response('{"summary": "nada"')


def test_scope_selects_folders_without_prefix_confusion_and_rejects_escapes() -> None:
    files = ["app/api/a.py", "app/apix/b.py", "README.md"]
    assert select_scope(files, ["app/api/"]) == ["app/api/a.py"]
    assert select_scope(files, None) == files
    with pytest.raises(ValueError, match="inválido"):
        select_scope(files, ["../outro"])
    with pytest.raises(ValueError, match="Nenhum arquivo"):
        select_scope(files, ["inexistente"])


# --- de ponta a ponta pela API --------------------------------------------------------


def fake_synthesis_report() -> str:
    return "\n".join([
        "## Visão geral do projeto",
        "API de itens em Python [F-001].",
        "## Linguagens, frameworks e dependências",
        "Usa `httpx` sem versão fixada [F-003].",
        "## Arquitetura e componentes",
        "Rota GET em `app/routes.py` [F-001].",
        "## Testes",
        "Sem constatações verificadas detalhadas para testes.",
        "## Documentação",
        "Sem constatações verificadas detalhadas para documentação.",
        "## Riscos priorizados",
        "- Baixa: `httpx` sem versão fixada [F-003].",
        "## Recomendações",
        "- Fixar versão de `httpx` [F-003] (recomendado, não executado).",
        "## Limites desta análise",
        "Cobertura parcial conforme metadados; 1 constatação não verificada.",
    ])


def schema_ids(schema: dict, part: str) -> list[str]:
    return schema["properties"][part]["items"]["properties"]["citations"]["items"]["enum"]


def fake_structured_synthesis(**kwargs) -> str:
    """Síntese estruturada simulada: um item por parte pedida, citando o primeiro ID permitido."""
    schema = kwargs["response_schema"]
    data = {}
    for part in schema["required"]:
        ids = schema_ids(schema, part)
        if part == "riscos":
            data[part] = [{"statement": "Risco simulado", "citations": ids[:1], "justification": "importa",
                           "to_confirm": False, "priority": "media"}]
        else:
            data[part] = [{"statement": f"Ponto simulado sobre {part}", "citations": ids[:1]}]
    return json.dumps(data)


def fake_model(**kwargs) -> str:
    """Uma constatação verdadeira e uma inventada para cada pedaço; síntese estruturada ou em texto."""
    if kwargs.get("response_schema") is None:
        return fake_synthesis_report()
    if "findings" not in kwargs["response_schema"]["properties"]:
        return fake_structured_synthesis(**kwargs)
    files = kwargs["response_schema"]["properties"]["findings"]["items"]["properties"]["file"]["enum"]
    prompt = kwargs["user_prompt"]
    findings = []
    if "app/routes.py" in files:
        findings.append({"kind": "componente", "statement": "Rota GET de item por ID.", "file": "app/routes.py",
                         "line": 6, "evidence": '@router.get("/{item_id}")'})
        findings.append({"kind": "risco", "statement": "Rota exige autenticação.", "file": "app/routes.py",
                         "line": 6, "evidence": "Depends(get_current_user)"})
    if "requirements.txt" in files:
        findings.append({"kind": "dependencia", "statement": "httpx sem versão fixada.", "file": "requirements.txt",
                         "line": 2, "evidence": "httpx"})
    assert "segredo-real" not in prompt
    return json.dumps({"summary": f"Pedaço com {', '.join(files)}.", "findings": findings})


@pytest.mark.asyncio
async def test_api_end_to_end_with_verified_and_unverified_findings(repo: Path) -> None:
    async with client() as c:
        with (
            patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
            patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
        ):
            check.return_value = True
            chat.side_effect = fake_model
            created = await c.post(
                "/project-analyses", json={"repository_path": str(repo), "requested_by": "ana", "audit_tests": False}
            )
        body = created.json()
        fetched = await c.get(f"/project-analyses/{body['id']}")
        listed = await c.get("/project-analyses")
        report = await c.get(f"/project-analyses/{body['id']}/report")

    assert created.status_code == 201, created.text
    assert body["id"].startswith("PA-") and body["status"] == "completed"
    assert body["summary"]["findings"] == 3 and body["summary"]["verified"] == 2
    assert body["summary"]["by_kind"] == {"componente": 1, "dependencia": 1}
    unverified = [f for f in body["findings"] if not f["verified"]]
    assert [f["statement"] for f in unverified] == ["Rota exige autenticação."]
    assert body["coverage"]["files_not_analyzed"] == [] and body["coverage"]["chunks_analyzed"] >= 1
    assert body["llm"]["provider"] == "ollama"
    assert body["synthesis"]["mode"] == "structured_single" and body["synthesis"]["calls"] == 1
    assert body["synthesis"]["citation_check"]["citations_valid"] is True
    assert body["synthesis"]["citation_check"]["unsupported_names"] == []
    assert body["synthesis"]["citation_check"]["warnings"] == []
    assert fetched.json()["id"] == body["id"]
    assert listed.json()[0]["id"] == body["id"]
    text = report.text
    assert "## Visão geral do projeto" in text
    assert "# Apêndice — Constatações detalhadas" in text
    assert text.index("## Visão geral do projeto") < text.index("# Apêndice — Constatações detalhadas")
    assert "## Componentes e responsabilidades" in text and "Rota GET de item por ID." in text
    assert "## Não verificadas" in text and "trecho não encontrado no arquivo" in text


@pytest.mark.asyncio
async def test_chunk_limit_and_errors_are_reported_not_hidden(repo: Path) -> None:
    limits_text = "\n".join(f"valor_{i} = {i}  # linha {i}" for i in range(1500))
    (repo / "app" / "grande.py").write_text(limits_text, encoding="utf-8")
    async with client() as c:
        with (
            patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
            patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
        ):
            check.return_value = True
            chat.side_effect = LLMError("timeout")
            created = await c.post(
                "/project-analyses",
                json={"repository_path": str(repo), "requested_by": "ana", "max_chunks": 5},
            )

    body = created.json()
    assert created.status_code == 201
    assert body["status"] == "failed"
    assert len(body["chunk_errors"]) == 3  # para após 3 erros seguidos
    assert any("interrompida" in w for w in body["warnings"])
    assert body["coverage"]["chunks_analyzed"] == 0 and body["coverage"]["files_not_analyzed"]


@pytest.mark.asyncio
async def test_scope_errors_return_400(repo: Path) -> None:
    async with client() as c:
        response = await c.post(
            "/project-analyses",
            json={"repository_path": str(repo), "requested_by": "ana", "paths": ["nao/existe"]},
        )
    assert response.status_code == 400


def test_verification_ignores_formatting_but_not_content(repo: Path) -> None:
    (repo / "README.md").write_text(
        "# Itens\n\n- **Banco de Dados:** PostgreSQL\n" + "texto longo " * 40 + "\n", encoding="utf-8"
    )
    readme = chunk_of(repo, "README.md")
    markdown = verify_finding(finding(file="README.md", line=3, evidence="Banco de Dados: PostgreSQL"), readme)
    assert markdown["verified"]
    cut = verify_finding(finding(file="README.md", line=4, evidence="texto longo texto longo …"), readme)
    assert cut["verified"]
    other_db = verify_finding(finding(file="README.md", line=3, evidence="Banco de Dados: MySQL"), readme)
    assert not other_db["verified"]

    routes = chunk_of(repo, "app/routes.py")
    joined = verify_finding(finding(line=11, evidence='@router.post("/")\\ndef criar_item(dados:dict):'), routes)
    assert joined["verified"]
    rewritten = verify_finding(finding(line=12, evidence="def criar_item(dados: dict, ...):"), routes)
    assert not rewritten["verified"]


# --- síntese final (incremento 2) -----------------------------------------------------


def sample_analysis_for_synthesis() -> dict:
    return {
        "id": "PA-sintese001",
        "repository_path": "/tmp/repo",
        "requested_by": "ana",
        "paths": [],
        "status": "completed",
        "source_note": "Nota.",
        "inventory": {
            "languages": ["Python"],
            "frameworks": [],
            "file_listing": "git",
            "files": 4,
            "test_files": 1,
        },
        "coverage": {
            "files_in_scope": 4,
            "files_analyzable": 4,
            "files_analyzed": 4,
            "files_partial": [],
            "files_not_analyzed": [],
            "files_skipped": {},
            "chunks_total": 2,
            "chunks_analyzed": 2,
            "by_category": {"codigo": {"arquivos": 2, "analisados": 2, "parciais": 0}},
        },
        "summary": {"findings": 3, "verified": 2, "unverified": 1, "verified_ratio": 0.667, "by_kind": {"risco": 1, "componente": 1}},
        "findings": [
            {"id": "F-001", "kind": "componente", "statement": "Rota GET /itens retorna item.", "file": "app/routes.py", "line": 6, "evidence": '@router.get("/{item_id}")', "verified": True, "verification": "confere"},
            {"id": "F-002", "kind": "risco", "statement": "Consulta SQL usa f-string com uf.", "file": "app/siconfi.py", "line": 20, "evidence": 'f"SELECT * FROM t WHERE uf={uf}"', "verified": True, "verification": "confere"},
            {"id": "F-003", "kind": "risco", "statement": "Achado inventado sobre redis.", "file": "app/cache.py", "line": 5, "evidence": "redis.get()", "verified": False, "verification": "trecho não encontrado no arquivo"},
        ],
        "chunk_summaries": [{"chunk": 1, "files": ["app/routes.py"], "summary": "Define rotas de itens."}],
        "chunk_errors": [],
        "warnings": [],
        "llm": {"provider": "ollama", "model": "qwen3:4b-instruct"},
    }


def test_synthesis_citation_check_flags_invalid_unverified_missing_and_unsupported() -> None:
    analysis = sample_analysis_for_synthesis()
    report = "\n".join([
        "## Visão geral do projeto",
        "Projeto com rotas de itens [F-001].",
        "## Linguagens, frameworks e dependências",
        "Usa `django` sem citar nada.",
        "## Arquitetura e componentes",
        "Rota `/admin` em `app/outro.py` [F-001].",
        "## Testes",
        "Sem detalhes.",
        "## Documentação",
        "Sem detalhes.",
        "## Riscos priorizados",
        "- Alta: SQL com f-string [F-002]. Cache ruim [F-003] e erro [F-999].",
        "## Recomendações",
        "- Parametrizar SQL [F-002] (recomendado, não executado).",
        "## Limites desta análise",
        "1 não verificada.",
    ])

    check = check_synthesis_citations(report, analysis)
    assert check["citations_valid"] is False
    assert check["valid_citations"] == ["F-001", "F-002"]
    assert check["unverified_citations"] == ["F-003"]
    assert check["unknown_citations"] == ["F-999"]
    assert check["sections_without_citations"] == ["Linguagens, frameworks e dependências"]
    unsupported = {item["name"] for item in check["unsupported_names"]}
    assert "django" in unsupported
    assert "app/outro.py" in unsupported
    assert "/admin" in unsupported
    assert check["warnings"]


def test_synthesis_citation_check_rejects_structural_and_unsupported_warnings() -> None:
    analysis = sample_analysis_for_synthesis()
    report = "\n".join([
        "## Visão geral do projeto",
        "Projeto com rotas de itens [F-001].",
        "## Linguagens, frameworks e dependências",
        "Usa `django` sem evidência.",
        "## Arquitetura e componentes",
        "Rota GET [F-001].",
        "## Riscos priorizados",
        "- Baixa: risco identificado [F-002].",
        "## Recomendações",
        "- Revisar o risco [F-002].",
        "## Limites desta análise",
        "Cobertura parcial.",
    ])

    check = check_synthesis_citations(report, analysis)

    assert check["citations_valid"] is False
    assert "Testes" in check["missing_sections"]
    assert "Documentação" in check["missing_sections"]
    assert "Linguagens, frameworks e dependências" in check["sections_without_citations"]
    assert any(item["name"] == "django" for item in check["unsupported_names"])


@pytest.mark.asyncio
async def test_synthesis_uses_two_levels_and_never_sends_unverified_findings() -> None:
    analysis = sample_analysis_for_synthesis()
    # Acrescenta constatações verificadas suficientes para estourar um teto curto.
    for index in range(4, 14):
        kind = "risco" if index % 2 == 0 else "componente"
        analysis["findings"].append({
            "id": f"F-{index:03d}",
            "kind": kind,
            "statement": f"Constatação verificada número {index} sobre comportamento em módulo analisado.",
            "file": "app/siconfi.py",
            "line": index * 2,
            "evidence": f"linha_{index}",
            "verified": True,
            "verification": "confere",
        })
    prompts_seen: list[str] = []

    def fake_two_level(**kwargs) -> str:
        prompts_seen.append(kwargs["user_prompt"])
        if "grupo '" in kwargs["user_prompt"]:
            return "- Resumo agrupado [F-002, F-004]."
        return fake_synthesis_report().replace("[F-001]", "[F-002]")

    with patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat:
        chat.side_effect = fake_two_level
        synthesis = await run_synthesis(analysis, SynthesisLimits(max_input_chars=600, structured=False))

    assert synthesis["mode"] == "two_level"
    assert synthesis["calls"] >= 3  # ao menos 2 grupos + síntese final
    assert all("F-003" not in prompt and "redis" not in prompt for prompt in prompts_seen)


@pytest.mark.asyncio
async def test_synthesis_failure_keeps_chunk_reading_and_marks_partial(repo: Path) -> None:
    def fail_only_synthesis(**kwargs) -> str:
        if "findings" not in kwargs["response_schema"]["properties"]:
            raise LLMError("timeout na síntese")
        return fake_model(**kwargs)

    async with client() as c:
        with (
            patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
            patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
        ):
            check.return_value = True
            chat.side_effect = fail_only_synthesis
            created = await c.post(
                "/project-analyses", json={"repository_path": str(repo), "requested_by": "ana", "audit_tests": False}
            )

    body = created.json()
    assert created.status_code == 201
    assert body["status"] == "completed"
    assert body["synthesis_status"] == "failed"
    assert body["synthesis"] is None
    assert "timeout na síntese" in body["synthesis_error"]
    assert body["summary"]["verified"] == 2
    assert any("Síntese não gerada" in w for w in body["warnings"])


@pytest.mark.asyncio
async def test_resynthesize_saved_analysis_without_rereading_files(repo: Path) -> None:
    async with client() as c:
        with (
            patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
            patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
        ):
            check.return_value = True
            chat.side_effect = fake_model
            created = await c.post(
                "/project-analyses",
                json={"repository_path": str(repo), "requested_by": "ana", "synthesize": False, "audit_tests": False},
            )
            analysis = created.json()
            assert "synthesis" not in analysis

            # Apaga arquivos do repositório para provar que resynthesize não relê o código.
            for file in (repo / "app").glob("*.py"):
                file.unlink()
            resynth_calls: list[dict] = []

            def synth_only(**kwargs) -> str:
                resynth_calls.append(kwargs)
                return fake_structured_synthesis(**kwargs)

            chat.side_effect = synth_only
            updated = await c.post(f"/project-analyses/{analysis['id']}/synthesis")
            missing = await c.post("/project-analyses/PA-naoexiste/synthesis")
            report = await c.get(f"/project-analyses/{analysis['id']}/report")

    assert updated.status_code == 200, updated.text
    assert missing.status_code == 404
    body = updated.json()
    assert len(resynth_calls) == 1
    assert body["status"] == "completed"
    assert body["synthesis_status"] == "completed"
    assert body["findings"] == analysis["findings"]
    assert body["synthesis"]["mode"] == "structured_single"
    assert body["synthesis"]["citation_check"]["citations_valid"] is True
    assert body["synthesis"]["citation_check"]["warnings"] == []
    assert "# Apêndice — Constatações detalhadas" in report.text
    rendered = render_report(body)
    assert rendered.index("## Visão geral do projeto") < rendered.index("# Apêndice — Constatações detalhadas")


def test_synthesis_flags_lumped_citations_and_tests_section_built_from_other_kinds() -> None:
    analysis = sample_analysis_for_synthesis()
    report = "\n".join([
        "## Visão geral do projeto",
        "Projeto com rotas de itens [F-001].",
        "## Linguagens, frameworks e dependências",
        "Projeto em Python com rotas de itens bem definidas [F-001].",
        "## Arquitetura e componentes",
        "A rota de itens devolve um item pelo identificador informado. "
        "As consultas montam SQL a partir dos parâmetros recebidos [F-001, F-002].",
        "## Testes",
        "Os testes cobrem a rota de itens [F-001].",
        "## Documentação",
        "Sem detalhes.",
        "## Riscos priorizados",
        "- **Alta**: SQL com f-string [F-002].",
        "## Recomendações",
        "- Parametrizar SQL [F-002] (recomendado, não executado).",
        "## Limites desta análise",
        "1 não verificada.",
    ])

    check = check_synthesis_citations(report, analysis)

    assert check["uncited_sentences"] == {
        "Arquitetura e componentes": ["A rota de itens devolve um item pelo identificador informado."]
    }
    assert check["tests_citing_other_kinds"] == ["F-001"]
    assert any("frase(s) sem citação" in w for w in check["warnings"])
    assert any("não são de teste" in w for w in check["warnings"])
    # Avisos de rastreabilidade orientam a conferência, não invalidam a síntese.
    assert check["citations_valid"] is True


def test_synthesis_input_says_how_many_test_files_were_read() -> None:
    from app.project_analysis.synthesis import DEFAULT_SYNTHESIS_LIMITS, build_metadata_block

    block = build_metadata_block(sample_analysis_for_synthesis(), DEFAULT_SYNTHESIS_LIMITS)
    assert "Arquivos de teste lidos nesta análise: 0 (de 1 no inventário)" in block


def analysis_with_many_findings() -> dict:
    analysis = sample_analysis_for_synthesis()
    for index in range(4, 14):
        kind = "risco" if index % 2 == 0 else "componente"
        analysis["findings"].append({
            "id": f"F-{index:03d}", "kind": kind,
            "statement": f"Constatação verificada número {index} sobre comportamento em módulo analisado.",
            "file": "app/siconfi.py", "line": index * 2, "evidence": f"linha_{index}",
            "verified": True, "verification": "confere",
        })
    return analysis


@pytest.mark.asyncio
async def test_structured_synthesis_cites_each_sentence_and_merges_repeated_risks() -> None:
    analysis = analysis_with_many_findings()
    requests: list[dict] = []

    def fake(**kwargs) -> str:
        requests.append(kwargs)
        schema = kwargs["response_schema"]
        parts = schema["required"]
        if "riscos" in parts:
            ids = schema_ids(schema, "riscos")
            return json.dumps({
                "riscos": [
                    {"statement": "SQL montado com f-string", "citations": ids[:3], "justification": "permite injeção",
                     "to_confirm": False, "priority": "alta"},
                    # Repete parte das mesmas constatações com prioridade menor: deve ser descartado.
                    {"statement": "Coluna dinâmica sem validação", "citations": ids[1:2], "justification": "pode falhar",
                     "to_confirm": True, "priority": "media"},
                    {"statement": "Valor vem de outro módulo", "citations": ids[3:4], "justification": "depende do tipo",
                     "to_confirm": True, "priority": "baixa"},
                ],
                "recomendacoes": [{"statement": "Parametrizar as consultas", "citations": ids[:1]},
                                  {"statement": "Exportar em formato .parquet sem citação", "citations": []}],
            })
        if parts == ["visao_geral"]:
            return json.dumps({"visao_geral": [{"statement": "API de dados com rotas de consulta",
                                                "citations": schema_ids(schema, "visao_geral")[:2]}]})
        return json.dumps({part: [{"statement": f"Item de {part}", "citations": schema_ids(schema, part)[:1]}]
                           for part in parts})

    with patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat:
        chat.side_effect = fake
        synthesis = await run_synthesis(analysis, SynthesisLimits(max_input_chars=600))

    assert synthesis["mode"] == "structured_groups"
    for request in requests:
        schema = request["response_schema"]
        for part in schema["required"]:
            assert "F-003" not in schema_ids(schema, part)  # não verificada nunca é citável
        assert "redis" not in request["user_prompt"]
    report = synthesis["report"]
    assert "- **Alta**: SQL montado com f-string — permite injeção [F-002, F-004, F-006]." in report
    assert "Coluna dinâmica" not in report
    assert "- **Baixa** *(a confirmar)*: Valor vem de outro módulo" in report
    assert "- Recomendado, não executado: Parametrizar as consultas [F-002]." in report
    assert "- Recomendado, não executado: Exportar em formato .parquet sem citação." in report
    assert "Nenhum arquivo de teste foi lido nesta análise (1 no inventário)" in report
    assert "## Limites desta análise" in report and "Arquivos de teste lidos pelo modelo: 0 de 1" in report
    check = synthesis["citation_check"]
    assert check["citations_valid"] is True
    assert check["uncited_sentences"] == {}
    assert any("risco(s) repetido(s) descartado(s)" in w for w in synthesis["warnings"])
    assert synthesis["items"]["riscos"][0]["priority"] == "alta"


@pytest.mark.asyncio
async def test_structured_synthesis_survives_an_invalid_part_and_skips_model_without_findings() -> None:
    analysis = analysis_with_many_findings()

    def fake(**kwargs) -> str:
        if "riscos" in kwargs["response_schema"]["required"]:
            return '{"riscos": [{"statement": "cortado'
        return fake_structured_synthesis(**kwargs)

    with patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat:
        chat.side_effect = fake
        synthesis = await run_synthesis(analysis, SynthesisLimits(max_input_chars=600))
    assert any("Resposta inválida para riscos, recomendacoes" in w for w in synthesis["warnings"])
    assert "Nenhum risco entre as constatações verificadas." in synthesis["report"]

    empty = {**sample_analysis_for_synthesis(), "findings": []}
    with patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat:
        result = await run_synthesis(empty)
    assert chat.await_count == 0
    assert result["mode"] == "structured_empty" and result["calls"] == 0
    assert result["citation_check"]["citations_valid"] is True


AUDITED_TESTS = """
import time
import pytest
import respx


def test_sem_verificacao(client):
    client.get("/itens/1")


def test_fraco(client):
    resposta = client.get("/itens/1")
    assert resposta


def test_engole(client):
    try:
        client.get("/itens/1")
    except Exception:
        pass
    assert client


@pytest.mark.skip(reason="instável")
def test_pulado(client):
    time.sleep(1)
    assert client.get("/itens/1").status_code == 200


def test_rota_antiga(client, mock_service):
    resposta = client.delete("/itens-antigos/1")
    assert resposta.status_code == 204
    mock_service.assert_called_once()


@respx.mock
def test_servico_externo():
    respx.get("https://api.externa.gov.br/dados/1")
    assert check_dados() == 1


class TestCriacao:
    def test_cria(self, client):
        resposta = client.post("/itens/", json={"nome": "x"})
        self.assertEqual(resposta.status_code, 201)
"""


@pytest.mark.asyncio
async def test_suite_audit_applies_rules_crosses_units_and_feeds_findings(repo: Path) -> None:
    from app.project_analysis.suite_audit import audit_test_suite

    (repo / "tests" / "test_routes.py").write_text(AUDITED_TESTS, encoding="utf-8")
    (repo / "tests" / "test_script.py").write_text("print('rodar à mão')\n", encoding="utf-8")
    (repo / "app" / "util.py").write_text("def formatar(valor):\n    return str(valor)\n", encoding="utf-8")

    audit = audit_test_suite(repository_inspector, str(repo))
    rules = {(i.rule, i.test) for i in audit.issues}
    assert ("no-assertion", "test_sem_verificacao") in rules
    assert ("weak-assertion", "test_fraco") in rules
    assert ("swallowed-exception", "test_engole") in rules
    assert ("skipped", "test_pulado") in rules and ("sleep", "test_pulado") in rules
    assert ("unknown-route", "test_rota_antiga") in rules
    # Verificações de unittest/mocks/helpers contam; URL absoluta é serviço externo, não rota do projeto.
    assert not {r for r, t in rules if t in {"test_rota_antiga", "test_servico_externo", "TestCriacao.test_cria"}} - {"unknown-route"}
    assert ("unknown-route", "test_servico_externo") not in rules
    assert audit.test_functions == 7 and audit.files_without_tests == ["tests/test_script.py"]
    called = {u["route"] for u in audit.routes_called}
    assert called == {"GET /itens/{item_id}", "POST /itens/"}
    assert [u["symbol"] for u in audit.units_uncovered] == ["formatar"]

    async with client() as c:
        with (
            patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
            patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
        ):
            check.return_value = True
            chat.side_effect = fake_model
            created = await c.post("/project-analyses", json={"repository_path": str(repo), "requested_by": "ana"})
        body = created.json()
        report = (await c.get(f"/project-analyses/{body['id']}/report")).text

    assert created.status_code == 201, created.text
    rule_findings = [f for f in body["findings"] if f.get("source") == "regra"]
    assert body["summary"]["from_rules"] == len(rule_findings) > 0
    assert all(f["verified"] and f["evidence"] and f["chunk"] is None for f in rule_findings)
    statements = " ".join(f["statement"] for f in rule_findings)
    assert "sem nenhuma verificação" in statements and "formatar" in statements
    assert "test_script.py" in statements
    assert body["test_audit"]["summary"]["test_functions"] == 7
    assert "## Auditoria da suíte de testes (regras, sem modelo)" in report
    assert "- formatar — `app/util.py:1`" in report
    synthesis_prompts = [
        call.kwargs["user_prompt"] for call in chat.await_args_list
        if "findings" not in call.kwargs["response_schema"]["properties"]
    ]
    assert synthesis_prompts and "Auditoria da suíte de testes (regras, sem modelo): 7 testes" in synthesis_prompts[0]


@pytest.mark.asyncio
async def test_bigger_profile_reads_bigger_chunks_and_allows_more_findings(repo: Path) -> None:
    from app.core.llm.profiles import PROFILES

    schemas: list[dict] = []

    def recording_model(**kwargs) -> str:
        schemas.append(kwargs)
        return fake_model(**kwargs)

    async with client() as c:
        with (
            patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
            patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
            patch("app.project_analysis.service.current_profile", return_value=PROFILES["medio"]),
        ):
            check.return_value = True
            chat.side_effect = recording_model
            created = await c.post(
                "/project-analyses",
                json={"repository_path": str(repo), "requested_by": "ana", "synthesize": False, "audit_tests": False},
            )

    body = created.json()
    assert body["options"]["profile"] == "medio"
    assert body["options"]["max_chunk_chars"] == 7_000 and body["options"]["max_findings_per_chunk"] == 8
    chunk_calls = [k for k in schemas if "findings" in (k.get("response_schema") or {}).get("properties", {})]
    assert chunk_calls and all(k["response_schema"]["properties"]["findings"]["maxItems"] == 8 for k in chunk_calls)
    assert "até 8 constatações" in chunk_calls[0]["system_prompt"]


def test_suite_audit_audits_java_tests(tmp_path: Path) -> None:
    test_dir = tmp_path / "src" / "test" / "java" / "com" / "acme"
    test_dir.mkdir(parents=True)
    (test_dir / "OrderServiceTest.java").write_text(
        """package com.acme;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Disabled;
import static org.assertj.core.api.Assertions.assertThat;

class OrderServiceTest {
    @Test
    void okTest() {
        assertThat(1 + 1).isEqualTo(2);
    }

    @Test
    @Disabled
    void noAssertAndSleep() throws Exception {
        Thread.sleep(100);
        try {
            doSomething();
        } catch (RuntimeException e) {
            // engolida
        }
    }
}
""",
        encoding="utf-8",
    )

    inspector = RepositoryInspector([tmp_path])
    audit = audit_test_suite(inspector, str(tmp_path))
    rules = {(i.test, i.rule) for i in audit.issues}

    assert audit.test_files == 1
    assert audit.test_functions == 2
    assert ("noAssertAndSleep", "skipped") in rules
    assert ("noAssertAndSleep", "no-assertion") in rules
    assert ("noAssertAndSleep", "sleep") in rules
    assert ("noAssertAndSleep", "swallowed-exception") in rules
    assert not any(t == "okTest" for t, _ in rules)


def test_suite_audit_audits_elixir_csharp_js_and_ruby(tmp_path: Path) -> None:
    (tmp_path / "test").mkdir()
    (tmp_path / "test" / "orders_test.exs").write_text(
        """defmodule OrdersTest do
  test "ok" do
    assert 1 == 1
  end

  @tag :skip
  test "sem assert" do
    Process.sleep(10)
  end
end
""",
        encoding="utf-8",
    )
    (tmp_path / "Tests").mkdir()
    (tmp_path / "Tests" / "OrderTests.cs").write_text(
        """class OrderTests {
    [Fact]
    public void Valid() { Assert.True(true); }

    [Fact(Skip = "wip")]
    public void Empty() { Thread.Sleep(50); }
}
""",
        encoding="utf-8",
    )
    (tmp_path / "app.spec.ts").write_text(
        """it("works", () => { expect(1).toBe(1); });
it.skip("broken", () => { setTimeout(() => {}, 10); });
""",
        encoding="utf-8",
    )
    (tmp_path / "spec").mkdir()
    (tmp_path / "spec" / "order_spec.rb").write_text(
        """it "passes" do
  expect(1).to eq(1)
end

xit "empty" do
  sleep 1
end
""",
        encoding="utf-8",
    )

    audit = audit_test_suite(RepositoryInspector([tmp_path]), str(tmp_path))
    rules = {(Path(i.file).name, i.test, i.rule) for i in audit.issues}

    assert audit.test_files == 4
    assert audit.test_functions == 8
    assert ("orders_test.exs", "sem assert", "skipped") in rules
    assert ("orders_test.exs", "sem assert", "no-assertion") in rules
    assert ("orders_test.exs", "sem assert", "sleep") in rules
    assert ("OrderTests.cs", "Empty", "skipped") in rules
    assert ("OrderTests.cs", "Empty", "no-assertion") in rules
    assert ("OrderTests.cs", "Empty", "sleep") in rules
    assert ("app.spec.ts", "broken", "skipped") in rules
    assert ("app.spec.ts", "broken", "no-assertion") in rules
    assert ("app.spec.ts", "broken", "sleep") in rules
    assert ("order_spec.rb", "empty", "skipped") in rules
    assert ("order_spec.rb", "empty", "no-assertion") in rules
    assert ("order_spec.rb", "empty", "sleep") in rules
