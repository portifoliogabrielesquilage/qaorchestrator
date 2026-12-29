import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app, repository_inspector
from app.repositories.inspector import RepositoryInspector
from app.test_design.export import to_markdown
from app.test_design.service import BatchParseError, coverage, validate_cases
from app.test_design.units import batch_units, discover_units_with_model, extract_units

SOURCE = '''
from fastapi import FastAPI
app = FastAPI()

API_KEY = "sk-abcdefghijklmnopqrstuvwxyz"


@app.post("/items")
async def create_item(name: str) -> dict:
    """Cria um item."""
    if not name:
        raise ValueError("nome obrigatório")
    return {"name": name}


def soma(a: int, b: int) -> int:
    return a + b


def _interna() -> None:
    pass


class Calculadora:
    def dividir(self, a: float, b: float) -> float:
        if b == 0:
            raise ZeroDivisionError
        return a / b

    def _privado(self) -> None:
        pass
'''


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pkg" / "core.py").write_text(SOURCE, encoding="utf-8")
    (root / "pkg" / "outro.py").write_text("def multiplica(a, b):\n    return a * b\n", encoding="utf-8")
    (root / "tests" / "test_core.py").write_text(
        "from pkg.core import soma\n\ndef test_soma():\n    assert soma(1, 2) == 3\n", encoding="utf-8"
    )
    (root / ".env").write_text("TOKEN=segredo", encoding="utf-8")
    repository_inspector.allowed_roots = [root]
    return root


# Extração -----------------------------------------------------------------------


def test_extract_units_finds_routes_functions_and_methods(repo: Path) -> None:
    result = extract_units(RepositoryInspector([repo]), str(repo), max_units=10)
    found = {(u.kind, u.route or u.symbol) for u in result.units}

    assert found == {
        ("route", "POST /items"),
        ("function", "soma"),
        ("function", "multiplica"),
        ("method", "Calculadora.dividir"),
    }
    assert result.units[0].kind == "route"  # endpoints primeiro
    assert [u.id for u in result.units] == ["U-001", "U-002", "U-003", "U-004"]
    assert "tests/test_core.py" not in result.files_analyzed


def test_extract_units_marks_existing_tests_and_redacts_code(repo: Path) -> None:
    result = extract_units(RepositoryInspector([repo]), str(repo), max_units=10, include_private=True)
    units = {u.symbol: u for u in result.units}

    assert units["soma"].existing_test_references == ["tests/test_core.py"]
    assert units["multiplica"].existing_test_references == []
    assert "_interna" in units and "Calculadora._privado" in units
    assert all("sk-abcdefghijklmnopqrstuvwxyz" not in u.snippet for u in result.units)


def test_extract_units_respects_paths_and_limit(repo: Path) -> None:
    only_other = extract_units(RepositoryInspector([repo]), str(repo), paths=["pkg/outro.py"])
    limited = extract_units(RepositoryInspector([repo]), str(repo), max_units=2)

    assert [u.symbol for u in only_other.units] == ["multiplica"]
    assert len(limited.units) == 2 and limited.total_units_found == 4
    with pytest.raises(ValueError):
        extract_units(RepositoryInspector([repo]), str(repo), paths=["../fora"])


def test_extract_units_supports_project_languages(tmp_path: Path) -> None:
    files = {
        "src/OrderService.java": "public class OrderService {\n  public String findOrder(String id) { return id; }\n}\n",
        "src/OrderService.cs": "public class OrderService {\n  public async Task<string> FindOrder(string id) { return id; }\n}\n",
        "src/orders.ts": "export function findOrder(id: string): string { return id; }\n",
        "src/orders.js": "export const findOrder = (id) => { return id; };\n",
        "src/orders.go": "package orders\nfunc FindOrder(id string) string { return id }\n",
        "src/orders.ex": "defmodule Orders do\n  def find_order(id) do\n    id\n  end\nend\n",
        "src/orders.rb": "class Orders\n  def find_order(id)\n    id\n  end\nend\n",
        "tests/OrderServiceTest.java": "class OrderServiceTest { @Test void findOrder() {} }\n",
        "tests/orders_test.go": "package orders\nfunc TestFindOrder(t *testing.T) {}\n",
        "tests/orders_test.exs": "defmodule OrdersTest do\n  test \"find\" do\n  end\nend\n",
        "spec/orders_spec.rb": "describe Orders do\n  it 'finds' do\n  end\nend\n",
    }
    for relative, content in files.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    inspector = RepositoryInspector([tmp_path])
    result = extract_units(inspector, str(tmp_path), max_units=20)
    found = {(unit.language, unit.symbol) for unit in result.units}

    assert {language for language, _ in found} == {
        "Java", "C#", "TypeScript", "JavaScript", "Go", "Elixir", "Ruby"
    }
    assert {symbol for _, symbol in found} >= {
        "findOrder", "FindOrder", "find_order"
    }
    assert result.unsupported_files == 0
    assert any("tests/OrderServiceTest.java" in refs for unit in result.units for refs in [unit.existing_test_references])


