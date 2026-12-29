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
    # `math` é importado mas não usado: imports sem uso não vão para o topo do arquivo.
    assert set(test.imports) == {"import pytest", "from pkg.core import soma"}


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
    context = json.loads(kwargs["user_prompt"].split("\n", 1)[1])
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
        patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
        patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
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
            patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
            patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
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
            patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
            patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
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
            patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
            patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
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
        with patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check:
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


# Correções da demonstração com eclipsee_backend (15/12/2026) ------------------------


def test_pytest_import_is_added_when_used_without_import() -> None:
    test = validate_generated_test(
        gen("def test_case():\n    with pytest.raises(ValueError):\n        soma([])", ["from pkg.core import soma"]),
        CASE, PACKAGES, "pytest",
    )
    assert "import pytest" in test.imports


def test_unittest_mock_names_are_imported_when_used_without_import() -> None:
    code = (
        "def test_case():\n"
        "    with patch('pkg.core.soma', return_value=3) as falso:\n"
        "        cliente = MagicMock()\n"
        "        assert falso(1, 2) == 3 and cliente is not None\n"
        "        falso.assert_called_once_with(1, 2, ANY) if False else None"
    )
    test = validate_generated_test(gen(code), CASE, PACKAGES, "pytest")
    assert "from unittest.mock import patch" in test.imports
    assert "from unittest.mock import MagicMock" in test.imports
    assert "from unittest.mock import ANY" in test.imports
    ast.parse("\n".join(test.imports))


def test_mock_name_defined_by_the_test_is_not_imported_again() -> None:
    code = "def test_case():\n    patch = {'x': 1}\n    assert patch['x'] == 1"
    test = validate_generated_test(gen(code), CASE, PACKAGES, "pytest")
    assert not any("unittest.mock" in line for line in test.imports)


def test_undefined_names_are_rejected() -> None:
    with pytest.raises(GeneratedCodeError, match="Async_Exit"):
        validate_generated_test(
            gen("def test_case():\n    valor = Async_Exit()\n    assert valor"), CASE, PACKAGES, "pytest"
        )


def test_locally_bound_names_are_accepted() -> None:
    code = (
        "def test_case(tmp_path):\n"
        "    itens = [x for x in range(3)]\n"
        "    try:\n        soma(itens)\n    except TypeError as erro:\n        assert erro\n"
        "    with open(tmp_path / 'a', 'w') as arquivo:\n        arquivo.write('x')\n"
        "    assert len(itens) == 3"
    )
    validate_generated_test(gen(code, ["from pkg.core import soma"]), CASE, PACKAGES, "pytest")


def test_declared_dependencies_are_allowed_but_forbidden_modules_stay_blocked(tmp_path: Path) -> None:
    from app.automation.codegen import check_import, declared_dependencies

    (tmp_path / "requirements.txt").write_text(
        "# comentário\n-r base.txt\nsqlmodel>=0.0.21\npsycopg[binary]>=3.1\nPySocks==1.7\nrequests\n",
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\ndependencies = ["rapid-fuzz-lib>=1"]\n[tool.poetry.dependencies]\npython = "^3.11"\nTelethon = "*"\n',
        encoding="utf-8",
    )
    modules = declared_dependencies(tmp_path)
    assert {"sqlmodel", "psycopg", "socks", "rapid_fuzz_lib", "telethon"} <= modules
    assert "requests" not in modules and "python" not in modules
    assert check_import("from sqlmodel import Session", modules) == "from sqlmodel import Session"
    with pytest.raises(GeneratedCodeError, match="proibido"):
        check_import("import requests", modules | {"requests"})


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "app" / "models").mkdir(parents=True)
    (tmp_path / "app" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "app" / "models" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "app" / "models" / "dictionary.py").write_text(
        "from sqlmodel import SQLModel\n\nclass CustomDictionary(SQLModel):\n    pass\n", encoding="utf-8"
    )
    return tmp_path


