import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app, repository_inspector
from app.orchestration.quality_gate import GateInput, QualityGateEvaluator
from app.repositories.inspector import RepositoryInspector
from app.security.rules import dependency_findings, is_dynamic_string, scan_repository
from app.security.service import case_template, gate_summary, parse_triage, to_markdown
from app.test_design.service import CASE_STATUS
from app.test_design.units import CodeUnit

import ast

MAIN = '''from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pkg import items, admin
from pkg.auth import get_current_user
from fastapi import Depends

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True)
app.include_router(items.router, prefix="/api/items")
app.include_router(admin.router, prefix="/api/admin", dependencies=[Depends(get_current_user)])
'''

ITEMS = '''import os
import pickle
import sqlite3
import subprocess
import hashlib
import requests
from fastapi import APIRouter, Depends, UploadFile
from fastapi.responses import FileResponse
from pkg.auth import get_current_user

router = APIRouter()
API_TOKEN = "tok-9f8e7d6c5b4a3210"
ENV_NAME = "SECRET_KEY"


@router.get("/search")
def search(term: str):
    conn = sqlite3.connect("db.sqlite")
    return conn.execute(f"SELECT * FROM items WHERE name = '{term}'").fetchall()


@router.get("/safe")
def safe(term: str):
    conn = sqlite3.connect("db.sqlite")
    return conn.execute("SELECT * FROM items WHERE name = ?", (term,)).fetchall()


@router.get("/files/{name}")
def download(name: str):
    return FileResponse(f"/srv/files/{name}")


@router.post("/upload")
async def upload(file: UploadFile):
    return {"name": file.filename, "data": len(await file.read())}


@router.delete("/{item_id}")
def delete_item(item_id: int, user=Depends(get_current_user)):
    return {"deleted": item_id}


@router.post("/{item_id}")
def update_item(item_id: int):
    return {"updated": item_id}


@router.get("/health")
def health():
    return {"ok": True}


def run_report(name):
    subprocess.run(f"report {name}", shell=True)
    os.system("ls")
    eval(name)
    eval("1 + 1")
    pickle.loads(name)
    requests.get("https://x", verify=False)
    hashlib.md5(name.encode())
    hashlib.md5(name.encode(), usedforsecurity=False)
'''

ADMIN = '''from fastapi import APIRouter

router = APIRouter()


@router.post("/reset")
def reset():
    return {"ok": True}
'''

AUTH = '''def get_current_user():
    return {"id": 1}
'''


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "app"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "main.py").write_text(MAIN, encoding="utf-8")
    (root / "pkg" / "items.py").write_text(ITEMS, encoding="utf-8")
    (root / "pkg" / "admin.py").write_text(ADMIN, encoding="utf-8")
    (root / "pkg" / "auth.py").write_text(AUTH, encoding="utf-8")
    (root / "requirements.txt").write_text("fastapi==0.115.0\nrequests>=2\nhttpx\n# comentário\n", encoding="utf-8")
    (root / ".env").write_text("API_TOKEN=nao-deve-ser-lido\n", encoding="utf-8")
    repository_inspector.allowed_roots = [root]
    return root


def by_rule(result) -> dict[str, list]:
    found: dict[str, list] = {}
    for f in result.findings:
        found.setdefault(f.rule, []).append(f)
    return found


def test_scanner_finds_code_route_and_dependency_risks(repo: Path) -> None:
    result = scan_repository(RepositoryInspector([repo]), str(repo))
    rules = by_rule(result)

    sql = rules["sql-injection"]
    assert [(f.file, f.route) for f in sql] == [("pkg/items.py", "GET /api/items/search")]
    assert sql[0].detail == {"variables": ["term"]}
    assert rules["path-traversal"][0].route == "GET /api/items/files/{name}"
    assert rules["upload-without-size-limit"][0].detail == {"parameters": ["file"]}
    assert rules["cors-wildcard"][0].severity == "alta"  # '*' com credenciais

    command = rules["command-injection"]
    assert len(command) == 1 and command[0].severity == "critica"  # os.system("ls") é constante
    assert len(rules["code-injection"]) == 1  # eval("1 + 1") é constante
    assert rules["unsafe-deserialization"][0].symbol == "run_report"
    assert rules["tls-verification-disabled"][0].severity == "media"
    assert len(rules["weak-hash"]) == 1  # usedforsecurity=False é ignorado

    # O router admin é protegido no include_router, delete_item tem Depends e
    # /health é pública; as demais rotas de items ficam sem autenticação.
    unauth = {f.route: f.severity for f in rules["route-without-auth"]}
    assert unauth == {
        "GET /api/items/search": "media",
        "GET /api/items/safe": "media",
        "GET /api/items/files/{name}": "media",
        "POST /api/items/upload": "alta",
        "POST /api/items/{item_id}": "alta",
    }
    assert "no-authentication" not in rules
    assert result.routes_with_auth == 2

    deps = rules["unpinned-dependency"][0]
    assert deps.detail["packages"] == ["requests", "httpx"] and deps.line == 2

    # Ordem por severidade e IDs sequenciais.
    assert result.findings[0].severity == "critica"
    assert [f.id for f in result.findings] == [f"SF-{i:03d}" for i in range(1, len(result.findings) + 1)]