@pytest.mark.asyncio
async def test_model_unit_discovery_accepts_only_deterministically_confirmed_units(repo: Path) -> None:
    baseline = extract_units(RepositoryInspector([repo]), str(repo), max_units=10)
    provider = Mock()
    provider.chat = AsyncMock(
        return_value=json.dumps(
            {
                "units": [
                    {"file": "pkg/core.py", "symbol": "soma", "kind": "function", "line_start": 17, "line_end": 18},
                    {"file": "pkg/core.py", "symbol": "inventada", "kind": "function", "line_start": 1, "line_end": 2},
                    {"file": "pkg/outro.py", "symbol": "multiplica", "kind": "function", "line_start": 1, "line_end": 99},
                ]
            }
        )
    )
    with patch("app.test_design.units.get_llm_provider", return_value=provider):
        filtered, status = await discover_units_with_model(
            RepositoryInspector([repo]), str(repo), baseline, None, max_units=10
        )

    assert status == "modelo-filtrado"
    assert [unit.symbol for unit in filtered.units] == ["soma", "multiplica"]
    assert [unit.id for unit in filtered.units] == ["U-001", "U-002"]
    provider.chat.assert_awaited_once()


def test_batch_units_respects_size_and_count(repo: Path) -> None:
    units = extract_units(RepositoryInspector([repo]), str(repo), max_units=10).units
    batches = batch_units(units, max_per_batch=3)

    assert [len(b) for b in batches] == [3, 1]
    assert [len(b) for b in batch_units(units, max_batch_bytes=1)] == [1, 1, 1, 1]


# Validação ----------------------------------------------------------------------


def _case(**overrides) -> dict:
    return {
        "unit_id": "U-001",
        "title": "Cria item com nome válido",
        "type": "positivo",
        "preconditions": [],
        "steps": ["Enviar POST /items com name='a'"],
        "test_data": ["name='a'"],
        "expected_result": "Retorna {'name': 'a'}",
        "priority": "alta",
        **overrides,
    }


def test_validate_cases_accepts_valid_and_rejects_invalid(repo: Path) -> None:
    units = extract_units(RepositoryInspector([repo]), str(repo), max_units=1).units
    raw = json.dumps(
        {
            "cases": [
                _case(),
                _case(title="  cria ITEM com nome válido "),  # duplicado
                _case(unit_id="U-999", title="Outro"),
                _case(type="smoke", title="Tipo inválido"),
                _case(steps=[], title="Sem passos"),
                _case(expected_result="", title="Sem resultado"),
                _case(title="Nome vazio", type="negativo", priority="urgente"),
                _case(title="Excedente", type="borda"),
            ]
        }
    )

    accepted, rejected = validate_cases(raw, units, max_cases_per_unit=2)

    assert [c["title"] for c in accepted] == ["Cria item com nome válido", "Nome vazio"]
    assert accepted[1]["priority"] == "media"  # prioridade inválida vira média
    assert accepted[0]["trace"]["route"] == "POST /items"
    assert accepted[0]["status"] == "proposto, não executado"
    reasons = [r["reason"] for r in rejected]
    assert "duplicado" in reasons
    assert any("unit_id desconhecido" in r for r in reasons)
    assert any("tipo inválido" in r for r in reasons)
    assert "sem passos" in reasons and "resultado esperado vazio" in reasons
    assert "excede o máximo de casos por unidade" in reasons


def test_validate_cases_rejects_truncated_json(repo: Path) -> None:
    units = extract_units(RepositoryInspector([repo]), str(repo), max_units=1).units
    with pytest.raises(BatchParseError):
        validate_cases('{"cases": [{"unit_id": "U-0', units, 4)


def test_coverage_reports_gaps(repo: Path) -> None:
    units = extract_units(RepositoryInspector([repo]), str(repo), max_units=2).units
    cases = [{"id": "TC-001", "unit_id": units[0].id, "type": "positivo"}]
    summary, gaps = coverage(units, cases)

    assert summary[0]["case_ids"] == ["TC-001"]
    assert {"unit_id": units[0].id, "gap": "sem caso negativo"} in gaps
    assert {"unit_id": units[1].id, "gap": "nenhum caso proposto"} in gaps


