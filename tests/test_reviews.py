import ast
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.api import reviews as reviews_api
from app.main import app, repository_inspector
from app.review.generated_tests import (
    asserted_statuses,
    expected_statuses,
    http_calls,
    review_test,
    route_pattern,
    verdict_for,
)
from app.review.service import combine_verdict, parse_model_review

MAIN = '''from fastapi import FastAPI
from pkg.items import router

app = FastAPI()
app.include_router(router, prefix="/api/items")
'''

ITEMS = '''from fastapi import APIRouter, HTTPException

router = APIRouter()
ITEMS = {}


@router.post("", status_code=201)
def create_item(item: dict):
    if item["name"] in ITEMS:
        raise HTTPException(status_code=409, detail="duplicado")
    ITEMS[item["name"]] = item
    return item


@router.get("/{name}")
def get_item(name: str):
    if name not in ITEMS:
        raise HTTPException(status_code=404, detail="não encontrado")
    return ITEMS[name]
'''

UNIT_CREATE = {"id": "U-001", "kind": "route", "file": "pkg/items.py", "symbol": "create_item", "line_start": 7,
               "line_end": 12, "signature": "def create_item(item: dict)", "route": "POST /api/items",
               "snippet": "def create_item(item: dict): ...", "docstring": None}
UNIT_GET = {**UNIT_CREATE, "id": "U-002", "symbol": "get_item", "line_start": 15, "line_end": 19,
            "signature": "def get_item(name: str)", "route": "GET /api/items/{name}"}


def fn(code: str) -> ast.FunctionDef:
    return ast.parse(code).body[0]  # type: ignore[return-value]


def case(**fields) -> dict:
    return {"id": "TC-001", "unit_id": "U-001", "title": "t", "type": "negativo", "preconditions": [],
            "steps": [], "test_data": [], "expected_result": "", **fields}


def rules(code: str, case_fields: dict, unit: dict = UNIT_CREATE) -> list[str]:
    return [i["rule"] for i in review_test(fn(code), case(**case_fields), unit)]


# Regras ----------------------------------------------------------------------------------


def test_helpers_extract_statuses_calls_and_route_patterns() -> None:
    f = fn("def t():\n    r = client.get(f'/api/items/{name}?x=1')\n    assert r.status_code in [404, 400]\n")
    assert asserted_statuses(f) == {404, 400}
    assert http_calls(f) == [("GET", "/api/items/X")]
    assert expected_statuses("Erro 409: nome já existe") == {409}
    method, pattern = route_pattern("GET /api/items/{name}")
    assert method == "GET" and pattern.match("/api/items/X") and not pattern.match("/api/items/X/y")


def test_good_test_is_approved() -> None:
    code = (
        "def t():\n    with TestClient(app) as client:\n"
        "        client.post('/api/items', json={'name': 'a'})\n"
        "        r = client.post('/api/items', json={'name': 'a'})\n"
        "        assert r.status_code == 409\n        assert r.json()['detail'] == 'duplicado'\n"
    )
    assert rules(code, {"expected_result": "Retorna 409 por nome duplicado"}) == []


@pytest.mark.parametrize(("code", "case_fields", "unit", "expected"), [
    ("def t():\n    client.post('/api/items')\n", {}, UNIT_CREATE, ["no-assertion"]),
    ("def t():\n    r = client.post('/api/items')\n    assert r\n", {}, UNIT_CREATE, ["weak-assertion"]),
    ("def t():\n    r = client.post('/api/items')\n    assert r.status_code == 200\n",
     {"expected_result": "Erro 409"}, UNIT_CREATE, ["status-mismatch", "missing-precondition"]),
    ("def t():\n    r = client.post('/api/items')\n    assert r.json() == {}\n",
     {"expected_result": "Status 201"}, UNIT_CREATE, ["status-not-checked"]),
    ("def t():\n    r = client.get('/api/outra')\n    assert r.status_code == 200\n",
     {}, UNIT_CREATE, ["route-mismatch"]),
    ("def t():\n    x = 1\n    assert x == 1\n", {}, UNIT_CREATE, ["route-not-called"]),
    ("def t():\n    with httpx.AsyncClient(app=app) as c:\n        r = c.post('/api/items')\n    assert r.status_code == 201\n",
     {"expected_result": "201"}, UNIT_CREATE, ["async-client-in-sync-with"]),
    ("def t():\n    with app.test_client() as c:\n        r = c.post('/api/items')\n    assert r.status_code == 201\n",
     {"expected_result": "201"}, UNIT_CREATE, ["wrong-framework-client"]),
    ("def t():\n    r = client.get('/api/items/a')\n    assert r.status_code == 200\n",
     {"expected_result": "Retorna 200", "type": "positivo"}, UNIT_GET, ["missing-precondition"]),
    ("def t():\n    r = client.post('/api/items', json={'name': 'x'})\n    assert r.status_code == 201\n",
     {"expected_result": "201", "test_data": ['name = "abc OR 1=1"']}, UNIT_CREATE, ["test-data-missing"]),
    ("def t():\n    r = client.post('/api/items')\n    assert r.status_code == 201\n",
     {"expected_result": "Status 201; lança ValueError para nome vazio"}, UNIT_CREATE, ["exception-not-checked"]),
    ("def t():\n    try:\n        r = client.post('/api/items')\n        assert r.status_code == 201\n    except Exception:\n        pass\n",
     {"expected_result": "201"}, UNIT_CREATE, ["swallowed-exception"]),
])
def test_rules_flag_known_problems(code: str, case_fields: dict, unit: dict, expected: list[str]) -> None:
    assert rules(code, case_fields, unit) == expected