def test_secrets_are_reported_without_value(repo: Path) -> None:
    result = scan_repository(RepositoryInspector([repo]), str(repo))
    secrets = by_rule(result)["hardcoded-secret"]
    assert [(f.file, f.line) for f in secrets] == [("pkg/items.py", 12)]  # ENV_NAME não conta
    dumped = json.dumps([f.as_dict() for f in result.findings])
    assert "tok-9f8e7d6c5b4a3210" not in dumped and "nao-deve-ser-lido" not in dumped
    assert ".env" not in {f.file for f in result.findings}


def test_annotated_assignment_is_redacted() -> None:
    redacted = RepositoryInspector.redact_secrets('api_key: str = "valor-secreto-123"')
    assert "valor-secreto-123" not in redacted


def test_project_without_auth_gets_single_finding(repo: Path) -> None:
    (repo / "main.py").write_text("from fastapi import FastAPI\nfrom pkg import items\napp = FastAPI()\n", encoding="utf-8")
    (repo / "pkg" / "items.py").write_text(
        "from fastapi import APIRouter\nrouter = APIRouter()\n\n@router.post('/x')\ndef x():\n    return 1\n",
        encoding="utf-8",
    )
    rules = by_rule(scan_repository(RepositoryInspector([repo]), str(repo)))
    assert "route-without-auth" not in rules
    assert rules["no-authentication"][0].severity == "media"


def test_dynamic_string_detection() -> None:
    def expr(code: str) -> ast.expr:
        return ast.parse(code, mode="eval").body

    assert is_dynamic_string(expr("f'SELECT {x}'"))
    assert is_dynamic_string(expr("'SELECT %s' % x"))
    assert is_dynamic_string(expr("'SELECT ' + x"))
    assert is_dynamic_string(expr("'SELECT {}'.format(x)"))
    assert not is_dynamic_string(expr("'SELECT 1'"))
    assert not is_dynamic_string(expr("f'SELECT 1'"))
    assert not is_dynamic_string(expr("x"))