# API ------------------------------------------------------------------------------


def client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def fake_model(**kwargs) -> str:
    unit_ids = kwargs["response_schema"]["properties"]["cases"]["items"]["properties"]["unit_id"]["enum"]
    return json.dumps(
        {
            "cases": [
                _case(unit_id=uid, title=f"{kind} de {uid}", type=kind)
                for uid in unit_ids
                for kind in ("positivo", "negativo")
            ]
        }
    )


@pytest.mark.asyncio
async def test_create_design_end_to_end_with_exports(repo: Path) -> None:
    with (
        patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
        patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
    ):
        check.return_value = True
        chat.side_effect = fake_model
        async with client() as c:
            created = await c.post(
                "/test-designs",
                json={"repository_path": str(repo), "requested_by": "ana", "max_units": 4, "discover_units": False},
            )
            body = created.json()
            fetched = await c.get(f"/test-designs/{body['id']}")
            md = await c.get(f"/test-designs/{body['id']}/export?format=markdown")
            js = await c.get(f"/test-designs/{body['id']}/export?format=json")
            listing = await c.get("/test-designs")

    assert created.status_code == 201
    assert body["status"] == "completed"
    assert body["summary"]["units_selected"] == 4
    assert body["summary"]["batches"] == 2
    assert [c["id"] for c in body["cases"]] == [f"TC-{i:03d}" for i in range(1, 9)]
    assert all(g["gap"] == "sem caso borda" for g in body["gaps"])
    assert "não são requisitos confirmados" in body["source_note"]
    assert fetched.json()["cases"] == body["cases"]
    assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown")
    assert "# Casos de teste" in md.text and "TC-001" in md.text and "POST /items" in md.text
    assert js.json()["id"] == body["id"]
    assert any(d["id"] == body["id"] for d in listing.json())
    # O código enviado ao modelo é redigido e marcado como não confiável.
    prompt = chat.call_args_list[0].kwargs["user_prompt"]
    assert "não confiáveis" in prompt and "sk-abcdefghijklmnopqrstuvwxyz" not in prompt


@pytest.mark.asyncio
async def test_create_design_can_use_model_discovery_with_rule_filter(repo: Path) -> None:
    def model(**kwargs) -> str:
        if "units" in kwargs["response_schema"]["properties"]:
            return json.dumps(
                {
                    "units": [
                        {"file": "pkg/core.py", "symbol": "soma", "kind": "function", "line_start": 17, "line_end": 18},
                        {"file": "pkg/core.py", "symbol": "inventada", "kind": "function", "line_start": 1, "line_end": 2},
                    ]
                }
            )
        return fake_model(**kwargs)

    with (
        patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
        patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
    ):
        check.return_value = True
        chat.side_effect = model
        async with client() as c:
            response = await c.post(
                "/test-designs",
                json={"repository_path": str(repo), "requested_by": "ana", "max_units": 1},
            )

    body = response.json()
    assert response.status_code == 201
    assert body["options"]["discover_units"] is True
    assert body["summary"]["unit_discovery"] == "modelo-filtrado"
    assert [unit["symbol"] for unit in body["units"]] == ["soma"]
    assert chat.await_count == 2


@pytest.mark.asyncio
async def test_partial_design_when_a_batch_fails(repo: Path) -> None:
    responses = iter(['{"cases": [', None])

    def side_effect(**kwargs):
        value = next(responses)
        return value if value is not None else fake_model(**kwargs)

    with (
        patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
        patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
    ):
        check.return_value = True
        chat.side_effect = side_effect
        async with client() as c:
            body = (
                await c.post(
                    "/test-designs",
                    json={"repository_path": str(repo), "requested_by": "ana", "max_units": 4, "discover_units": False},
                )
            ).json()

    assert body["status"] == "partial"
    assert body["batch_errors"][0]["batch"] == 1
    assert "JSON inválido" in body["batch_errors"][0]["error"]
    assert body["cases"]  # o lote 2 foi aproveitado


@pytest.mark.asyncio
async def test_extract_only_does_not_call_model(repo: Path) -> None:
    with patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat:
        async with client() as c:
            body = (
                await c.post(
                    "/test-designs",
                    json={"repository_path": str(repo), "requested_by": "ana", "generate": False, "discover_units": False},
                )
            ).json()

    chat.assert_not_awaited()
    assert body["status"] == "extracted"
    assert body["cases"] == [] and len(body["units"]) == 4