def test_verdicts_and_model_can_only_raise_approved_to_adjust() -> None:
    reject = [{"rule": "x", "severity": "rejeitar", "message": ""}]
    adjust = [{"rule": "y", "severity": "ajustar", "message": ""}]
    assert verdict_for([]) == "aprovado" and verdict_for(adjust + reject) == "rejeitar"
    divergent = {"adherence": "divergente", "issues": [], "explanation": ""}
    assert combine_verdict([], divergent) == ("ajustar", "modelo")
    assert combine_verdict([], {**divergent, "adherence": "aderente"}) == ("aprovado", "modelo")
    assert combine_verdict(adjust, {**divergent, "adherence": "aderente"}) == ("ajustar", "regras")
    assert combine_verdict(reject, divergent)[0] == "rejeitar"


def test_parse_model_review_validates_and_redacts() -> None:
    raw = json.dumps({"adherence": "parcial", "issues": ["usa token sk-abcdefghijklmnopqrstu", " "], "explanation": "ok"})
    parsed = parse_model_review(raw)
    assert parsed["adherence"] == "parcial" and len(parsed["issues"]) == 1
    assert "sk-abcdefghijklmnopqrstu" not in parsed["issues"][0]
    with pytest.raises(ValueError):
        parse_model_review('{"adherence": "talvez"}')


# Serviço e API -------------------------------------------------------------------------

BAD_TEST = '''def test_tc_001():
    """TC-001 (positivo): Buscar item"""
    with TestClient(app) as client:
        response = client.get('/api/items/a')
        assert response.status_code == 200
'''
GOOD_TEST = '''def test_tc_002():
    """TC-002 (negativo): Item inexistente"""
    with TestClient(app) as client:
        response = client.get('/api/items/nada')
        assert response.status_code == 404
'''
FIXED = {
    "imports": ["from fastapi.testclient import TestClient", "from main import app"],
    "test_code": (
        "def test_case():\n    with TestClient(app) as client:\n"
        "        client.post('/api/items', json={'name': 'a'})\n"
        "        response = client.get('/api/items/a')\n"
        "        assert response.status_code == 200\n        assert response.json()['name'] == 'a'\n"
    ),
}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "svc"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "main.py").write_text(MAIN, encoding="utf-8")
    (root / "pkg" / "items.py").write_text(ITEMS, encoding="utf-8")
    repository_inspector.allowed_roots = [root]
    return root


def save_proposal(root: Path, suffix: str) -> str:
    store = reviews_api.service.artifacts
    design_id, proposal_id = f"TD-{suffix}", f"AP-{suffix}"
    store.save_design({
        "id": design_id, "repository_path": str(root), "requested_by": "ana", "status": "completed",
        "summary": {}, "units": [UNIT_GET],
        "cases": [
            case(id="TC-001", unit_id="U-002", type="positivo", expected_result="Retorna 200 com o item"),
            case(id="TC-002", unit_id="U-002", expected_result="Erro 404"),
        ],
    })
    content = "from fastapi.testclient import TestClient\nfrom main import app\n\n\n" + BAD_TEST + "\n\n" + GOOD_TEST
    store.save_proposal({
        "id": proposal_id, "design_id": design_id, "repository_path": str(root), "requested_by": "ana",
        "status": "completed", "framework": "pytest", "base_url": None, "summary": {},
        "tests": [{"case_id": "TC-001", "function": "test_tc_001", "warnings": []},
                  {"case_id": "TC-002", "function": "test_tc_002", "warnings": []}],
        "files": [{"path": "tests/generated/test_x.py", "content": content}],
    })
    return proposal_id


def client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def fake_model(*, system_prompt: str, user_prompt: str, max_output_tokens: int, response_schema: dict) -> str:
    if "revisor de QA" in system_prompt:
        payload = json.loads(user_prompt.split("\n", 2)[2])
        adherence = "parcial" if payload["caso"]["id"] == "TC-001" else "aderente"
        return json.dumps({"adherence": adherence, "issues": ["não cria o item antes"], "explanation": "e"})
    assert "revisao" in user_prompt and "problemas_encontrados" in user_prompt
    return json.dumps(FIXED)


