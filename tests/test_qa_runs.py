import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.execution.policy import CommandExecutionPolicy
from app.main import app, repository_inspector
from app.orchestration.planner import VerificationPlanner
from app.orchestration.quality_gate import GateInput, QualityGateEvaluator
from app.repositories.inspector import RepositoryInspector
from app.storage.audit_store import QARunStore

TOKEN = {"X-Approval-Token": "test-approval-token"}


def ev(id_: str = "EV-aaaaaaaaaaaa", exit_code: int | None = 0, timed_out: bool = False,
       modified: bool = False) -> dict:
    return {
        "id": id_,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "repository_modified": modified,
        "repository_changes": ["added: x"] if modified else [],
    }


# Quality Gate -------------------------------------------------------------------

gate = QualityGateEvaluator()


def test_gate_pass_requires_evidence_for_every_required_verification() -> None:
    result = gate.evaluate(
        [GateInput("pytest -q", True, "EXR-1", "executed", evidence=ev())]
    )
    assert result.verdict == "PASS"
    assert result.reasons[0]["evidence_id"] == "EV-aaaaaaaaaaaa"
    assert result.required_passed == result.required_total == 1


@pytest.mark.parametrize(
    ("evidence", "rule"),
    [
        (ev(exit_code=1), "exit_code"),
        (ev(exit_code=None, timed_out=True), "timed_out"),
        (ev(modified=True), "repository_modified"),
    ],
)
def test_gate_fail_on_evidence_problems(evidence: dict, rule: str) -> None:
    result = gate.evaluate([GateInput("pytest", True, "EXR-1", "executed", evidence=evidence)])
    assert result.verdict == "FAIL"
    assert result.reasons[0]["rule"] == rule


def test_gate_fail_when_optional_verification_fails() -> None:
    result = gate.evaluate(
        [
            GateInput("pytest", True, "EXR-1", "executed", evidence=ev()),
            GateInput("ruff check", False, "EXR-2", "executed", evidence=ev("EV-bbbbbbbbbbbb", 1)),
        ]
    )
    assert result.verdict == "FAIL"


def test_gate_fail_on_critical_policy_violation() -> None:
    result = gate.evaluate(
        [GateInput("pytest", True, "EXR-1", "failed", failure_reason="comando divergente do aprovado")]
    )
    assert result.verdict == "FAIL"
    assert result.reasons[0]["rule"] == "policy_violation"


@pytest.mark.parametrize(
    "items",
    [
        [],
        [GateInput("ruff", False, "EXR-1", "executed", evidence=ev())],
        [GateInput("pytest", True, "EXR-1", "rejected")],
        [GateInput("pytest", True, "EXR-1", "expired")],
        [GateInput("pytest", True, None, None, policy_error="não permitido")],
        [
            GateInput("pytest", True, "EXR-1", "executed", evidence=ev()),
            GateInput("pytest tests/x", True, "EXR-2", "rejected"),
        ],
    ],
)
def test_gate_inconclusive_without_sufficient_evidence(items: list[GateInput]) -> None:
    result = gate.evaluate(items)
    assert result.verdict == "INCONCLUSIVE"
    assert result.reasons


# Planejador -----------------------------------------------------------------------


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_sample.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    repository_inspector.allowed_roots = [root]
    return root


def test_planner_proposes_pytest_from_inventory(repo: Path) -> None:
    inventory = RepositoryInspector([repo]).inspect(str(repo))
    proposals = VerificationPlanner(CommandExecutionPolicy()).plan(inventory, repo)

    assert [(p.command, p.required, p.valid) for p in proposals] == [("pytest", True, True)]
    assert proposals[0].argv[2] == "pytest"


