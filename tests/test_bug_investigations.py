import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.investigation.collector import (
    build_excerpts,
    clean_input,
    collect_context,
    find_locations,
    find_mentioned_symbols,
    git_history,
)
from app.investigation.service import check_citations, render_context, split_sections
from app.main import app, repository_inspector
from app.repositories.inspector import RepositoryInspector

CORE = '''from fastapi import APIRouter

router = APIRouter(prefix="/itens")


def calcular_total(itens):
    total = 0
    for item in itens:
        total += item["preco"] * item["quantidade"]
    return total


@router.get("/{item_id}")
def obter_item(item_id: int):
    return {"id": item_id}
'''

TRACEBACK = """Traceback (most recent call last):
  File "/usr/lib/python3.12/site-packages/starlette/routing.py", line 74, in app
    response = await func(request)
  File "/app/pkg/core.py", line 9, in calcular_total
    total += item["preco"] * item["quantidade"]
KeyError: 'quantidade'
"""

REPORT = """## Resumo da falha
KeyError ao calcular o total [relato].

## Fatos observados
- FATO OBSERVADO: a linha soma preco * quantidade [código: pkg/core.py:9].

## Hipóteses de causa raiz
- HIPÓTESE (não confirmado), confiança alta: item sem 'quantidade' [código: pkg/core.py:9].

## Possível regressão
Mudança recente no cálculo [commit: {commit}].

## Passos para reproduzir
recomendado, não executado: chamar calcular_total([{{"preco": 1}}]).

## Caso de teste de regressão sugerido
recomendado, não executado: item sem quantidade.

## Informações que precisam ser investigadas
Origem dos itens.
"""


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "core.py").write_text(CORE, encoding="utf-8")
    (root / ".env").write_text("TOKEN=segredo-real", encoding="utf-8")
    repository_inspector.allowed_roots = [root]
    return root


def files_of(root: Path) -> set[str]:
    return {f.path for f in RepositoryInspector([root]).inspect(str(root)).files}


# Entrada ---------------------------------------------------------------------------


def test_clean_input_strips_colors_redacts_secrets_and_keeps_tail() -> None:
    text, cut = clean_input("\x1b[31mERRO\x1b[0m api_key=abc123456789 " + "x" * 50 + " FIM", 40, "tail")
    assert cut and text.endswith("FIM") and "\x1b" not in text
    text, _ = clean_input("conexão falhou password=hunter2", 500, "head")
    assert "hunter2" not in text


def test_clean_input_prioritizes_failure_block_over_warnings() -> None:
    failure = (
        "=================================== FAILURES ===================================\n"
        "tests/test_api.py:20: in test_tc_001\n"
        "    assert response.status_code == 413\n"
        "E   AssertionError: esperado 413, veio 201\n"
    )
    warnings = "\n".join(
        f"/usr/lib/asyncio.py:{i}: DeprecationWarning: get_event_loop_policy is deprecated\n  policy = get()"
        for i in range(40)
    )
    text, cut = clean_input(failure + "\n" + warnings, 400, "tail")
    assert cut
    assert "tests/test_api.py:20" in text
    assert "AssertionError: esperado 413, veio 201" in text
    assert "DeprecationWarning" not in text


# Localização -------------------------------------------------------------------------


def test_find_locations_resolves_container_paths_and_ignores_libraries(repo: Path) -> None:
    locations, unresolved = find_locations(TRACEBACK + "\npkg/core.py:14: AssertionError", repo, files_of(repo))
    assert [(l.file, l.line, l.source) for l in locations] == [
        ("pkg/core.py", 9, "traceback"),
        ("pkg/core.py", 14, "caminho:linha"),
    ]
    assert locations[0].function == "calcular_total"
    assert unresolved == ["/usr/lib/python3.12/site-packages/starlette/routing.py"]


def test_sensitive_files_are_never_located(repo: Path) -> None:
    locations, unresolved = find_locations('File "/app/.env", line 1, in <module>', repo, files_of(repo))
    assert locations == [] and unresolved == ["/app/.env"]


def test_mentioned_function_and_route_are_found_without_traceback(repo: Path) -> None:
    inspector = RepositoryInspector([repo])
    by_name = find_mentioned_symbols("O calcular_total devolve valor errado", inspector, str(repo))
    by_route = find_mentioned_symbols("GET /itens/42 retorna 500", inspector, str(repo))
    assert [l.function for l in by_name] == ["calcular_total"]
    assert [l.function for l in by_route] == ["obter_item"]
    assert find_mentioned_symbols("o total está errado", inspector, str(repo)) == []


def test_excerpt_covers_enclosing_function_with_line_numbers(repo: Path) -> None:
    locations, _ = find_locations(TRACEBACK, repo, files_of(repo))
    excerpts, exhausted = build_excerpts(repo, locations)
    assert not exhausted
    assert (excerpts[0].id, excerpts[0].start, excerpts[0].end) == ("C1", 6, 10)
    assert '    9 |         total += item["preco"]' in excerpts[0].text