@pytest.mark.asyncio
async def test_review_proposal_with_model_and_accepted_fix(repo: Path) -> None:
    proposal_id = save_proposal(repo, "a1a1a1a1a1a1")
    async with client() as c:
        with (
            patch("app.review.service.ollama_client.health_check", new_callable=AsyncMock) as check,
            patch("app.agents.qa_reviewer.ollama_client.chat", new_callable=AsyncMock) as chat,
        ):
            check.return_value = True
            chat.side_effect = fake_model
            created = await c.post("/reviews", json={"target_id": proposal_id, "requested_by": "ana"})
        review = created.json()
        report = await c.get(f"/reviews/{review['id']}/report")
        diff = await c.get(f"/reviews/{review['id']}/diff")
        listed = await c.get("/reviews")

    assert created.status_code == 201 and review["id"].startswith("RV-")
    first, second = review["items"]
    assert first["verdict"] == "ajustar" and [i["rule"] for i in first["issues"]] == ["missing-precondition"]
    assert first["suggestion"]["status"] == "aceita" and first["suggestion"]["issues_after"] == []
    assert second["verdict"] == "aprovado" and second["suggestion"] is None
    assert review["summary"]["by_verdict"] == {"aprovado": 1, "ajustar": 1, "rejeitar": 0}
    assert review["verdict"] == "ajustar"
    assert chat.await_count == 3  # 2 revisões + 1 correção
    assert diff.status_code == 200 and "test_rv_" in diff.text and "client.post('/api/items'" in diff.text
    assert "Testes corrigidos por sugestão do QA Reviewer" in diff.text
    assert "TC-001 · ⚠️ ajustar" in report.text and "Correção sugerida:** aceita" in report.text
    assert listed.json()[0]["id"] == review["id"]


@pytest.mark.asyncio
async def test_fix_that_does_not_improve_is_discarded(repo: Path) -> None:
    proposal_id = save_proposal(repo, "b2b2b2b2b2b2")
    same = {"imports": FIXED["imports"], "test_code": "def test_case():\n    with TestClient(app) as client:\n"
            "        r = client.get('/api/items/a')\n        assert r.status_code == 200\n"}

    def model(**kwargs) -> str:
        if "revisor de QA" in kwargs["system_prompt"]:
            return json.dumps({"adherence": "aderente", "issues": [], "explanation": "e"})
        return json.dumps(same)

    async with client() as c:
        with (
            patch("app.review.service.ollama_client.health_check", new_callable=AsyncMock) as check,
            patch("app.agents.qa_reviewer.ollama_client.chat", new_callable=AsyncMock) as chat,
        ):
            check.return_value = True
            chat.side_effect = model
            review = (await c.post("/reviews", json={"target_id": proposal_id, "requested_by": "ana"})).json()
        no_diff = await c.get(f"/reviews/{review['id']}/diff")
    assert review["items"][0]["suggestion"]["status"] == "descartada"
    assert review["files"] == [] and no_diff.status_code == 404


@pytest.mark.asyncio
async def test_rules_only_review_and_errors(repo: Path) -> None:
    proposal_id = save_proposal(repo, "c3c3c3c3c3c3")
    async with client() as c:
        with patch("app.agents.qa_reviewer.ollama_client.chat", new_callable=AsyncMock) as chat:
            rules_only = await c.post("/reviews", json={"target_id": proposal_id, "requested_by": "ana", "use_model": False})
        missing = await c.post("/reviews", json={"target_id": "AP-000000000000", "requested_by": "ana", "use_model": False})
        bad_id = await c.post("/reviews", json={"target_id": "XX-123", "requested_by": "ana"})
        not_found = await c.get("/reviews/RV-000000000000")
        with patch("app.review.service.ollama_client.health_check", new_callable=AsyncMock) as check:
            check.return_value = False
            down = await c.post("/reviews", json={"target_id": proposal_id, "requested_by": "ana"})
    body = rules_only.json()
    assert rules_only.status_code == 201 and chat.await_count == 0
    assert [i["verdict"] for i in body["items"]] == ["ajustar", "aprovado"] and body["model"] is None
    assert missing.status_code == 404
    assert bad_id.status_code == 422
    assert not_found.status_code == 404
    assert down.status_code == 503


@pytest.mark.asyncio
async def test_model_only_problem_gets_no_generated_fix(repo: Path) -> None:
    proposal_id = save_proposal(repo, "d4d4d4d4d4d4")

    def model(**kwargs) -> str:
        assert "revisor de QA" in kwargs["system_prompt"], "não deve pedir correção ao Automation Engineer"
        payload = json.loads(kwargs["user_prompt"].split("\n", 2)[2])
        adherence = "divergente" if payload["caso"]["id"] == "TC-002" else "aderente"
        return json.dumps({"adherence": adherence, "issues": ["x"] if adherence != "aderente" else [], "explanation": "e"})

    async with client() as c:
        with (
            patch("app.review.service.ollama_client.health_check", new_callable=AsyncMock) as check,
            patch("app.agents.qa_reviewer.ollama_client.chat", new_callable=AsyncMock) as chat,
            patch("app.review.service.ReviewService._suggest_test_fix", new_callable=AsyncMock) as fix,
        ):
            check.return_value = True
            chat.side_effect = model
            fix.return_value = ({"status": "descartada", "reason": "r", "code": None, "issues_after": []}, None)
            review = (await c.post("/reviews", json={"target_id": proposal_id, "requested_by": "ana"})).json()
    tc1, tc2 = review["items"]
    assert tc1["suggestion"]["status"] == "descartada"  # regra apontou: correção tentada
    assert tc2["verdict"] == "ajustar" and tc2["verdict_source"] == "modelo"
    assert tc2["suggestion"]["status"] == "não gerada" and fix.await_count == 1


