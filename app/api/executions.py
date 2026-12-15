"""Endpoints de solicitação, aprovação, execução e análise de evidências (Fase 3)."""

import hmac
import uuid
from time import perf_counter
from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from app.core.audit import audit_log
from app.core.config import settings
from app.core.metrics import metrics
from app.core.ollama import OllamaError
from app.execution.approvals import (
    ApprovalService,
    ApprovalStateError,
    RequestNotFoundError,
)
from app.execution.evidence_analysis import (
    OllamaUnavailableError,
    analyze_evidences,
    evidence_status,
    execution_fact,
)
from app.execution.executor import ExecutorBusyError
from app.execution.policy import CommandNotAllowedError, ToolUnavailableError
from app.repositories.inspector import RepositoryAccessError
from app.schemas.qa_analysis import QAAnalysisStructured

router = APIRouter(tags=["execuções"])

# Definido em app.main ao montar a aplicação (permite substituição nos testes).
approval_service: ApprovalService | None = None


def _service() -> ApprovalService:
    if approval_service is None:
        raise HTTPException(status_code=503, detail="Serviço de execução não inicializado.")
    return approval_service


def _require_approval_token(token: str | None) -> None:
    configured = settings.APPROVAL_TOKEN
    if not configured:
        raise HTTPException(
            status_code=503,
            detail="Aprovações desabilitadas: configure APPROVAL_TOKEN no .env.",
        )
    if not token or not hmac.compare_digest(token.encode(), configured.encode()):
        raise HTTPException(status_code=403, detail="Token de aprovação inválido.")


# Modelos ------------------------------------------------------------------------


class ExecutionRequestCreate(BaseModel):
    repository_path: str = Field(min_length=1, max_length=1000)
    command: str = Field(min_length=1, max_length=50)
    arguments: list[str] = Field(default_factory=list, max_length=20)
    requested_by: str = Field(min_length=1, max_length=100)
    justification: str = Field(min_length=1, max_length=1000)


class ApprovalDecision(BaseModel):
    decided_by: str = Field(min_length=1, max_length=100)
    note: str = Field(default="", max_length=1000)


class ExecutionRequestView(BaseModel):
    id: str
    status: str
    created_at: str
    updated_at: str
    requested_by: str
    justification: str
    repository_path: str
    command: str
    arguments: list[str]
    argv: list[str]
    decided_by: str | None = None
    decided_at: str | None = None
    decision_note: str | None = None
    expires_at: str | None = None
    evidence_id: str | None = None
    failure_reason: str | None = None


class EvidenceView(BaseModel):
    id: str
    request_id: str
    created_at: str
    command: str
    argv: list[str]
    cwd: str
    exit_code: int | None
    timed_out: bool
    result: str
    duration_seconds: float
    started_at: str
    finished_at: str
    stdout: str
    stderr: str
    stdout_truncated: bool
    stderr_truncated: bool
    stdout_bytes: int
    stderr_bytes: int
    output_sha256: str
    repository_modified: bool
    repository_changes: list[str]
    limits: dict[str, Any]


class ExecutionRunResponse(BaseModel):
    request: ExecutionRequestView
    evidence: EvidenceView | None


class ExecutionFact(BaseModel):
    """Fato derivado diretamente da evidência, sem passar pelo modelo."""

    evidence_id: str
    command: str
    result: str
    exit_code: int | None
    duration_seconds: float
    repository_modified: bool


class EvidenceAnalysisRequest(BaseModel):
    project_name: str = Field(min_length=1, max_length=150)
    objective: str = Field(min_length=1, max_length=2000)
    evidence_ids: list[str] = Field(min_length=1, max_length=5)


class EvidenceAnalysisResponse(BaseModel):
    request_id: str
    agent: str
    project: str
    execution_facts: list[ExecutionFact]
    analysis: str
    structured_analysis: QAAnalysisStructured
    evidence_ids: list[str]
    cited_evidence_ids: list[str]
    uncited_evidence_ids: list[str]
    unknown_evidence_references: list[str]
    citations_complete: bool


def _evidence_view(evidence: dict[str, Any]) -> EvidenceView:
    return EvidenceView(**evidence, result=evidence_status(evidence))


# Endpoints ----------------------------------------------------------------------


@router.get("/executions/policy")
async def execution_policy() -> dict[str, Any]:
    return {
        "approval_enabled": bool(settings.APPROVAL_TOKEN),
        "approval_ttl_seconds": settings.APPROVAL_TTL_SECONDS,
        "limits": {
            "timeout_seconds": settings.EXECUTION_TIMEOUT_SECONDS,
            "max_output_bytes": settings.EXECUTION_MAX_OUTPUT_BYTES,
            "max_memory_mb": settings.EXECUTION_MAX_MEMORY_MB,
            "max_cpu_seconds": settings.EXECUTION_MAX_CPU_SECONDS,
            "max_file_size_mb": settings.EXECUTION_MAX_FILE_SIZE_MB,
            "max_concurrency": settings.EXECUTION_MAX_CONCURRENCY,
        },
        "commands": _service().policy.describe(),
    }