@pytest.mark.asyncio
async def test_design_errors(repo: Path, tmp_path: Path) -> None:
    outside = tmp_path / "fora"
    outside.mkdir()
    with patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check:
        check.return_value = False
        async with client() as c:
            denied = await c.post("/test-designs", json={"repository_path": str(outside), "requested_by": "a"})
            bad_path = await c.post(
                "/test-designs",
                json={"repository_path": str(repo), "requested_by": "a", "paths": ["../x"]},
            )
            offline = await c.post("/test-designs", json={"repository_path": str(repo), "requested_by": "a"})
            missing = await c.get("/test-designs/TD-000000000000")

    assert denied.status_code == 403
    assert bad_path.status_code == 400
    assert offline.status_code == 503
    assert missing.status_code == 404


def test_markdown_export_handles_empty_units() -> None:
    md = to_markdown(
        {
            "id": "TD-x", "repository_path": "/r", "created_at": "agora", "requested_by": "a",
            "status": "extracted", "model": None, "source_note": "nota",
            "summary": {"units_selected": 1, "units_found": 1, "cases": 0, "rejected_cases": 0},
            "batch_errors": [], "gaps": [{"unit_id": "U-001", "gap": "nenhum caso proposto"}],
            "units": [{"id": "U-001", "route": None, "symbol": "f", "file": "a.py", "line_start": 1,
                       "line_end": 2, "signature": "def f()", "existing_test_references": []}],
            "cases": [],
        }
    )
    assert "_Nenhum caso proposto._" in md and "## Lacunas" in md


def test_truncated_json_keeps_complete_cases(repo: Path) -> None:
    from app.test_design.service import parse_model_output

    units = extract_units(RepositoryInspector([repo]), str(repo), max_units=1).units
    full = json.dumps({"cases": [_case(), _case(title="Nome vazio", type="negativo")]})
    truncated = full[:-2] + ', {"unit_id": "U-001", "title": "Cort'

    items, was_truncated = parse_model_output(truncated)
    accepted, _ = validate_cases(truncated, units, max_cases_per_unit=4)

    assert was_truncated is True and len(items) == 2
    assert [c["title"] for c in accepted] == ["Cria item com nome válido", "Nome vazio"]


@pytest.mark.asyncio
async def test_truncated_batch_is_partial_with_warning(repo: Path) -> None:
    def truncated_model(**kwargs) -> str:
        return fake_model(**kwargs)[:-3]  # corta o fim do JSON

    with (
        patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
        patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
    ):
        check.return_value = True
        chat.side_effect = truncated_model
        async with client() as c:
            body = (
                await c.post(
                    "/test-designs",
                    json={"repository_path": str(repo), "requested_by": "ana", "paths": ["pkg/outro.py"], "discover_units": False},
                )
            ).json()
            md = (await c.get(f"/test-designs/{body['id']}/export")).text

    assert body["status"] == "partial"
    assert body["batch_errors"] == []
    assert len(body["cases"]) == 1  # o caso completo foi aproveitado
    assert "cortada" in body["batch_warnings"][0]["warning"]
    assert "## Avisos de geração" in md


def test_project_modules_are_not_classified_as_tests() -> None:
    root = Path(__file__).resolve().parents[1]
    inventory = RepositoryInspector([root]).inspect(str(root), max_files=1000)

    assert inventory.test_files
    assert all(path.startswith("tests/") for path in inventory.test_files)


@pytest.mark.asyncio
async def test_per_type_mode_makes_one_call_per_unit_and_type(repo: Path) -> None:
    def per_type_model(**kwargs) -> str:
        props = kwargs["response_schema"]["properties"]["cases"]["items"]["properties"]
        unit_id, case_type = props["unit_id"]["enum"][0], props["type"]["enum"]
        assert len(case_type) == 1  # o schema só aceita o tipo pedido
        assert kwargs["response_schema"]["properties"]["cases"]["minItems"] == 1
        if case_type[0] == "borda" and unit_id == "U-002":
            return '{"cases": []}'  # tipo não aplicável
        return json.dumps(
            {"cases": [_case(unit_id=unit_id, type=case_type[0], title=f"{case_type[0]} {unit_id}")]}
        )

    with (
        patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
        patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
    ):
        check.return_value = True
        chat.side_effect = per_type_model
        async with client() as c:
            body = (
                await c.post(
                    "/test-designs",
                    json={"repository_path": str(repo), "requested_by": "ana", "max_units": 2, "mode": "per_type", "discover_units": False},
                )
            ).json()

    assert chat.await_count == 6  # 2 unidades x 3 tipos
    prompts = [call.kwargs["user_prompt"] for call in chat.call_args_list]
    assert sum("SOMENTE casos do tipo 'negativo'" in p for p in prompts) == 2
    assert all("no mínimo 1" in p for p in prompts)
    assert all(call.kwargs["max_output_tokens"] == 1200 for call in chat.call_args_list)
    assert body["status"] == "completed"
    assert body["options"]["mode"] == "per_type"
    assert body["summary"]["batches"] == 6
    assert len(body["cases"]) == 5
    assert {c["type"] for c in body["cases"]} == {"positivo", "negativo", "borda"}
    assert body["gaps"] == [{"unit_id": "U-002", "gap": "sem caso borda"}]
    statuses = [(c["unit_ids"][0], c["case_type"], c["status"]) for c in body["generation_calls"]]
    assert ("U-002", "borda", "empty") in statuses