def test_declared_status_rule_checks_setup_calls(repo: Path) -> None:
    from app.review.generated_tests import project_routes

    routes = project_routes(repo, ["main.py", "pkg/items.py"])
    assert {(m, p.pattern, s) for m, p, s in routes} == {
        ("POST", "^/api/items/?$", 201), ("GET", "^/api/items/[^/]+/?$", 200),
    }
    code = (
        "def t():\n    with TestClient(app) as client:\n"
        "        created = client.post('/api/items', json={'name': 'a'})\n"
        "        assert created.status_code == 200\n"
        "        r = client.get('/api/items/a')\n        assert r.status_code == 200\n"
        "        assert r.json()['name'] == 'a'\n"
    )
    found = review_test(fn(code), case(unit_id="U-002", type="positivo", expected_result="200"), UNIT_GET, routes)
    assert [(i["rule"], i["severity"]) for i in found] == [("declared-status-mismatch", "rejeitar")]
    assert "POST /api/items" in found[0]["message"] and "201" in found[0]["message"]
    # Status de erro (404, 409) vêm de HTTPException e não são comparados com o declarado.
    error = "def t():\n    r = client.post('/api/items', json={})\n    assert r.status_code == 409\n"
    assert review_test(fn(error), case(expected_result="409"), UNIT_CREATE, routes) == [
        i for i in review_test(fn(error), case(expected_result="409"), UNIT_CREATE, routes)
        if i["rule"] != "declared-status-mismatch"
    ]


# Etapa 2: casos ------------------------------------------------------------------------

from app.review.cases import allowed_statuses, review_case, unit_source  # noqa: E402


def case_rules(repo: Path, case_fields: dict, unit: dict) -> list[tuple[str, str]]:
    from app.review.generated_tests import project_routes

    routes = project_routes(repo, ["main.py", "pkg/items.py"])
    unit_code, file_code = unit_source(repo, unit)
    return [(i["rule"], i["severity"]) for i in review_case(case(**case_fields), unit, unit_code, file_code, routes)]


def test_allowed_statuses_come_from_code_declaration_and_validation(repo: Path) -> None:
    from app.review.generated_tests import project_routes

    unit_code, file_code = unit_source(repo, UNIT_CREATE)
    assert "def create_item" in unit_code
    allowed = allowed_statuses(UNIT_CREATE, unit_code, file_code, project_routes(repo, ["main.py", "pkg/items.py"]))
    assert allowed == {201, 409, 404, 422}  # 404 vem de um helper/rota do mesmo arquivo


@pytest.mark.parametrize(("fields", "unit", "expected"), [
    ({"expected_result": "Retorna 409 por nome duplicado", "preconditions": ["Item 'a' já cadastrado"]}, UNIT_CREATE, []),
    ({"expected_result": "Erro 500 de banco de dados"}, UNIT_CREATE, [("contradicts-code", "rejeitar")]),
    ({"expected_result": "Status 201 ou 503"}, UNIT_CREATE, [("contradicts-code", "ajustar")]),
    ({"expected_result": "Lança DatabaseError"}, UNIT_CREATE, [("contradicts-code", "rejeitar")]),
    ({"expected_result": "Lança KeyError se faltar o nome"}, UNIT_CREATE, []),  # implícita do Python
    ({"expected_result": "Retorna 409 por nome duplicado"}, UNIT_CREATE, [("missing-precondition", "ajustar")]),
    ({"expected_result": "Retorna 200 com o item 'a'", "unit_id": "U-002"}, UNIT_GET, [("missing-precondition", "ajustar")]),
    ({"expected_result": "Item criado com sucesso", "preconditions": []}, UNIT_CREATE, [("unverifiable-expected", "ajustar")]),
    ({"expected_result": "Status 413 para arquivo grande", "type": "seguranca"}, UNIT_CREATE, []),
])
def test_case_rules(repo: Path, fields: dict, unit: dict, expected: list) -> None:
    assert case_rules(repo, fields, unit) == expected


def save_design(root: Path, suffix: str) -> str:
    design_id = f"TD-{suffix}"
    reviews_api.service.artifacts.save_design({
        "id": design_id, "repository_path": str(root), "requested_by": "ana", "status": "completed",
        "summary": {"cases": 3}, "units": [UNIT_CREATE, UNIT_GET],
        "cases": [
            case(id="TC-001", unit_id="U-002", type="positivo", title="Buscar item", expected_result="Retorna 200 com o item"),
            case(id="TC-002", unit_id="U-001", title="Erro de banco", expected_result="Erro 500 de banco de dados"),
            case(id="TC-003", unit_id="U-002", title="Item inexistente", expected_result="Erro 404 não encontrado"),
        ],
    })
    return design_id