def test_planner_proposes_nothing_without_tests(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("docs", encoding="utf-8")
    inventory = RepositoryInspector([tmp_path]).inspect(str(tmp_path))

    assert VerificationPlanner(CommandExecutionPolicy()).plan(inventory, tmp_path) == []


def test_planner_marks_requested_verifications_outside_policy(repo: Path) -> None:
    inventory = RepositoryInspector([repo]).inspect(str(repo))
    proposals = VerificationPlanner(CommandExecutionPolicy()).plan(
        inventory,
        repo,
        [
            {"command": "bash", "arguments": ["-c", "ls"]},
            {"command": "pytest", "arguments": ["-p", "evil"]},
            {"command": "pytest", "arguments": ["-q", "tests"], "required": True},
        ],
    )

    assert [p.valid for p in proposals] == [False, False, True]
    assert "allowlist" in proposals[0].policy_error


# Persistência -------------------------------------------------------------------


def test_run_store_records_transitions_atomically(tmp_path: Path) -> None:
    store = QARunStore(tmp_path / "runs.db")
    run = store.create_run(
        repository_path="/repo", project_name="p", objective="o", requested_by="ana",
        options={}, request_id="req-1",
    )

    assert store.transition_run(run["id"], "created", "inspecting", request_id="req-2")
    assert not store.transition_run(run["id"], "created", "inspecting", request_id="req-3")

    steps = QARunStore(tmp_path / "runs.db").list_steps(run["id"])
    assert [(s["from_state"], s["to_state"], s["request_id"]) for s in steps] == [
        (None, "created", "req-1"),
        ("created", "inspecting", "req-2"),
    ]


# Fluxo completo -------------------------------------------------------------------


def client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def create_run(c: AsyncClient, repo: Path, **extra) -> dict:
    response = await c.post(
        "/qa-runs",
        json={
            "repository_path": str(repo),
            "project_name": "Repo de teste",
            "objective": "Avaliar qualidade",
            "requested_by": "ana",
            **extra,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.asyncio
async def test_full_run_pass_with_human_approval(repo: Path) -> None:
    before = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*"))
    with (
        patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
        patch("app.orchestration.orchestrator.qa_analyst.analyze", new_callable=AsyncMock) as analyze,
    ):
        check.return_value = True
        analyze.return_value = "## Resumo da análise\nInventário com testes."
        async with client() as c:
            run = await create_run(c, repo)
            assert run["state"] == "awaiting_approval"
            assert run["context_analysis"].startswith("## Resumo")
            assert len(run["approval_ids"]) == 1
            exr = run["approval_ids"][0]

            # Sem aprovação humana a sessão não avança e nada é executado.
            still = (await c.post(f"/qa-runs/{run['id']}/advance")).json()
            assert still["state"] == "awaiting_approval"
            assert (await c.get(f"/executions/requests/{exr}")).json()["status"] == "pending"

            await c.post(f"/executions/requests/{exr}/approve", json={"decided_by": "humano"}, headers=TOKEN)

            final_text = "## Resumo da análise\n- [evidência: {}] pytest: passed"
            with (
                patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as c2,
                patch("app.execution.evidence_analysis.qa_analyst.analyze", new_callable=AsyncMock) as a2,
            ):
                c2.return_value = True
                a2.side_effect = lambda **kw: final_text.format(
                    kw["project_context"].split('"evidence_id": "')[1][:15]
                )
                done = (await c.post(f"/qa-runs/{run['id']}/advance")).json()

            report = (await c.get(f"/qa-runs/{run['id']}/report")).json()

    assert analyze.call_args.kwargs["max_output_tokens"] == 1200
    assert done["state"] == "completed"
    assert done["quality_gate"]["verdict"] == "PASS"
    assert done["quality_gate"]["deterministic"] is True
    assert len(done["evidence_ids"]) == 1
    assert done["final_analysis"]["citations_complete"] is True

    assert report["quality_gate"]["verdict"] == "PASS"
    assert report["analysis"]["final_analysis"]["cited_evidence_ids"] == done["evidence_ids"]
    assert report["evidences"][0]["result"] == "passed"
    assert report["approvals"][0]["decided_by"] == "humano"
    assert [s["to_state"] for s in report["steps"]] == [
        "created", "inspecting", "analyzing_context", "awaiting_approval",
        "executing", "evaluating_gate", "completed",
    ]
    assert all(s["request_id"] for s in report["steps"])
    assert sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*")) == before


@pytest.mark.asyncio
async def test_run_continues_without_model(repo: Path) -> None:
    with patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check:
        check.return_value = False
        async with client() as c:
            run = await create_run(c, repo, include_final_analysis=False)

    assert run["state"] == "awaiting_approval"
    assert "skipped_breakdown" in run["inventory_summary"]
    assert "Não indicam falha" in run["inventory_summary"]["skipped_note"]
    assert run["context_analysis"] is None
    assert "indisponível" in run["context_analysis_error"]
    assert len(run["approval_ids"]) == 1


@pytest.mark.asyncio
async def test_failing_tests_produce_fail_verdict(repo: Path) -> None:
    (repo / "tests" / "test_broken.py").write_text("def test_no():\n    assert False\n", encoding="utf-8")
    async with client() as c:
        run = await create_run(c, repo, include_context_analysis=False, include_final_analysis=False)
        await c.post(
            f"/executions/requests/{run['approval_ids'][0]}/approve",
            json={"decided_by": "humano"}, headers=TOKEN,
        )
        done = (await c.post(f"/qa-runs/{run['id']}/advance")).json()

    assert done["state"] == "completed"
    assert done["quality_gate"]["verdict"] == "FAIL"
    assert done["quality_gate"]["reasons"][0]["rule"] == "exit_code"
    assert done["final_analysis"] is None
    assert done["bug_investigation"] is None


@pytest.mark.asyncio
async def test_failing_tests_trigger_bug_investigator_when_enabled(repo: Path) -> None:
    (repo / "tests" / "test_broken.py").write_text("def test_no():\n    assert False\n", encoding="utf-8")
    report_md = (
        "## Resumo da falha\nFalha em test_no.\n\n"
        "## Fatos observados\n- assert False\n\n"
        "## Hipóteses de causa raiz\n- Asserção falsa [código: tests/test_broken.py:2]\n\n"
        "## Possível regressão\nSem indício.\n\n"
        "## Passos para reproduzir\n- Rodar pytest\n\n"
        "## Caso de teste de regressão sugerido\n- Ajustar asserção\n\n"
        "## Informações que precisam ser investigadas\n- Nenhuma\n"
    )
    with (
        patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
        patch("app.investigation.service.bug_investigator.investigate", new_callable=AsyncMock) as investigate,
    ):
        check.return_value = True
        investigate.return_value = report_md
        async with client() as c:
            run = await create_run(
                c,
                repo,
                include_context_analysis=False,
                include_final_analysis=False,
                include_bug_investigation=True,
            )
            await c.post(
                f"/executions/requests/{run['approval_ids'][0]}/approve",
                json={"decided_by": "humano"}, headers=TOKEN,
            )
            done = (await c.post(f"/qa-runs/{run['id']}/advance")).json()
            inv_id = done["bug_investigation"]["id"]
            bi_report = await c.get(f"/bug-investigations/{inv_id}/report")
            qa_report = (await c.get(f"/qa-runs/{run['id']}/report")).json()

    assert done["state"] == "completed"
    assert done["quality_gate"]["verdict"] == "FAIL"
    assert inv_id.startswith("BI-")
    assert "tests/test_broken.py" in investigate.call_args.kwargs["context_text"]
    assert done["bug_investigation"]["report_url"] == f"/bug-investigations/{inv_id}/report"
    assert bi_report.status_code == 200
    assert "Resumo da falha" in bi_report.text
    assert qa_report["bug_investigation"]["id"] == inv_id


@pytest.mark.asyncio
async def test_rejected_run_is_cancelled_and_inconclusive(repo: Path) -> None:
    async with client() as c:
        run = await create_run(c, repo, include_context_analysis=False)
        await c.post(
            f"/executions/requests/{run['approval_ids'][0]}/reject",
            json={"decided_by": "humano", "note": "não agora"}, headers=TOKEN,
        )
        done = (await c.post(f"/qa-runs/{run['id']}/advance")).json()

    assert done["state"] == "cancelled"
    assert done["quality_gate"]["verdict"] == "INCONCLUSIVE"
    assert done["evidence_ids"] == []


@pytest.mark.asyncio
async def test_expired_approval_expires_run(repo: Path) -> None:
    from app.api.executions import approval_service

    async with client() as c:
        run = await create_run(c, repo, include_context_analysis=False)
        exr = run["approval_ids"][0]
        await c.post(f"/executions/requests/{exr}/approve", json={"decided_by": "humano"}, headers=TOKEN)
        connection = sqlite3.connect(approval_service.store.db_path)
        with connection:
            connection.execute(
                "UPDATE execution_requests SET expires_at = ? WHERE id = ?",
                ("2000-01-01T00:00:00+00:00", exr),
            )
        connection.close()
        done = (await c.post(f"/qa-runs/{run['id']}/advance")).json()

    assert done["state"] == "expired"
    assert done["quality_gate"]["verdict"] == "INCONCLUSIVE"


@pytest.mark.asyncio
async def test_run_with_only_invalid_verifications_is_inconclusive(repo: Path) -> None:
    async with client() as c:
        run = await create_run(
            c, repo, include_context_analysis=False,
            verifications=[{"command": "bash", "arguments": ["-c", "rm -rf ."]}],
        )

    assert run["state"] == "completed"
    assert run["approval_ids"] == []
    assert run["plan"][0]["valid"] is False
    assert run["quality_gate"]["verdict"] == "INCONCLUSIVE"


@pytest.mark.asyncio
async def test_run_outside_allowlist_is_rejected(tmp_path: Path) -> None:
    repository_inspector.allowed_roots = [tmp_path / "allowed"]
    async with client() as c:
        response = await c.post(
            "/qa-runs",
            json={"repository_path": str(tmp_path), "project_name": "p", "objective": "o", "requested_by": "a"},
        )
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_run_endpoints_are_audited_and_404(repo: Path) -> None:
    from app.api.executions import approval_service

    async with client() as c:
        run = await create_run(c, repo, include_context_analysis=False)
        missing = await c.get("/qa-runs/RUN-000000000000")
        missing_report = await c.get("/qa-runs/RUN-000000000000/report")

    events = [e for e in approval_service.store.list_events(limit=50) if e.get("run_id") == run["id"]]
    assert {"created", "inspecting", "analyzing_context", "awaiting_approval"} <= {e["status"] for e in events}
    assert missing.status_code == 404
    assert missing_report.status_code == 404
