import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.api import jobs as jobs_api
from app.core.jobs import JobManager, JobNotFoundError, JobStateError
from app.main import app, repository_inspector
from app.storage.audit_store import JobStore


def client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    repository_inspector.allowed_roots = [root]
    return root


def test_job_store_recovers_orphans(tmp_path: Path) -> None:
    store = JobStore(tmp_path / "jobs.db")
    j1 = store.create_job(kind="qa_run", requested_by="ana")
    j2 = store.create_job(kind="project_analysis", requested_by="bia")
    store.update_job(j2["id"], status="running")
    j3 = store.create_job(kind="review", requested_by="caio")
    store.update_job(j3["id"], status="completed")

    recovered = store.recover_orphans()
    assert recovered == 2
    assert store.get_job(j1["id"])["status"] == "failed"
    assert store.get_job(j2["id"])["error"] == "servidor reiniciado"
    assert store.get_job(j3["id"])["status"] == "completed"


@pytest.mark.asyncio
async def test_job_manager_tracks_progress_and_sse(tmp_path: Path) -> None:
    manager = JobManager(JobStore(tmp_path / "jobs.db"))

    async def work(on_progress):
        on_progress("chunk", current=1, total=2, message="Lendo 1/2")
        await asyncio.sleep(0.01)
        on_progress("chunk", current=2, total=2, message="Lendo 2/2")
        return {"id": "PA-1234567890ab", "ok": True}

    job = manager.submit("project_analysis", work, requested_by="ana")
    assert job["status"] == "queued"

    events = [event async for event in manager.subscribe(job["id"])]
    final = events[-1]
    assert final["status"] == "completed"
    assert final["target_id"] == "PA-1234567890ab"
    assert final["result"] == {"id": "PA-1234567890ab", "ok": True}
    assert any(e["progress"].get("step") == "chunk" and e["progress"].get("current") == 1 for e in events)


@pytest.mark.asyncio
async def test_job_manager_emits_sse_heartbeat_during_idle_period(tmp_path: Path) -> None:
    manager = JobManager(JobStore(tmp_path / "jobs.db"))

    async def slow_work(_on_progress):
        await asyncio.sleep(0.03)
        return {"id": "PA-heartbeat"}

    job = manager.submit("project_analysis", slow_work)
    events = [event async for event in manager.subscribe(job["id"], heartbeat_seconds=0.005)]

    assert any(event.get("heartbeat") for event in events)
    assert events[-1]["status"] == "completed"


@pytest.mark.asyncio
async def test_job_manager_cancel_and_failure_redaction(tmp_path: Path) -> None:
    manager = JobManager(JobStore(tmp_path / "jobs.db"))

    async def hang(_on_progress):
        await asyncio.sleep(60)

    job = manager.submit("qa_run", hang)
    await asyncio.sleep(0.01)
    cancelled = manager.cancel(job["id"])
    assert cancelled["status"] == "cancelled"
    with pytest.raises(JobStateError):
        manager.cancel(job["id"])
    with pytest.raises(JobNotFoundError):
        manager.get("JOB-000000000000")

    async def boom(_on_progress):
        raise RuntimeError("falhou com api_key=segredo123456789")

    failed_job = manager.submit("bug_investigation", boom)
    await asyncio.sleep(0.05)
    failed = manager.get(failed_job["id"])
    assert failed["status"] == "failed"
    assert "segredo123456789" not in (failed["error"] or "")


@pytest.mark.asyncio
async def test_qa_run_async_mode_and_jobs_endpoints(repo: Path) -> None:
    with patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check:
        check.return_value = False
        async with client() as c:
            created = await c.post(
                "/qa-runs?async=true",
                json={
                    "repository_path": str(repo),
                    "project_name": "Demo",
                    "objective": "Testar job assíncrono",
                    "requested_by": "ana",
                    "include_context_analysis": False,
                    "include_final_analysis": False,
                },
            )
            assert created.status_code == 202, created.text
            job = created.json()
            assert job["id"].startswith("JOB-")
            assert job["target_id"].startswith("RUN-")
            assert created.headers["location"] == f"/jobs/{job['id']}"

            # Aguarda conclusão do job em segundo plano.
            final = None
            for _ in range(50):
                res = await c.get(f"/jobs/{job['id']}")
                assert res.status_code == 200
                final = res.json()
                if final["status"] in {"completed", "failed", "cancelled"}:
                    break
                await asyncio.sleep(0.02)

            assert final is not None and final["status"] == "completed"
            assert final["result"]["state"] == "awaiting_approval"

            listed = await c.get("/jobs", params={"kind": "qa_run"})
            assert listed.status_code == 200
            assert any(item["id"] == job["id"] for item in listed.json())

            sse = await c.get(f"/jobs/{job['id']}/events")
            assert sse.status_code == 200
            assert "text/event-stream" in sse.headers["content-type"]
            payload_line = next(line for line in sse.text.splitlines() if line.startswith("data: "))
            assert json.loads(payload_line[6:])["status"] == "completed"

            missing = await c.get("/jobs/JOB-000000000000")
            assert missing.status_code == 404


@pytest.mark.asyncio
async def test_project_analysis_async_validates_allowlist_and_reports_progress(repo: Path) -> None:
    async with client() as c:
        denied = await c.post(
            "/project-analyses?async=true",
            json={"repository_path": "/fora/da/allowlist", "requested_by": "ana"},
        )
        assert denied.status_code == 403

        with (
            patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
            patch("app.project_analysis.service.project_analyst.analyze_chunk", new_callable=AsyncMock) as analyze,
        ):
            check.return_value = True
            analyze.return_value = json.dumps({"summary": "ok", "findings": []})
            created = await c.post(
                "/project-analyses?async=true",
                json={
                    "repository_path": str(repo),
                    "requested_by": "ana",
                    "max_chunks": 1,
                    "synthesize": False,
                    "audit_tests": False,
                },
            )
            assert created.status_code == 202
            job_id = created.json()["id"]
            assert jobs_api.manager is not None
            events = [e async for e in jobs_api.manager.subscribe(job_id)]
            assert events[-1]["status"] == "completed"
            assert events[-1]["target_id"].startswith("PA-")
            assert any(e["progress"].get("step") == "chunk" for e in events)