def case_model(*, system_prompt: str, user_prompt: str, max_output_tokens: int, response_schema: dict) -> str:
    payload = json.loads(user_prompt.split("\n", 2)[2])
    if "Avalia se um caso" in system_prompt:
        assessment = "contradiz_codigo" if payload["caso"]["id"] == "TC-002" else "coerente"
        return json.dumps({"assessment": assessment, "issues": [], "explanation": "e"})
    assert "problemas" in payload
    if payload["caso"]["id"] == "TC-001":
        return json.dumps({"title": "Buscar item existente", "preconditions": ["Item 'a' criado previamente via POST"],
                           "steps": ["GET /api/items/a"], "test_data": [], "expected_result": "Status 200 com name 'a'"})
    return json.dumps({"title": "Erro de banco", "preconditions": [], "steps": ["POST /api/items"],
                       "test_data": [], "expected_result": "Erro 500"})


@pytest.mark.asyncio
async def test_review_design_creates_corrected_design_and_warns_automation(repo: Path) -> None:
    design_id = save_design(repo, "e5e5e5e5e5e5")
    async with client() as c:
        with (
            patch("app.review.service.ollama_client.health_check", new_callable=AsyncMock) as check,
            patch("app.agents.qa_reviewer.ollama_client.chat", new_callable=AsyncMock) as chat,
        ):
            check.return_value = True
            chat.side_effect = case_model
            created = await c.post("/reviews", json={"target_id": design_id, "requested_by": "ana"})
        review = created.json()
        corrected = await c.get(f"/test-designs/{review['summary']['corrected_design_id']}")
        original = await c.get(f"/test-designs/{design_id}")
        report = await c.get(f"/reviews/{review['id']}/report")
        with (
            patch("app.automation.service.ollama_client.health_check", new_callable=AsyncMock) as check2,
            patch("app.agents.automation_engineer.ollama_client.chat", new_callable=AsyncMock) as chat2,
        ):
            check2.return_value = True
            chat2.return_value = json.dumps(FIXED)
            proposal = await c.post("/automation-proposals", json={
                "design_id": design_id, "case_ids": ["TC-002", "TC-003"], "framework": "pytest", "requested_by": "ana"})

    assert created.status_code == 201
    verdicts = {i["case_id"]: (i["verdict"], i["suggestion"] and i["suggestion"]["status"]) for i in review["items"]}
    assert verdicts == {"TC-001": ("ajustar", "aceita"), "TC-002": ("rejeitar", "descartada"), "TC-003": ("aprovado", None)}
    assert review["summary"]["removed_cases"] == ["TC-002"]
    assert chat.await_count == 5  # 3 revisões + 2 reescritas

    body = corrected.json()
    assert body["source"] == "qa-reviewer" and body["reviewed_from"] == design_id
    assert [c["id"] for c in body["cases"]] == ["TC-001", "TC-003"]
    assert body["cases"][0]["preconditions"] == ["Item 'a' criado previamente via POST"]
    assert body["cases"][0]["review"] == {"review_id": review["id"], "verdict": "ajustar", "rewritten": True}
    assert len(original.json()["cases"]) == 3  # original intacto
    assert "desenho corrigido: TD-" in report.text and "Pré-condições: Item 'a' criado" in report.text

    warnings = proposal.json()["review_warnings"]
    assert warnings == [f"TC-002 foi rejeitado na revisão {review['id']}; confira o relatório antes de aplicar."]


def test_status_reading_ignores_ids_and_update_conflict_needs_two_records(repo: Path) -> None:
    assert expected_statuses("Status 200 com id 123 e item #404") == {200}
    unit_put = {**UNIT_GET, "id": "U-003", "route": "PUT /api/items/{name}", "symbol": "get_item"}
    one = {"expected_result": "Erro 409: nome já existe", "preconditions": ["Criar item 'a'"],
           "steps": ["PUT /api/items/b com name 'a'"]}
    two = {**one, "preconditions": ["Criar item 'a' e outro item 'b'"]}
    assert ("missing-precondition", "ajustar") in case_rules(repo, one, unit_put)
    assert ("missing-precondition", "ajustar") not in case_rules(repo, two, unit_put)


# Etapa 3: relatórios -------------------------------------------------------------------

from app.review.reports import FileCache, pinned_versions, project_names, redact_finding, review_bi_line, review_finding  # noqa: E402

EXCERPTS = [{"id": "C1", "file": "pkg/items.py", "start": 7, "end": 12, "reason": "símbolo citado"}]


def bi_rules(repo: Path, section: str, text: str) -> list[tuple[str, str]]:
    known = project_names(repo, ["main.py", "pkg/items.py"])
    return [(i["rule"], i["severity"]) for i in review_bi_line(section, text, EXCERPTS, FileCache(repo), known)]


