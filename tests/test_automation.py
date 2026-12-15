import ast
import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.automation.codegen import (
    GeneratedCodeError,
    assemble_file,
    find_fastapi_app,
    new_file_diff,
    validate_generated_test,
)
from app.main import app, repository_inspector

CASE = {
    "id": "TC-008",
    "type": "negativo",
    "title": "started_at como texto",
    "expected_result": "TypeError",
}
PACKAGES = {"pkg"}


def gen(code: str, imports: list[str] | None = None) -> str:
    return json.dumps({"imports": imports or [], "test_code": code})


# Validação estática ----------------------------------------------------------------


def test_valid_test_is_renamed_and_documented() -> None:
    test = validate_generated_test(
        gen(
            "def test_case():\n    import math\n    with pytest.raises(TypeError):\n        soma('a', 1)",
            ["import pytest", "from pkg.core import soma"],
        ),
        CASE,
        PACKAGES,
        "pytest",
    )

    assert test.function_name == "test_tc_008"
    assert '"""TC-008 (negativo): started_at como texto' in test.code
    assert set(test.imports) == {"import pytest", "from pkg.core import soma", "import math"}


@pytest.mark.parametrize(
    ("code", "imports", "message"),
    [
        ("def test_case():\n    subprocess.run(['ls'])\n    assert True", ["import subprocess"], "módulo proibido"),
        ("def test_case():\n    os.system('rm -rf /')\n    assert True", ["import os"], "chamada proibida: os.system"),
        ("def test_case():\n    assert eval('1') == 1", [], "chamada proibida: eval"),
        ("def test_case():\n    soma(1, 2)", [], "nenhuma verificação"),
        ("def test_a():\n    assert 1\n\ndef test_b():\n    assert 1", [], "exatamente uma função"),
        ("def test_case(:\n    assert 1", [], "erro de sintaxe"),
        ("def test_case():\n    assert 1", ["import numpy"], "não permitido: numpy"),
        ("def test_case():\n    import socket\n    assert 1", [], "módulo proibido: socket"),
        ("x = 1\ndef test_case():\n    assert x", [], "exatamente uma função"),
    ],
)
def test_invalid_generated_code_is_rejected(code: str, imports: list[str], message: str) -> None:
    with pytest.raises(GeneratedCodeError, match=message):
        validate_generated_test(gen(code, imports), CASE, PACKAGES, "pytest")


def test_playwright_test_requires_fixture() -> None:
    with pytest.raises(GeneratedCodeError, match="fixture 'playwright'"):
        validate_generated_test(gen("def test_case():\n    assert 1"), CASE, PACKAGES, "playwright")


def test_assembled_file_and_diff_apply_with_git(tmp_path: Path) -> None:
    if not shutil.which("git"):
        pytest.skip("git não disponível")
    test = validate_generated_test(
        gen("def test_case():\n    assert soma(1, 2) == 3", ["from pkg.core import soma"]), CASE, PACKAGES, "pytest"
    )
    content = assemble_file("AP-x", "TD-y", "pytest", [test], None)
    diff = new_file_diff("tests/generated/test_ap_x.py", content)
    (tmp_path / "p.diff").write_text(diff, encoding="utf-8")

    subprocess.run(["git", "apply", "--check", "p.diff"], cwd=tmp_path, check=True)
    subprocess.run(["git", "apply", "p.diff"], cwd=tmp_path, check=True)

    written = (tmp_path / "tests" / "generated" / "test_ap_x.py").read_text(encoding="utf-8")
    assert written == content
    assert "NÃO executado" in written
    assert [n.name for n in ast.parse(written).body if isinstance(n, ast.FunctionDef)] == ["test_tc_008"]


def test_find_fastapi_app(tmp_path: Path) -> None:
    (tmp_path / "srv").mkdir()
    (tmp_path / "srv" / "web.py").write_text("from fastapi import FastAPI\napi = FastAPI()\n", encoding="utf-8")
    assert find_fastapi_app(tmp_path, ["srv/web.py"]) == "from srv.web import api"
    assert find_fastapi_app(tmp_path, []) is None


# Fluxo pela API -------------------------------------------------------------------