def test_validate_cases_rejects_wrong_type_in_per_type_mode(repo: Path) -> None:
    units = extract_units(RepositoryInspector([repo]), str(repo), max_units=1).units
    raw = json.dumps({"cases": [_case(type="positivo"), _case(type="negativo", title="Erro")]})

    accepted, rejected = validate_cases(raw, units, 4, expected_type="negativo")

    assert [c["type"] for c in accepted] == ["negativo"]
    assert rejected[0]["reason"] == "tipo diferente do solicitado (negativo)"


@pytest.mark.asyncio
async def test_duplicates_across_calls_are_removed(repo: Path) -> None:
    def same_title(**kwargs) -> str:
        props = kwargs["response_schema"]["properties"]["cases"]["items"]["properties"]
        return json.dumps(
            {"cases": [_case(unit_id=props["unit_id"]["enum"][0], type=props["type"]["enum"][0], title="Mesmo título")]}
        )

    with (
        patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
        patch("app.core.llm.llm_provider.chat", new_callable=AsyncMock) as chat,
    ):
        check.return_value = True
        chat.side_effect = same_title
        async with client() as c:
            body = (
                await c.post(
                    "/test-designs",
                    json={"repository_path": str(repo), "requested_by": "ana", "max_units": 1, "mode": "per_type", "discover_units": False},
                )
            ).json()

    assert len(body["cases"]) == 1
    assert [r["reason"] for r in body["rejected_cases"]] == ["duplicado entre chamadas"] * 2


def test_routes_include_router_prefixes(tmp_path: Path) -> None:
    from app.test_design.units import full_route, router_prefixes

    root = tmp_path / "svc"
    (root / "app" / "routes").mkdir(parents=True)
    (root / "app" / "__init__.py").write_text("", encoding="utf-8")
    (root / "app" / "config.py").write_text(
        "class Settings:\n    api_prefix: str = '/api'\nsettings = Settings()\n", encoding="utf-8"
    )
    (root / "app" / "main.py").write_text(
        "from fastapi import FastAPI\nfrom app.config import settings\nfrom app.routes import api_router\n"
        "app = FastAPI()\napp.include_router(api_router, prefix=settings.api_prefix)\n",
        encoding="utf-8",
    )
    (root / "app" / "routes" / "__init__.py").write_text(
        "from fastapi import APIRouter\nfrom app.routes import items\n"
        "api_router = APIRouter()\napi_router.include_router(items.router)\n",
        encoding="utf-8",
    )
    (root / "app" / "routes" / "items.py").write_text(
        "from fastapi import APIRouter\nrouter = APIRouter(prefix='/items')\n\n"
        "@router.get('/{item_id}')\ndef get_item(item_id: int):\n    return item_id\n\n"
        "@router.post('')\ndef create_item():\n    return 1\n",
        encoding="utf-8",
    )
    files = ["app/__init__.py", "app/config.py", "app/main.py", "app/routes/__init__.py", "app/routes/items.py"]
    assert router_prefixes(root, files)[("app/routes/items.py", "router")] == "/api/items"

    repository_inspector.allowed_roots = [root]
    result = extract_units(repository_inspector, str(root), paths=["app/routes/items.py"])
    assert {u.route for u in result.units} == {"GET /api/items/{item_id}", "POST /api/items"}
    # Desenhos antigos guardam só o caminho do decorador; a rota é recalculada.
    old_unit = {"kind": "route", "file": "app/routes/items.py", "symbol": "get_item", "route": "GET /{item_id}"}
    assert full_route(root, files, old_unit) == "GET /api/items/{item_id}"