@pytest.mark.parametrize(("section", "text", "expected"), [
    ("Hipóteses de causa raiz", "- O duplicado gera 409 [código: pkg/items.py:10]", []),
    ("Hipóteses de causa raiz", "- Falha na linha [código: pkg/items.py:99]", [("citation-invalid", "rejeitar")]),
    ("Hipóteses de causa raiz", "- O 404 vem daqui [código: pkg/items.py:18]", [("citation-out-of-context", "rejeitar")]),
    ("Hipóteses de causa raiz", "- `get_item` não valida [código: pkg/items.py:10]", [("citation-mismatch", "ajustar")]),
    ("Hipóteses de causa raiz", "- Falta `validate_payload()` [código: pkg/items.py:9]", [("invented-name", "ajustar")]),
    ("Fatos observados", "- O código verifica `ITEMS` antes de salvar", [("fact-without-evidence", "ajustar")]),
    ("Fatos observados", "- A função `save_to_db` grava o item",
     [("invented-name", "ajustar"), ("fact-without-evidence", "rejeitar")]),
    ("Fatos observados", "- O código de resposta foi 500 em `/api/items`", []),
    ("Passos para reproduzir", "1. Chamar `save_to_db` [código: pkg/items.py:99]", []),
])
def test_investigation_line_rules(repo: Path, section: str, text: str, expected: list) -> None:
    assert bi_rules(repo, section, text) == expected


def test_finding_rules_leak_invented_fix_and_versions(repo: Path) -> None:
    (repo / "config.py").write_text('API_KEY = "abc123segredo"\n', encoding="utf-8")
    site = repo / ".venv" / "lib" / "python3.12" / "site-packages" / "fastapi"
    site.mkdir(parents=True)
    (site / "__init__.py").write_text("def File(default=None, max_length=None):\n    pass\n", encoding="utf-8")
    (repo / "requirements.txt").write_text("fastapi==0.110.0\n", encoding="utf-8")
    files, pins = FileCache(repo), pinned_versions(repo)
    known = project_names(repo, ["main.py", "pkg/items.py", "config.py"])

    secret = {"id": "SF-001", "rule": "hardcoded-secret", "file": "config.py", "line": 1,
              "evidence": "API_KEY = <REDACTED_SECRET>",
              "triage": {"assessment": "provavel", "explanation": "o valor abc123segredo está no código", "fix": "Use os.getenv('API_KEY')."}}
    assert [i["rule"] for i in review_finding(secret, files, known, pins)] == ["secret-leak"]
    clean = redact_finding(secret, files)
    assert "abc123segredo" not in json.dumps(clean) and review_finding(clean, files, known, pins) == []

    def fix(text: str) -> list[str]:
        finding = {"id": "SF-002", "rule": "upload-without-size-limit", "file": "pkg/items.py", "line": 8,
                   "triage": {"assessment": "provavel", "fix": text}}
        return [i["message"] for i in review_finding(finding, files, known, pins)]

    assert fix("Use `File(max_length=1024)`.") == []
    assert "max_upload" in fix("Use `File(max_upload=1024)`.")[0]
    assert "projeto fixa 0.110.0" in fix("Atualize para fastapi==0.99.1.")[0]


def bi_report() -> str:
    return "\n".join([
        "## Resumo da falha", "Duplicado devolve 409.", "",
        "## Fatos observados",
        "- O código verifica `ITEMS` antes de salvar",
        "- A função `save_to_db` grava o item", "",
        "## Hipóteses de causa raiz",
        "- O 409 vem do nome repetido [código: pkg/items.py:10]",
        "- Não há tratamento de nomes duplicados.",
    ])


def report_model(*, system_prompt: str, user_prompt: str, max_output_tokens: int, response_schema: dict) -> str:
    payload = json.loads(user_prompt.split("\n", 2)[2])
    if "relatório de investigação de bug" in system_prompt and "Corrige UMA linha" not in system_prompt:
        assert "# pkg/items.py:7-12" in payload["codigo_lido_na_investigacao"]
        return json.dumps({"assessment": "duvidoso", "explanation": "e", "problems": [
            {"quote": "Não há tratamento de nomes duplicados", "kind": "contradicao", "explanation": "linha 9 trata",
             "code_file": "pkg/items.py", "code_line": 9, "code_quote": 'if item["name"] in ITEMS:'},
            # inventado: o trecho não existe no código -> descartado
            {"quote": "O 409 vem do nome repetido", "kind": "contradicao", "explanation": "x",
             "code_file": "pkg/items.py", "code_line": 10, "code_quote": "raise ConflictError()"},
        ]})
    if "Corrige UMA linha" in system_prompt:
        if "ITEMS" in payload["linha"]:
            return json.dumps({"action": "reescrever",
                               "text": "O código verifica `ITEMS` antes de salvar [código: pkg/items.py:9]"})
        return json.dumps({"action": "reescrever", "text": "- A função `persist_item` grava"})
    if "revisando a triagem" in system_prompt:
        assert "<SEGREDO_REAL_OCULTO" in payload["codigo"] and "abc123segredo" not in user_prompt
        quote = payload.get("quote_override", "API_KEY =")
        return json.dumps({"assessment": "provavel", "fix_valid": "sim", "evidence_line": 1,
                           "evidence_quote": quote, "issues": [], "explanation": "real"})
    raise AssertionError(system_prompt[:40])