def test_pyproject_with_lockfile_is_not_flagged(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname="x"\ndependencies=["fastapi>=0.1"]\n', encoding="utf-8")
    assert dependency_findings(tmp_path, ["pyproject.toml"])[0]["detail"]["packages"] == ["fastapi"]
    assert dependency_findings(tmp_path, ["pyproject.toml", "uv.lock"]) == []


def test_case_templates_use_route_and_parameter() -> None:
    unit = CodeUnit(id="U-001", kind="route", file="pkg/items.py", symbol="search", line_start=1,
                    line_end=3, signature="def search(term: str)", route="GET /api/items/search")
    finding = {"id": "SF-002", "rule": "sql-injection", "severity": "alta", "detail": {"variables": ["conn", "term"]}}
    case = case_template(finding, unit)
    assert case["type"] == "seguranca" and case["priority"] == "alta"
    assert case["title"] == "Rejeitar injeção de SQL em term"
    assert "GET /api/items/search" in case["steps"][0]
    assert case_template({**finding, "rule": "weak-hash"}, unit) is None


def test_parse_triage_keeps_only_known_findings_and_redacts() -> None:
    raw = json.dumps({"assessments": [
        {"finding_id": "SF-001", "assessment": "provavel", "explanation": "token = 'sk-abcdefghijklmnopqrstu'",
         "impact": "x", "fix": "y"},
        {"finding_id": "SF-999", "assessment": "provavel", "explanation": "", "impact": "", "fix": ""},
        {"finding_id": "SF-002", "assessment": "talvez", "explanation": "", "impact": "", "fix": ""},
    ]})
    result = parse_triage(raw, ["SF-001", "SF-002"])
    assert list(result) == ["SF-001"]
    assert "sk-abcdefghijklmnopqrstu" not in result["SF-001"]["explanation"]
    with pytest.raises(ValueError):
        parse_triage("não é json", ["SF-001"])


# Quality Gate ---------------------------------------------------------------------------

PASSING = [GateInput(command="pytest", required=True, request_id="EXR-1", request_status="executed",
                     evidence={"id": "EV-1", "exit_code": 0, "timed_out": False, "repository_modified": False})]


def security(*severities: str, dismissed: int = 0) -> dict:
    return {
        "scan_id": "SS-1",
        "open_findings": [
            {"id": f"SF-{i}", "rule": "r", "severity": s, "file": "a.py", "line": i} for i, s in enumerate(severities)
        ],
        "dismissed": [f"SF-x{i}" for i in range(dismissed)],
    }


def test_gate_security_rules() -> None:
    gate = QualityGateEvaluator()
    assert gate.evaluate(PASSING).security is None
    assert gate.evaluate(PASSING, security("media", "baixa")).verdict == "PASS"

    review = gate.evaluate(PASSING, security("alta", "media"))
    assert review.verdict == "INCONCLUSIVE"
    assert [r["rule"] for r in review.reasons] == ["security_review"]
    assert review.security["open_by_severity"] == {"critica": 0, "alta": 1, "media": 1, "baixa": 0}

    critical = gate.evaluate(PASSING, security("critica", "alta"))
    assert critical.verdict == "FAIL"
    assert [r["rule"] for r in critical.reasons] == ["security_critical"]

    missing = gate.evaluate(PASSING, {"scan_id": "SS-404", "missing": True})
    assert missing.verdict == "INCONCLUSIVE" and missing.reasons[0]["rule"] == "security_scan_missing"
    assert critical.rules_version == "qg-2"


def test_gate_summary_ignores_dismissed_findings() -> None:
    scan = {"id": "SS-1", "findings": [
        {"id": "SF-001", "rule": "r", "severity": "critica", "file": "a.py", "line": 1, "status": "dismissed"},
        {"id": "SF-002", "rule": "r", "severity": "baixa", "file": "a.py", "line": 2, "status": "open"},
    ]}
    summary = gate_summary(scan)
    assert [f["id"] for f in summary["open_findings"]] == ["SF-002"] and summary["dismissed"] == ["SF-001"]
    assert QualityGateEvaluator().evaluate(PASSING, summary).verdict == "PASS"


# API -----------------------------------------------------------------------------------


def client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def fake_triage(*, system_prompt: str, user_prompt: str, max_output_tokens: int, response_schema: dict) -> str:
    ids = response_schema["properties"]["assessments"]["items"]["properties"]["finding_id"]["enum"]
    return json.dumps({"assessments": [
        {"finding_id": i, "assessment": "provavel", "explanation": "linha mostra o risco", "impact": "i", "fix": "f"}
        for i in ids
    ]})


@pytest.mark.asyncio
async def test_api_end_to_end_with_cases_dismissal_and_qa_run_link(repo: Path, tmp_path: Path) -> None:
    async with client() as c:
        with (
            patch("app.security.service.ollama_client.health_check", new_callable=AsyncMock) as check,
            patch("app.agents.security_tester.ollama_client.chat", new_callable=AsyncMock) as chat,
        ):
            check.return_value = True
            chat.side_effect = fake_triage
            created = await c.post("/security-scans", json={"repository_path": str(repo), "requested_by": "ana", "max_triage": 4})
        scan = created.json()
        report = await c.get(f"/security-scans/{scan['id']}/report")
        design = await c.get(f"/test-designs/{scan['design_id']}")
        exported = await c.get(f"/test-designs/{scan['design_id']}/export?format=markdown")
        listed = await c.get("/security-scans")

        critical = [f for f in scan["findings"] if f["severity"] == "critica"]
        no_token = await c.post(
            f"/security-scans/{scan['id']}/findings/{critical[0]['id']}/dismiss",
            json={"decided_by": "ana", "reason": "falso positivo"},
        )
        dismissed = await c.post(
            f"/security-scans/{scan['id']}/findings/{critical[0]['id']}/dismiss",
            json={"decided_by": "ana", "reason": "falso positivo"},
            headers={"X-Approval-Token": "test-approval-token"},
        )
        again = await c.post(
            f"/security-scans/{scan['id']}/findings/{critical[0]['id']}/dismiss",
            json={"decided_by": "ana", "reason": "falso positivo"},
            headers={"X-Approval-Token": "test-approval-token"},
        )
        unknown_scan = await c.post(
            "/qa-runs",
            json={"repository_path": str(repo), "project_name": "x", "objective": "y", "requested_by": "ana",
                  "security_scan_id": "SS-000000000000"},
        )

    assert created.status_code == 201 and scan["id"].startswith("SS-")
    assert chat.await_count == 2  # 4 achados em lotes de 2
    assert scan["summary"]["triaged"] == 4 and scan["status"] == "completed"
    assert "tok-9f8e7d6c5b4a3210" not in json.dumps(scan) + str(chat.await_args_list)

    cases = design.json()["cases"]
    assert design.status_code == 200 and design.json()["source"] == "security-tester"
    assert exported.status_code == 200 and "Segurança" in exported.text
    assert all(c["status"] == CASE_STATUS for c in cases)
    assert {c["rule"] for c in cases} == {
        "sql-injection", "path-traversal", "route-without-auth", "upload-without-size-limit", "cors-wildcard"
    }
    linked = [f for f in scan["findings"] if f["case_id"]]
    assert len(linked) == len(cases)
    assert "Triagem do modelo (provável)" in report.text and "## Severidade critica" in report.text
    assert listed.json()[0]["id"] == scan["id"]

    assert no_token.status_code == 403
    assert dismissed.status_code == 200 and dismissed.json()["status"] == "dismissed"
    assert again.status_code == 409
    assert unknown_scan.status_code == 400


@pytest.mark.asyncio
async def test_api_without_triage_and_errors(repo: Path, tmp_path: Path) -> None:
    async with client() as c:
        with patch("app.agents.security_tester.ollama_client.chat", new_callable=AsyncMock) as chat:
            offline = await c.post(
                "/security-scans",
                json={"repository_path": str(repo), "requested_by": "ana", "triage": False, "generate_cases": False},
            )
        outside = await c.post("/security-scans", json={"repository_path": str(tmp_path), "requested_by": "ana"})
        bad_path = await c.post(
            "/security-scans", json={"repository_path": str(repo), "requested_by": "ana", "paths": ["../x"], "triage": False}
        )
        missing = await c.get("/security-scans/SS-000000000000")
        with patch("app.security.service.ollama_client.health_check", new_callable=AsyncMock) as check:
            check.return_value = False
            down = await c.post("/security-scans", json={"repository_path": str(repo), "requested_by": "ana"})

    assert offline.status_code == 201 and chat.await_count == 0
    assert offline.json()["design_id"] is None and offline.json()["model"] is None
    assert outside.status_code == 403
    assert bad_path.status_code == 400
    assert missing.status_code == 404
    assert down.status_code == 503


def test_markdown_marks_dismissed_and_untriaged() -> None:
    scan = {
        "id": "SS-1", "repository_path": "/r", "created_at": "t", "requested_by": "ana", "design_id": None,
        "source_note": "nota", "triage_errors": [{"finding_ids": ["SF-001"], "error": "timeout"}],
        "summary": {"files_scanned": 1, "routes_found": 0, "routes_with_auth": 0, "truncated": False},
        "findings": [{
            "id": "SF-001", "rule": "weak-hash", "title": "Hash fraco", "severity": "baixa", "file": "a.py",
            "line": 3, "route": None, "symbol": "f", "cwe": "CWE-327", "evidence": "hashlib.md5(`x`)",
            "description": "d", "recommendation": "r", "triage": None, "case_id": None, "status": "dismissed",
            "dismissal": {"decided_by": "ana", "decided_at": "t", "reason": "não é uso de segurança"},
        }],
    }
    text = to_markdown(scan)
    assert "SF-001 · Hash fraco (descartado)" in text
    assert "Descartado por** ana" in text and "## Falhas na triagem" in text


@pytest.mark.asyncio
async def test_truncated_batch_is_retried_one_finding_at_a_time(repo: Path) -> None:
    calls = []

    async def flaky(**kwargs):
        ids = kwargs["response_schema"]["properties"]["assessments"]["items"]["properties"]["finding_id"]["enum"]
        calls.append(ids)
        if len(ids) > 1:
            return '{"assessments": [{"finding_id": "SF-001", "explanation": "cortad'
        return fake_triage(**kwargs)

    async with client() as c:
        with (
            patch("app.security.service.ollama_client.health_check", new_callable=AsyncMock) as check,
            patch("app.agents.security_tester.ollama_client.chat", side_effect=flaky),
        ):
            check.return_value = True
            created = await c.post(
                "/security-scans",
                json={"repository_path": str(repo), "requested_by": "ana", "max_triage": 2, "generate_cases": False},
            )
    scan = created.json()
    assert calls == [["SF-001", "SF-002"], ["SF-001"], ["SF-002"]]
    assert scan["summary"]["triaged"] == 2 and scan["triage_errors"] == [] and scan["status"] == "completed"
    assert scan["triage_calls"][0]["status"] == "error"


def test_url_credential_evidence_is_readable_and_redacted(tmp_path: Path) -> None:
    (tmp_path / "db.py").write_text('URL = "postgresql://app:s3nh4-forte@localhost:5432/app"\n', encoding="utf-8")
    result = scan_repository(RepositoryInspector([tmp_path]), str(tmp_path))
    secret = [f for f in result.findings if f.rule == "hardcoded-secret"][0]
    assert secret.evidence == "URL com credencial embutida: <REDACTED_SECRET>"
    assert "s3nh4-forte" not in json.dumps(secret.as_dict())


def test_triage_prompt_explains_redaction_marker() -> None:
    from app.agents.security_tester import SecurityTester

    assert "foi colocado pelo sistema" in SecurityTester.SYSTEM_PROMPT