@router.post(
    "/executions/requests",
    response_model=ExecutionRequestView,
    status_code=status.HTTP_201_CREATED,
)
async def create_execution_request(body: ExecutionRequestCreate) -> ExecutionRequestView:
    service = _service()
    try:
        request = service.create(
            repository_path=body.repository_path,
            command=body.command,
            arguments=body.arguments,
            requested_by=body.requested_by,
            justification=body.justification,
        )
    except RepositoryAccessError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except CommandNotAllowedError as error:
        audit_log.record(
            operation="command_execution",
            agent=ApprovalService.AGENT,
            tool=body.command,
            requester=body.requested_by,
            arguments=body.arguments,
            repository_path=body.repository_path,
            status="command_denied",
            reason=str(error),
        )
        raise HTTPException(status_code=403, detail=str(error)) from error
    except ToolUnavailableError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return ExecutionRequestView(**request)


@router.get("/executions/requests", response_model=list[ExecutionRequestView])
async def list_execution_requests(
    status_name: Annotated[str | None, Query(alias="status")] = None,
) -> list[ExecutionRequestView]:
    return [ExecutionRequestView(**r) for r in _service().store.list_requests(status_name)]


@router.get("/executions/requests/{request_id}", response_model=ExecutionRequestView)
async def get_execution_request(request_id: str) -> ExecutionRequestView:
    try:
        return ExecutionRequestView(**_service().get(request_id))
    except RequestNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.post("/executions/requests/{request_id}/approve", response_model=ExecutionRequestView)
async def approve_execution_request(
    request_id: str,
    body: ApprovalDecision,
    x_approval_token: Annotated[str | None, Header()] = None,
) -> ExecutionRequestView:
    _require_approval_token(x_approval_token)
    try:
        return ExecutionRequestView(**_service().approve(request_id, body.decided_by, body.note))
    except RequestNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ApprovalStateError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.post("/executions/requests/{request_id}/reject", response_model=ExecutionRequestView)
async def reject_execution_request(
    request_id: str,
    body: ApprovalDecision,
    x_approval_token: Annotated[str | None, Header()] = None,
) -> ExecutionRequestView:
    _require_approval_token(x_approval_token)
    try:
        return ExecutionRequestView(
            **_service().reject(request_id, body.decided_by, body.note or "sem motivo informado")
        )
    except RequestNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ApprovalStateError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.post("/executions/requests/{request_id}/run", response_model=ExecutionRunResponse)
async def run_execution_request(request_id: str) -> ExecutionRunResponse:
    try:
        request, evidence = await _service().execute(request_id)
    except RequestNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ApprovalStateError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ExecutorBusyError as error:
        raise HTTPException(status_code=429, detail=str(error)) from error
    except (CommandNotAllowedError, RepositoryAccessError) as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except ToolUnavailableError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return ExecutionRunResponse(
        request=ExecutionRequestView(**request),
        evidence=_evidence_view(evidence) if evidence else None,
    )


@router.get("/evidences/{evidence_id}", response_model=EvidenceView)
async def get_evidence(evidence_id: str) -> EvidenceView:
    evidence = _service().store.get_evidence(evidence_id)
    if evidence is None:
        raise HTTPException(status_code=404, detail="Evidência não encontrada.")
    return _evidence_view(evidence)


@router.post("/executions/analyze", response_model=EvidenceAnalysisResponse)
async def analyze_evidences_endpoint(
    body: EvidenceAnalysisRequest, response: Response
) -> EvidenceAnalysisResponse:
    request_id = str(uuid.uuid4())
    response.headers["X-Request-ID"] = request_id
    service = _service()
    evidence_ids = list(dict.fromkeys(body.evidence_ids))
    evidences = []
    for evidence_id in evidence_ids:
        evidence = service.store.get_evidence(evidence_id)
        if evidence is None:
            raise HTTPException(status_code=404, detail=f"Evidência '{evidence_id}' não encontrada.")
        evidences.append(evidence)

    started_at = metrics.start()
    try:
        result = await analyze_evidences(body.project_name, body.objective, evidences)
    except (OllamaUnavailableError, OllamaError) as error:
        metrics.finish(started_at, success=False)
        unavailable = isinstance(error, OllamaUnavailableError)
        audit_log.record(
            request_id=request_id,
            operation="evidence_analyze",
            agent="qa-analyst",
            evidence_ids=evidence_ids,
            status="ollama_unavailable" if unavailable else "error",
            error_type=type(error).__name__,
        )
        raise HTTPException(status_code=503 if unavailable else 502, detail=str(error)) from error

    metrics.finish(started_at, success=True)
    audit_log.record(
        request_id=request_id,
        operation="evidence_analyze",
        agent="qa-analyst",
        evidence_ids=evidence_ids,
        cited_evidence_ids=result["cited_evidence_ids"],
        unknown_evidence_references=result["unknown_evidence_references"],
        status="success",
        duration_seconds=round(perf_counter() - started_at, 3),
    )
    return EvidenceAnalysisResponse(
        request_id=request_id,
        agent="qa-analyst",
        project=body.project_name,
        execution_facts=[ExecutionFact(**execution_fact(e)) for e in evidences],
        **result,
    )