@pytest.mark.asyncio
async def test_review_investigation_creates_corrected_report(repo: Path) -> None:
    store = reviews_api.service.investigations
    store.save_investigation({
        "id": "BI-a1a1a1a1a1a1", "repository_path": str(repo), "requested_by": "ana", "status": "completed",
        "source_note": "Análise estática.", "report": bi_report(), "sections": {}, "excerpts": EXCERPTS,
        "commits": [], "citation_check": {},
    })
    async with client() as c:
        with (
            patch("app.review.service.ollama_client.health_check", new_callable=AsyncMock) as check,
            patch("app.agents.qa_reviewer.ollama_client.chat", new_callable=AsyncMock) as chat,
        ):
            check.return_value = True
            chat.side_effect = report_model
            created = await c.post("/reviews", json={"target_id": "BI-a1a1a1a1a1a1", "requested_by": "ana"})
        review = created.json()
        report = await c.get(f"/reviews/{review['id']}/report")

    assert created.status_code == 201, created.text
    by_line = {i.get("line"): (i["verdict"], i["suggestion"] and i["suggestion"]["status"]) for i in review["items"]}
    assert by_line == {
        5: ("ajustar", "aceita"),        # fato sem citação: reescrito com citação
        6: ("rejeitar", "descartada"),   # nome inventado de novo: retirado
        10: ("ajustar", "não gerada"),   # contradição apontada só pelo modelo
        None: ("ajustar", None),         # visão geral (duvidoso)
    }
    corrected = store.get_investigation(review["summary"]["corrected_id"])
    assert corrected["reviewed_from"] == "BI-a1a1a1a1a1a1" and corrected["source"] == "qa-reviewer"
    assert "- O código verifica `ITEMS` antes de salvar [código: pkg/items.py:9]" in corrected["report"]
    assert "save_to_db" not in corrected["report"]
    assert corrected["citation_check"]["citations_valid"] is True
    assert "save_to_db" in store.get_investigation("BI-a1a1a1a1a1a1")["report"]  # original intacto
    assert "Nova linha:" in report.text and "versão corrigida: BI-" in report.text
    overall = next(i for i in review["items"] if i.get("line") is None)
    assert overall["model"]["unproven_discarded"] == 1


@pytest.mark.asyncio
async def test_review_scan_redacts_leak_and_flags_dismissed_real_finding(repo: Path) -> None:
    (repo / "config.py").write_text('API_KEY = "abc123segredo"\n', encoding="utf-8")
    store = reviews_api.service.scans
    store.save_scan({
        "id": "SS-b2b2b2b2b2b2", "repository_path": str(repo), "requested_by": "ana", "status": "completed",
        "source_note": "Estática.", "design_id": None,
        "summary": {"findings": 2, "by_severity": {"critica": 0, "alta": 1, "media": 0, "baixa": 1}, "triaged": 1},
        "findings": [
            {"id": "SF-001", "rule": "hardcoded-secret", "file": "config.py", "line": 1, "status": "dismissed",
             "evidence": "API_KEY = <REDACTED_SECRET>", "description": "d", "recommendation": "r",
             "triage": {"assessment": "possivel_falso_positivo", "explanation": "o valor é abc123segredo, de teste",
                        "impact": "i", "fix": "Use variável de ambiente."}},
            {"id": "SF-002", "rule": "unpinned-dependency", "file": "requirements.txt", "line": 1,
             "status": "open", "evidence": "fastapi", "description": "d", "recommendation": "r", "triage": None},
        ],
    })
    async with client() as c:
        with (
            patch("app.review.service.ollama_client.health_check", new_callable=AsyncMock) as check,
            patch("app.agents.qa_reviewer.ollama_client.chat", new_callable=AsyncMock) as chat,
        ):
            check.return_value = True
            chat.side_effect = report_model
            created = await c.post("/reviews", json={"target_id": "SS-b2b2b2b2b2b2", "requested_by": "ana"})
    review = created.json()
    assert created.status_code == 201, created.text
    assert [i["finding_id"] for i in review["items"]] == ["SF-001"]  # sem triagem e sem problema: fora
    item = review["items"][0]
    assert item["verdict"] == "rejeitar" and item["model"]["second_opinion"] == "provavel"
    assert review["summary"]["second_opinion_disagrees"] == ["SF-001"]
    corrected = store.get_scan(review["summary"]["corrected_id"])
    assert "abc123segredo" not in json.dumps(corrected)
    assert [f["id"] for f in corrected["findings"]] == ["SF-001", "SF-002"]  # achados nunca saem
    assert corrected["findings"][0]["review"]["second_opinion"] == "provavel"
    assert corrected["findings"][0]["status"] == "dismissed"