def test_invented_project_module_used_by_test_is_rejected(project: Path) -> None:
    code = "def test_case():\n    assert CustomDictionary()"
    with pytest.raises(GeneratedCodeError, match="app.models.custom_dictionary.CustomDictionary"):
        validate_generated_test(
            gen(code, ["from app.models.custom_dictionary import CustomDictionary"]),
            CASE, {"app"}, "pytest", root=project, local_packages={"app"},
        )


def test_invented_project_name_used_by_test_is_rejected(project: Path) -> None:
    code = "def test_case():\n    assert TextMatch()"
    with pytest.raises(GeneratedCodeError, match="app.models.dictionary.TextMatch"):
        validate_generated_test(
            gen(code, ["from app.models.dictionary import TextMatch"]),
            CASE, {"app"}, "pytest", root=project, local_packages={"app"},
        )


def test_real_project_imports_are_kept_and_unused_invented_ones_dropped(project: Path) -> None:
    code = "def test_case():\n    assert CustomDictionary()"
    test = validate_generated_test(
        gen(code, [
            "from app.models.dictionary import CustomDictionary",
            "from app.models import dictionary",
            "from app.schemas.dictionary import DictionaryPayload",
            "from sqlalchemy.ext.asyncio import create_async_session",
        ]),
        CASE, {"app", "sqlalchemy"}, "pytest", root=project, local_packages={"app"},
    )
    assert test.imports == ["from app.models.dictionary import CustomDictionary"]


def test_plain_import_statements_are_checked(project: Path) -> None:
    ok = validate_generated_test(
        gen("def test_case():\n    import json\n    assert app.models.dictionary and json", ["import app.models.dictionary"]),
        CASE, {"app"}, "pytest", root=project, local_packages={"app"},
    )
    assert "import app.models.dictionary" in ok.imports and "import json" in ok.imports
    with pytest.raises(GeneratedCodeError, match="app.models.inexistente"):
        validate_generated_test(
            gen("def test_case():\n    assert app", ["import app.models.inexistente"]),
            CASE, {"app"}, "pytest", root=project, local_packages={"app"},
        )



@pytest.mark.asyncio
async def test_unexpected_validation_error_rejects_only_that_case(repo: Path, monkeypatch) -> None:
    import app.automation.service as service_module

    real = service_module.validate_generated_test
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise AttributeError("bug interno")
        return real(*args, **kwargs)

    monkeypatch.setattr(service_module, "validate_generated_test", flaky)
    async with client() as c:
        design = await make_design(c, repo)
        case_ids = [case["id"] for case in design["cases"]]
        with (
            patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
            patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
        ):
            check.return_value = True
            chat.side_effect = engineer_model
            created = await c.post(
                "/automation-proposals",
                json={"design_id": design["id"], "case_ids": case_ids, "requested_by": "ana"},
            )
    body = created.json()
    assert created.status_code == 201
    assert body["status"] == "partial"
    assert body["summary"]["tests_generated"] == len(case_ids) - 1
    assert "erro interno na validação (AttributeError)" in body["rejected"][0]["reason"]


def test_project_test_context_prefers_conftest_and_api_test_for_routes(tmp_path: Path) -> None:
    from app.automation.codegen import project_test_context

    (tmp_path / "tests" / "generated").mkdir(parents=True)
    (tmp_path / "tests" / "conftest.py").write_text("import os\nos.environ['DATABASE_URL'] = 'sqlite://'\n", encoding="utf-8")
    (tmp_path / "tests" / "test_math.py").write_text("def test_x():\n    assert 1\n", encoding="utf-8")
    (tmp_path / "tests" / "test_api.py").write_text(
        "from fastapi.testclient import TestClient\nAPI_KEY = 'abc123segredo'\n", encoding="utf-8"
    )
    (tmp_path / "tests" / "generated" / "test_ap_x.py").write_text("TestClient\n", encoding="utf-8")
    files = ["tests/conftest.py", "tests/test_math.py", "tests/test_api.py", "tests/generated/test_ap_x.py"]
    unit = {"kind": "route", "file": "app/routes.py", "existing_test_references": []}
    context = project_test_context(tmp_path, unit, files)
    assert context.startswith("# arquivo: tests/conftest.py")
    assert "# arquivo: tests/test_api.py" in context and "test_ap_x" not in context
    assert "abc123segredo" not in context  # segredos redigidos
    assert project_test_context(tmp_path, unit, []) is None