SOURCE = '''
from fastapi import FastAPI
app = FastAPI()


@app.get("/saude")
async def saude() -> dict:
    return {"ok": True}


def soma(a: int, b: int) -> int:
    return a + b
'''


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "core.py").write_text(SOURCE, encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "__init__.py").write_text("", encoding="utf-8")
    repository_inspector.allowed_roots = [root]
    return root


def client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def design_model(**kwargs) -> str:
    props = kwargs["response_schema"]["properties"]["cases"]["items"]["properties"]
    return json.dumps(
        {
            "cases": [
                {
                    "unit_id": uid,
                    "title": f"Caso de {uid}",
                    "type": "positivo",
                    "steps": ["executar"],
                    "expected_result": "ok",
                    "priority": "alta",
                }
                for uid in props["unit_id"]["enum"]
            ]
        }
    )


def engineer_model(**kwargs) -> str:
    context = json.loads(kwargs["user_prompt"].split("\n", 2)[2])
    if context["unidade"]["kind"] == "route":
        if "playwright" in context["framework_rules"]:
            return gen(
                "def test_case(playwright):\n"
                "    ctx = playwright.request.new_context(base_url=BASE_URL)\n"
                "    response = ctx.get('/saude')\n"
                "    assert response.status == 200\n"
                "    ctx.dispose()"
            )
        return gen(
            "def test_case():\n    assert TestClient(app).get('/saude').status_code == 200",
            ["from fastapi.testclient import TestClient", context["import_da_aplicacao_fastapi"]],
        )
    return gen("def test_case():\n    assert soma(1, 2) == 3", [context["import_da_unidade"]])


async def make_design(c: AsyncClient, repo: Path) -> dict:
    with (
        patch("app.test_design.service.ollama_client.health_check", new_callable=AsyncMock) as check,
        patch("app.agents.case_designer.ollama_client.chat", new_callable=AsyncMock) as chat,
    ):
        check.return_value = True
        chat.side_effect = design_model
        return (await c.post("/test-designs", json={"repository_path": str(repo), "requested_by": "ana"})).json()


@pytest.mark.asyncio
async def test_pytest_proposal_end_to_end(repo: Path) -> None:
    before = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*"))
    async with client() as c:
        design = await make_design(c, repo)
        case_ids = [case["id"] for case in design["cases"]]
        with (
            patch("app.automation.service.ollama_client.health_check", new_callable=AsyncMock) as check,
            patch("app.agents.automation_engineer.ollama_client.chat", new_callable=AsyncMock) as chat,
        ):
            check.return_value = True
            chat.side_effect = engineer_model
            created = await c.post(
                "/automation-proposals",
                json={"design_id": design["id"], "case_ids": case_ids, "requested_by": "ana"},
            )
        body = created.json()
        diff = await c.get(f"/automation-proposals/{body['id']}/diff")
        fetched = await c.get(f"/automation-proposals/{body['id']}")

    assert created.status_code == 201
    assert body["status"] == "completed"
    assert body["summary"]["tests_generated"] == 2
    assert body["summary"]["files"][0] == "tests/generated/__init__.py"
    assert "from pkg.core import app" in body["files"][1]["content"]
    assert diff.headers["content-type"].startswith("text/x-diff")
    assert diff.text == body["diff"] and "+++ b/tests/generated/" in diff.text
    assert fetched.json()["id"] == body["id"]
    # Nada foi escrito no repositório.
    assert sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*")) == before

    if shutil.which("git"):
        (repo / "p.diff").write_text(diff.text, encoding="utf-8")
        subprocess.run(["git", "apply", "--check", "p.diff"], cwd=repo, check=True)


