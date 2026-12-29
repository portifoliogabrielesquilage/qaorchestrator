import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from httpx import ASGITransport

from app.cli.client import QAClient, QAClientError
from app.cli.main import _run_subcommand, build_parser
from app.cli.tui import QAOrchestratorApp, _format_run_detail
from app.main import app


def make_client(token: str = "") -> QAClient:
    return QAClient(
        base_url="http://test",
        approval_token=token,
        transport=ASGITransport(app=app),
    )


def test_cli_parser_supports_tui_and_quick_commands() -> None:
    parser = build_parser()
    assert parser.parse_args([]).command is None
    assert parser.parse_args(["tui"]).command == "tui"
    assert parser.parse_args(["--base-url", "http://127.0.0.1:8002", "status"]).base_url == "http://127.0.0.1:8002"
    assert parser.parse_args(["jobs"]).command == "jobs"
    assert parser.parse_args(["runs"]).command == "runs"


def test_format_run_detail_highlights_inconclusive_and_bug_investigation() -> None:
    text = _format_run_detail(
        {
            "run": {"id": "RUN-1", "state": "completed", "project_name": "erp-api", "repository_path": "/erp"},
            "quality_gate": {"verdict": "INCONCLUSIVE"},
            "steps": [{"to_state": "created"}, {"to_state": "completed"}],
            "bug_investigation": {"id": "BI-1", "report": "## Resumo\nok"},
        }
    )
    assert "INCONCLUSIVE" in text
    assert "Project Analyst" in text
    assert "BI-1" in text


def test_tui_applies_sse_progress_to_jobs_cache() -> None:
    tui = QAOrchestratorApp(make_client())
    tui._jobs_cache = [
        {
            "id": "JOB-1",
            "kind": "project_analysis",
            "status": "running",
            "progress": {"step": "analyze", "current": 4, "total": 12},
        }
    ]
    with patch.object(tui, "_render_jobs_table") as render:
        tui._apply_job_event(
            {
                "id": "JOB-1",
                "status": "running",
                "progress": {"step": "analyze", "current": 6, "total": 12},
            }
        )

    assert tui._jobs_cache[0]["progress"]["current"] == 6
    render.assert_called_once_with()


@pytest.mark.asyncio
async def test_client_sends_query_body_and_approval_token() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/apply"):
            return httpx.Response(200, json={"target_file": "tests/test_new.py", "method": "patch"})
        return httpx.Response(202, json={"id": "JOB-1"})

    client = QAClient(
        base_url="http://test",
        approval_token="secret",
        transport=httpx.MockTransport(handler),
    )

    await client.create_project_analysis(
        repository_path="/repo",
        requested_by="operador",
        paths=["app"],
        max_chunks=3,
    )
    await client.apply_proposal("AP-1", decided_by="operador", note="ok")

    assert requests[0].url.path == "/project-analyses"
    assert requests[0].url.params["async"] == "true"
    assert json.loads(requests[0].content)["paths"] == ["app"]
    assert requests[1].headers["x-approval-token"] == "secret"
    assert json.loads(requests[1].content) == {"decided_by": "operador", "note": "ok"}


@pytest.mark.asyncio
async def test_client_supports_report_text_and_optional_job_filters() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/report"):
            return httpx.Response(200, text="# Relatório")
        return httpx.Response(200, json=[])

    client = QAClient(base_url="http://test", transport=httpx.MockTransport(handler))
    assert await client.get_security_scan_report("SS-1") == "# Relatório"
    assert await client.list_jobs(status="running", kind="qa_run", limit=7) == []
    assert dict(requests[1].url.params) == {"limit": "7", "status": "running", "kind": "qa_run"}


@pytest.mark.asyncio
async def test_client_wraps_transport_errors() -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    client = QAClient(base_url="http://offline", transport=httpx.MockTransport(handler))
    with pytest.raises(QAClientError, match="Falha ao conectar") as exc:
        await client.health()
    assert exc.value.status_code is None


@pytest.mark.asyncio
async def test_quick_subcommands_print_json_and_report_errors(capsys: pytest.CaptureFixture[str]) -> None:
    client = AsyncMock()
    client.health.return_value = {"api": "online"}
    assert await _run_subcommand(client, "status") == 0
    assert json.loads(capsys.readouterr().out) == {"api": "online"}

    client.list_jobs.side_effect = QAClientError("API indisponível", status_code=503)
    assert await _run_subcommand(client, "jobs") == 1
    assert "API indisponível" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_qa_client_async_run_jobs_and_sse() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"api": "online"})
        if request.url.path == "/qa-runs":
            return httpx.Response(202, json={"id": "JOB-1", "target_id": "RUN-1"})
        if request.url.path == "/jobs/JOB-1":
            return httpx.Response(200, json={"id": "JOB-1", "status": "completed"})
        if request.url.path == "/jobs/JOB-1/events":
            return httpx.Response(
                200,
                text=(
                    'event: job\ndata: {"status":"running","progress":{"step":"analyze"}}\n\n'
                    'event: job\ndata: {"status":"completed","progress":{"step":"done"}}\n\n'
                ),
                headers={"content-type": "text/event-stream"},
            )
        return httpx.Response(404, json={"detail": "Job não encontrado"})

    client = QAClient(base_url="http://test", transport=httpx.MockTransport(handler))
    assert (await client.health())["api"] == "online"
    job = await client.create_run(
        repository_path="/repo",
        project_name="Demo",
        objective="Teste CLI",
        requested_by="operador",
        async_mode=True,
    )
    assert job == {"id": "JOB-1", "target_id": "RUN-1"}
    assert (await client.get_job(job["id"]))["status"] == "completed"

    events = [event async for event in client.stream_job_events(job["id"])]
    assert [event["status"] for event in events] == ["running", "completed"]

    with pytest.raises(QAClientError) as exc:
        await client.get_job("JOB-000000000000")
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_tui_mounts_and_switches_tabs() -> None:
    client = make_client()
    with (
        patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock, return_value=True),
        patch("app.orchestration.orchestrator.qa_analyst.analyze", new_callable=AsyncMock, return_value="## Resumo\nOK"),
    ):
        tui = QAOrchestratorApp(client)
        async with tui.run_test() as pilot:
            await pilot.pause()
            card_text = str(tui.query_one("#health-card").render())
            assert "API: online" in card_text

            await pilot.press("2")
            await pilot.pause()
            assert tui.query_one("#tabs").active == "tab-runs"

            await pilot.press("3")
            await pilot.pause()
            assert tui.query_one("#tabs").active == "tab-approvals"

            await pilot.press("4")
            await pilot.pause()
            assert tui.query_one("#tabs").active == "tab-jobs"

            await pilot.press("5")
            await pilot.pause()
            assert tui.query_one("#tabs").active == "tab-reports"
            await pilot.press("q")
            await pilot.pause()
