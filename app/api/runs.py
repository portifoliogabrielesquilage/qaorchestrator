"""Endpoints das sessões de QA (Fase 4)."""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api import jobs as jobs_api
from app.execution.executor import ExecutorBusyError
from app.orchestration.orchestrator import (
    TERMINAL_STATES,
    QAOrchestrator,
    RunNotFoundError,
    RunStateError,
    SecurityScanLinkError,
)
from app.repositories.inspector import RepositoryAccessError

router = APIRouter(tags=["sessões de QA"])

# Definido em app.main ao montar a aplicação.
orchestrator: QAOrchestrator | None = None


def _orchestrator() -> QAOrchestrator:
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Orquestrador não inicializado.")
    return orchestrator


class VerificationRequest(BaseModel):
    command: str = Field(min_length=1, max_length=50)
    arguments: list[str] = Field(default_factory=list, max_length=20)
    required: bool = True
    reason: str = Field(default="", max_length=500)


class QARunCreate(BaseModel):
    repository_path: str = Field(min_length=1, max_length=1000)
    project_name: str = Field(min_length=1, max_length=150)
    objective: str = Field(min_length=1, max_length=2000)
    requested_by: str = Field(min_length=1, max_length=100)
    max_files: int | None = Field(default=None, ge=1, le=20_000)
    # Se informado, substitui o plano derivado do inventário.
    verifications: list[VerificationRequest] | None = Field(default=None, max_length=10)
    include_context_analysis: bool = True
    include_final_analysis: bool = True
    include_bug_investigation: bool | None = None
    # Análise do Security Tester (SS-*) do mesmo repositório considerada pelo Quality Gate.
    security_scan_id: str | None = Field(default=None, max_length=40)


class QARunView(BaseModel):
    id: str
    state: str
    created_at: str
    updated_at: str
    repository_path: str
    project_name: str
    objective: str
    requested_by: str
    inventory_summary: dict[str, Any] | None = None
    plan: list[dict[str, Any]]
    approval_ids: list[str]
    evidence_ids: list[str]
    context_analysis: str | None = None
    context_analysis_error: str | None = None
    quality_gate: dict[str, Any] | None = None
    final_analysis: dict[str, Any] | None = None
    bug_investigation: dict[str, Any] | None = None
    error: str | None = None
    next_action: str


def _next_action(run: dict[str, Any]) -> str:
    state, run_id = run["state"], run["id"]
    if state == "awaiting_approval":
        return (
            "Aprovar ou rejeitar as solicitações em approval_ids via "
            "POST /executions/requests/<EXR-id>/approve ou /reject (header X-Approval-Token) "
            f"e depois chamar POST /qa-runs/{run_id}/advance."
        )
    if state in TERMINAL_STATES:
        return f"Sessão encerrada. Consulte GET /qa-runs/{run_id}/report."
    return f"Chamar POST /qa-runs/{run_id}/advance para retomar."


def _view(run: dict[str, Any]) -> QARunView:
    fields = {k: run[k] for k in QARunView.model_fields if k in run}
    return QARunView(**fields, next_action=_next_action(run))


@router.post("/qa-runs", response_model=QARunView, status_code=status.HTTP_201_CREATED)
async def create_qa_run(
    body: QARunCreate,
    response: Response,
    async_mode: bool = Query(default=False, alias="async"),
) -> QARunView | JSONResponse:
    request_id = str(uuid.uuid4())
    response.headers["X-Request-ID"] = request_id
    service = _orchestrator()
    try:
        run = service.create(
            repository_path=body.repository_path,
            project_name=body.project_name,
            objective=body.objective,
            requested_by=body.requested_by,
            options={
                "max_files": body.max_files,
                "verifications": (
                    [v.model_dump() for v in body.verifications] if body.verifications else None
                ),
                "include_context_analysis": body.include_context_analysis,
                "include_final_analysis": body.include_final_analysis,
                "include_bug_investigation": body.include_bug_investigation,
                "security_scan_id": body.security_scan_id,
            },
            request_id=request_id,
        )
    except RepositoryAccessError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except SecurityScanLinkError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    if async_mode:
        job = jobs_api._manager().submit(
            "qa_run",
            lambda on_progress: service.advance(run["id"], request_id, on_progress=on_progress),
            requested_by=body.requested_by,
            repository_path=run["repository_path"],
            request_id=request_id,
            target_id=run["id"],
        )
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=job,
            headers={"Location": f"/jobs/{job['id']}", "X-Request-ID": request_id},
        )
    try:
        run = await service.advance(run["id"], request_id)
    except ExecutorBusyError as error:
        raise HTTPException(status_code=429, detail=str(error)) from error
    return _view(run)


@router.get("/qa-runs", response_model=list[QARunView])
async def list_qa_runs() -> list[QARunView]:
    return [_view(run) for run in _orchestrator().store.list_runs()]


@router.get("/qa-runs/{run_id}", response_model=QARunView)
async def get_qa_run(run_id: str) -> QARunView:
    try:
        return _view(_orchestrator().get(run_id))
    except RunNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.post("/qa-runs/{run_id}/advance", response_model=QARunView)
async def advance_qa_run(
    run_id: str,
    response: Response,
    async_mode: bool = Query(default=False, alias="async"),
) -> QARunView | JSONResponse:
    request_id = str(uuid.uuid4())
    response.headers["X-Request-ID"] = request_id
    service = _orchestrator()
    try:
        run = service.get(run_id)
    except RunNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    if async_mode:
        job = jobs_api._manager().submit(
            "qa_run_advance",
            lambda on_progress: service.advance(run_id, request_id, on_progress=on_progress),
            requested_by=run.get("requested_by"),
            repository_path=run.get("repository_path"),
            request_id=request_id,
            target_id=run_id,
        )
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=job,
            headers={"Location": f"/jobs/{job['id']}", "X-Request-ID": request_id},
        )
    try:
        return _view(await service.advance(run_id, request_id))
    except RunNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except RunStateError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ExecutorBusyError as error:
        raise HTTPException(status_code=429, detail=str(error)) from error


@router.get("/qa-runs/{run_id}/report")
async def qa_run_report(run_id: str) -> dict[str, Any]:
    try:
        return _orchestrator().report(run_id)
    except RunNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