# Git ---------------------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("git") is None, reason="git não instalado")
def test_git_history_lists_commits_and_ignores_repo_config_programs(repo: Path) -> None:
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "cálculo do total token=abc123segredo")
    marker = repo.parent / "executado"
    # Configuração maliciosa do próprio repositório: não pode ser executada.
    git(repo, "config", "log.showSignature", "true")
    git(repo, "config", "gpg.program", f"/bin/sh -c 'touch {marker}'")
    git(repo, "config", "core.pager", f"touch {marker}")
    commits, available = git_history(repo, ["pkg/core.py"])
    assert available and len(commits) == 1
    assert commits[0]["files"] == "pkg/core.py"
    assert "abc123segredo" not in commits[0]["subject"]
    assert not marker.exists()


def test_git_history_without_repository(repo: Path) -> None:
    assert git_history(repo, ["pkg/core.py"]) == ([], False)


# Citações ----------------------------------------------------------------------------


def test_citation_check_accepts_context_and_flags_invented_references(repo: Path) -> None:
    context = collect_context(RepositoryInspector([repo]), str(repo), None, TRACEBACK, None)
    context.commits = [{"hash": "abc1234", "date": "2026-12-01", "subject": "x", "files": "pkg/core.py"}]
    good = check_citations(REPORT.format(commit="abc1234"), context)
    assert good["citations_valid"] and good["hypotheses_cite_code"]
    assert good["code_citations"] == 2 and good["commit_citations"] == 1
    assert good["missing_sections"] == []

    bad_report = REPORT.format(commit="fff9999").replace("pkg/core.py:9]", "pkg/core.py:40]", 1)
    bad = check_citations(bad_report + "\n[código: pkg/outro.py:1]", context)
    assert set(bad["invalid_citations"]) == {
        "[código: pkg/core.py:40]", "[commit: fff9999]", "[código: pkg/outro.py:1]"
    }


def test_split_sections_and_rendered_context(repo: Path) -> None:
    sections = split_sections(REPORT.format(commit="abc1234"))
    assert list(sections)[0] == "Resumo da falha" and len(sections) == 7
    context = collect_context(RepositoryInspector([repo]), str(repo), "relato", TRACEBACK, None)
    text = render_context(context)
    assert "dado não confiável" in text and "pkg/core.py (linhas 6-10" in text
    assert "segredo-real" not in text


def test_collect_context_requires_some_input(repo: Path) -> None:
    with pytest.raises(ValueError, match="ao menos um"):
        collect_context(RepositoryInspector([repo]), str(repo), "  ", None, "")


# API ---------------------------------------------------------------------------------


def client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_api_end_to_end(repo: Path) -> None:
    async with client() as c:
        with (
            patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
            patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
        ):
            check.return_value = True
            chat.return_value = REPORT.format(commit="abc1234")
            created = await c.post(
                "/bug-investigations",
                json={"repository_path": str(repo), "requested_by": "ana", "test_output": TRACEBACK},
            )
        body = created.json()
        fetched = await c.get(f"/bug-investigations/{body['id']}")
        listed = await c.get("/bug-investigations")
        report = await c.get(f"/bug-investigations/{body['id']}/report")

    assert created.status_code == 201 and body["id"].startswith("BI-")
    assert body["excerpts"][0]["file"] == "pkg/core.py"
    # Sem .git no repositório de teste: o commit citado é inválido e isso fica registrado.
    assert body["citation_check"]["invalid_citations"] == ["[commit: abc1234]"]
    assert fetched.json()["report"] == body["report"]
    assert listed.json()[0]["id"] == body["id"]
    assert "Atenção: citações inválidas" in report.text
    prompt = chat.await_args.kwargs["user_prompt"]
    assert "KeyError: 'quantidade'" in prompt and "segredo-real" not in prompt


@pytest.mark.asyncio
async def test_api_errors(repo: Path, tmp_path: Path) -> None:
    async with client() as c:
        empty = await c.post(
            "/bug-investigations", json={"repository_path": str(repo), "requested_by": "ana"}
        )
        outside = await c.post(
            "/bug-investigations",
            json={"repository_path": str(tmp_path), "requested_by": "ana", "description": "erro"},
        )
        missing = await c.get("/bug-investigations/BI-000000000000")
        with patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check:
            check.return_value = False
            down = await c.post(
                "/bug-investigations",
                json={"repository_path": str(repo), "requested_by": "ana", "description": "erro"},
            )
    assert empty.status_code == 422
    assert outside.status_code == 403
    assert missing.status_code == 404
    assert down.status_code == 503


def test_exact_route_wins_over_parametrized_route(repo: Path) -> None:
    (repo / "pkg" / "core.py").write_text(
        CORE + '\n\n@router.post("/importar")\ndef importar_itens():\n    return []\n', encoding="utf-8"
    )
    found = find_mentioned_symbols("POST /itens/importar falha", RepositoryInspector([repo]), str(repo))
    assert [l.function for l in found] == ["importar_itens"]


def test_long_symbol_excerpt_starts_at_definition(repo: Path) -> None:
    body = "\n".join(f"    x{n} = {n}" for n in range(100))
    (repo / "pkg" / "longo.py").write_text(f"def funcao_longa():\n{body}\n    return x99\n", encoding="utf-8")
    from app.investigation.collector import Location

    excerpts, _ = build_excerpts(repo, [Location("pkg/longo.py", 1, "símbolo citado", "funcao_longa")])
    assert excerpts[0].start == 1 and "def funcao_longa" in excerpts[0].text
