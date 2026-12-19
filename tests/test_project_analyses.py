import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.llm import LLMError
from app.main import app, repository_inspector
from app.project_analysis.chunking import ChunkLimits, build_chunks, categorize, read_project_files
from app.project_analysis.service import parse_chunk_response, select_scope
from app.project_analysis.verification import verify_finding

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


def fake_model(**kwargs) -> str:
    """Uma constatação verdadeira e uma inventada para cada pedaço."""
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
            created = await c.post("/project-analyses", json={"repository_path": str(repo), "requested_by": "ana"})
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
    assert fetched.json()["id"] == body["id"]
    assert listed.json()[0]["id"] == body["id"]
    text = report.text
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