@pytest.mark.asyncio
async def test_playwright_proposal_only_for_routes(repo: Path) -> None:
    async with client() as c:
        design = await make_design(c, repo)
        by_kind = {next(u["kind"] for u in design["units"] if u["id"] == case["unit_id"]): case["id"]
                   for case in design["cases"]}
        with (
            patch("app.automation.service.ollama_client.health_check", new_callable=AsyncMock) as check,
            patch("app.agents.automation_engineer.ollama_client.chat", new_callable=AsyncMock) as chat,
        ):
            check.return_value = True
            chat.side_effect = engineer_model
            body = (
                await c.post(
                    "/automation-proposals",
                    json={
                        "design_id": design["id"],
                        "case_ids": [by_kind["route"], by_kind["function"]],
                        "framework": "playwright",
                        "base_url": "http://localhost:9000",
                        "requested_by": "ana",
                    },
                )
            ).json()

    assert body["status"] == "partial"
    assert body["rejected"] == [{"case_id": by_kind["function"], "reason": "Playwright nesta fase só se aplica a endpoints (rotas)."}]
    content = body["files"][-1]["content"]
    assert "BASE_URL = 'http://localhost:9000'" in content
    assert "pytest-playwright" in content
    assert chat.await_count == 1


@pytest.mark.asyncio
async def test_rejected_generated_code_is_reported(repo: Path) -> None:
    async with client() as c:
        design = await make_design(c, repo)
        with (
            patch("app.automation.service.ollama_client.health_check", new_callable=AsyncMock) as check,
            patch("app.agents.automation_engineer.ollama_client.chat", new_callable=AsyncMock) as chat,
        ):
            check.return_value = True
            chat.return_value = gen("def test_case():\n    os.system('ls')\n    assert True", ["import os"])
            body = (
                await c.post(
                    "/automation-proposals",
                    json={"design_id": design["id"], "case_ids": [design["cases"][0]["id"]], "requested_by": "ana"},
                )
            ).json()
            no_diff = await c.get(f"/automation-proposals/{body['id']}/diff")

    assert body["status"] == "failed"
    assert body["diff"] == "" and body["files"] == []
    assert "chamada proibida: os.system" in body["rejected"][0]["reason"]
    assert no_diff.status_code == 404


@pytest.mark.asyncio
async def test_proposal_errors(repo: Path) -> None:
    async with client() as c:
        design = await make_design(c, repo)
        missing = await c.post(
            "/automation-proposals", json={"design_id": "TD-000000000000", "case_ids": ["TC-001"], "requested_by": "a"}
        )
        bad_case = await c.post(
            "/automation-proposals", json={"design_id": design["id"], "case_ids": ["TC-999"], "requested_by": "a"}
        )
        with patch("app.automation.service.ollama_client.health_check", new_callable=AsyncMock) as check:
            check.return_value = False
            offline = await c.post(
                "/automation-proposals",
                json={"design_id": design["id"], "case_ids": [design["cases"][0]["id"]], "requested_by": "a"},
            )
        repository_inspector.allowed_roots = []
        denied = await c.post(
            "/automation-proposals",
            json={"design_id": design["id"], "case_ids": [design["cases"][0]["id"]], "requested_by": "a"},
        )

    assert missing.status_code == 404
    assert bad_case.status_code == 400
    assert offline.status_code == 503
    assert denied.status_code == 403


def test_class_context_shows_constructor(tmp_path: Path) -> None:
    from app.automation.codegen import class_context

    (tmp_path / "m.py").write_text(
        "class A:\n    def __init__(self) -> None:\n        self.total = 0\n\n    def f(self):\n        return 1\n\n"
        "class B(A):\n    def g(self):\n        return 2\n",
        encoding="utf-8",
    )
    unit = {"kind": "method", "file": "m.py", "symbol": "A.f"}

    assert "def __init__(self) -> None" in class_context(tmp_path, unit)
    assert "self.total = 0" in class_context(tmp_path, unit)
    assert class_context(tmp_path, {**unit, "symbol": "B.g"}) == "class B(A): sem __init__ próprio."
    assert class_context(tmp_path, {**unit, "kind": "function"}) is None


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("async def test_case(playwright):\n    assert 1", "assíncrono"),
        ("def test_case(playwright):\n    c = playwright.request.new_context(base_url='http://x')\n    assert 1",
         "constante BASE_URL"),
    ],
)
def test_playwright_specific_rejections(code: str, message: str) -> None:
    with pytest.raises(GeneratedCodeError, match=message):
        validate_generated_test(gen(code), CASE, PACKAGES, "playwright")