def test_testclient_without_with_produces_warning() -> None:
    imports = ["from fastapi.testclient import TestClient", "from pkg.core import app"]
    loose = validate_generated_test(
        gen("def test_case():\n    assert TestClient(app).get('/x').status_code == 200", imports),
        CASE, PACKAGES, "pytest",
    )
    scoped = validate_generated_test(
        gen("def test_case():\n    with TestClient(app) as client:\n        assert client.get('/x').status_code == 200", imports),
        CASE, PACKAGES, "pytest",
    )
    assert any("lifespan" in w for w in loose.warnings)
    assert not scoped.warnings


def test_obvious_missing_imports_are_added() -> None:
    code = (
        "def test_case():\n"
        "    buffer = io.BytesIO(b'x')\n"
        "    with pytest.raises(TypeError):\n"
        "        soma(buffer, 1)"
    )
    test = validate_generated_test(gen(code), CASE, PACKAGES, "pytest", unit_import="from pkg.core import soma")
    assert set(test.imports) == {"import io", "import pytest", "from pkg.core import soma"}


def test_bare_module_name_in_imports_becomes_import_line() -> None:
    test = validate_generated_test(
        gen("def test_case():\n    with pytest.raises(TypeError):\n        soma('a', 1)", ["pytest", "from pkg.core import soma"]),
        CASE, PACKAGES, "pytest",
    )
    assert "import pytest" in test.imports


def test_unknown_names_still_rejected_when_not_fixable() -> None:
    with pytest.raises(GeneratedCodeError, match="normalize_text"):
        validate_generated_test(
            gen("def test_case():\n    assert normalize_text('a')"), CASE, PACKAGES, "pytest",
            unit_import="from pkg.core import soma",
        )


@pytest.mark.asyncio
async def test_validate_in_sandbox_and_controlled_apply_on_repo(repo: Path) -> None:
    async with client() as c:
        design = await make_design(c, repo)
        with (
            patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
            patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
        ):
            check.return_value = True
            chat.return_value = gen(
                "def test_case():\n    assert soma(2, 3) == 5",
                ["from pkg.core import soma"],
            )
            proposal = (
                await c.post(
                    "/automation-proposals",
                    json={"design_id": design["id"], "case_ids": [design["cases"][0]["id"]], "requested_by": "ana"},
                )
            ).json()

        target_rel = next(f["path"] for f in proposal["files"] if not f["path"].endswith("__init__.py"))
        target = repo / target_rel
        assert not target.exists()

        # 1. Valida no sandbox sem modificar o repositório original.
        sandbox_res = await c.post(f"/automation-proposals/{proposal['id']}/validate-sandbox")
        assert sandbox_res.status_code == 200, sandbox_res.text
        sandbox_body = sandbox_res.json()
        assert sandbox_body["applied_in_sandbox"] is True
        assert sandbox_body["passed"] is True
        assert not target.exists()

        # 2. Aplicar no repositório original exige token de aprovação.
        denied = await c.post(
            f"/automation-proposals/{proposal['id']}/apply",
            json={"decided_by": "humano"},
        )
        assert denied.status_code == 403
        assert not target.exists()

        # 3. Com token válido e revisão, aplica no repositório original.
        applied = await c.post(
            f"/automation-proposals/{proposal['id']}/apply",
            json={"decided_by": "humano", "note": "revisado e aprovado"},
            headers={"X-Approval-Token": "test-approval-token"},
        )
        assert applied.status_code == 200, applied.text
        assert applied.json()["applied"] is True
        assert target.exists()

        # 4. Segunda tentativa falha com 409 (arquivo já existe).
        conflict = await c.post(
            f"/automation-proposals/{proposal['id']}/apply",
            json={"decided_by": "humano"},
            headers={"X-Approval-Token": "test-approval-token"},
        )
        assert conflict.status_code == 409