def test_stdlib_calls_are_checked_for_real() -> None:
    from app.review.reports import stdlib_names

    assert stdlib_names("os.getenv('X') os.environ.get('Y')") == {"os", "getenv", "environ", "get"}
    assert stdlib_names("os.read_secret_safely()") == set()


def test_hypothesis_about_unseen_code_and_code_sent_to_model_is_redacted(repo: Path) -> None:
    from app.review.service import numbered_lines, scrub

    assert bi_rules(repo, "Hipóteses de causa raiz", "- Falta tratar `UnicodeDecodeError` no upload") == [
        ("hypothesis-without-evidence", "ajustar")]
    assert bi_rules(repo, "Hipóteses de causa raiz", "- O dicionário `ITEMS` aceita duplicados") == []
    (repo / "config.py").write_text('DB = "postgresql://u:abc123segredo@h/db"\nAPI_KEY = "abc123segredo"\n', encoding="utf-8")
    code = numbered_lines(FileCache(repo), "config.py", 1)
    assert "abc123segredo" not in code
    assert "<SEGREDO_REAL_OCULTO: senha em URL>@" in code and "<SEGREDO_REAL_OCULTO: valor literal" in code
    model = {"explanation": "a chave abc123segredo é de exemplo", "issues": ["abc123segredo"], "adherence": "x"}
    assert "abc123segredo" not in json.dumps(scrub(model, ["abc123segredo"]))


@pytest.mark.parametrize(("fix", "flagged"), [
    ('Use `cursor.execute("CREATE DATABASE %s", (target_db,))`.', True),
    ("Use `cur.execute('DROP TABLE IF EXISTS ?', (t,))`", True),
    ('`text("SELECT * FROM :tabela")`', True),
    ('Use `cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", (target_db,))`.', False),
    ("Use `sql.SQL('CREATE DATABASE {}').format(sql.Identifier(target_db))`.", False),
])
def test_driver_parameter_as_sql_identifier_is_flagged(repo: Path, fix: str, flagged: bool) -> None:
    finding = {"id": "SF-1", "rule": "sql-injection", "file": "pkg/items.py", "line": 9,
               "triage": {"assessment": "provavel", "fix": fix}}
    known = project_names(repo, ["main.py", "pkg/items.py"]) | {"cursor", "target_db", "cur", "sql", "SQL", "Identifier", "format", "text"}
    messages = [i["message"] for i in review_finding(finding, FileCache(repo), known, {})]
    assert any("parâmetro de driver" in m for m in messages) is flagged


def test_second_opinion_without_proof_does_not_raise(repo: Path) -> None:
    from app.review.service import parse_finding_review

    (repo / "config.py").write_text('API_KEY = "abc123segredo"\n', encoding="utf-8")
    finding = {"id": "SF-1", "rule": "hardcoded-secret", "file": "config.py", "line": 1, "status": "open",
               "triage": {"assessment": "possivel_falso_positivo"}}
    raw = lambda quote: json.dumps({"assessment": "provavel", "fix_valid": "sim", "evidence_line": 1,
                                    "evidence_quote": quote, "issues": [], "explanation": "e"})
    proven = parse_finding_review(raw('API_KEY = "<REDACTED_SECRET>"'), finding, FileCache(repo))
    invented = parse_finding_review(raw("SECRET = load()"), finding, FileCache(repo))
    assert (proven["adherence"], proven["evidence_proven"]) == ("divergente", True)
    assert (invented["adherence"], invented["evidence_proven"]) == ("aderente", False)


def test_model_sees_whole_function(repo: Path) -> None:
    from app.review.service import numbered_lines

    code = numbered_lines(FileCache(repo), "pkg/items.py", 18, context=1)
    assert code.splitlines()[0].startswith("15: @router.get") and code.splitlines()[-1].startswith("19:")


def test_long_function_window_keeps_finding_line_and_body(tmp_path: Path) -> None:
    from app.review.service import MAX_FINDING_CODE_CHARS, code_range, numbered_lines, quote_found

    body = "\n".join(f"    x{i} = 'linha de corpo número {i} com algum texto'" for i in range(150))
    (tmp_path / "m.py").write_text(f"def big(file):\n{body}\n", encoding="utf-8")
    files = FileCache(tmp_path)
    start, end = code_range(files, "m.py", 1)
    assert start == 1 and end > 20  # cabeçalho + corpo, não ±8
    assert len(numbered_lines(files, "m.py", 1)) <= MAX_FINDING_CODE_CHARS + 200
    (tmp_path / "c.py").write_text('URL = "postgresql://u:abc123segredo@h/db"\n', encoding="utf-8")
    assert quote_found(FileCache(tmp_path), "c.py", 1, 'postgresql://u:<SEGREDO_REAL_OCULTO: senha em URL>@h/db')
