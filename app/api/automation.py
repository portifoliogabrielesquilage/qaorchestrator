"""Endpoints do Automation Engineer (Fase 6): propostas de testes como diff."""

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field, model_validator

from app.api import executions
from app.api import jobs as jobs_api
from app.api.executions import ApprovalDecision, _require_approval_token
from app.automation.apply import (
    ProposalConflictError,
    ProposalEmptyError,
    apply_proposal_to_repository,
    validate_proposal_in_sandbox,
)
from app.automation.service import AutomationService, DesignNotFoundError, EngineerUnavailableError
from app.core.audit import audit_log
from app.core.metrics import metrics
from app.execution.executor import ExecutorBusyError
from app.execution.policy import CommandNotAllowedError, ToolUnavailableError
from app.repositories.inspector import RepositoryAccessError

router = APIRouter(tags=["automation engineer"])

# Definido em app.main ao montar a aplicação.
service: AutomationService | None = None


def _service() -> AutomationService:
    if service is None:
        raise HTTPException(status_code=503, detail="Automation Engineer não inicializado.")
    return service


class AutomationProposalCreate(BaseModel):
    design_id: str = Field(min_length=1, max_length=40)
    case_ids: list[str] = Field(min_length=1, max_length=10)
    framework: Literal["pytest", "playwright"] = "pytest"
    # Só para Playwright: endereço da API que os testes vão chamar.
    base_url: str | None = Field(default=None, max_length=200)
    requested_by: str = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def _base_url_for_playwright(self) -> "AutomationProposalCreate":
        if self.framework == "playwright" and not self.base_url:
            self.base_url = "http://127.0.0.1:8000"
        return self


@router.post("/automation-proposals", status_code=status.HTTP_201_CREATED)
async def create_automation_proposal(
    body: AutomationProposalCreate,
    response: Response,
    async_mode: bool = Query(default=False, alias="async"),
) -> Any:
    request_id = str(uuid.uuid4())
    response.headers["X-Request-ID"] = request_id
    svc = _service()
    if async_mode:
        job = jobs_api._manager().submit(
            "automation_proposal",
            lambda _p: svc.create(
                design_id=body.design_id,
                case_ids=body.case_ids,
                framework=body.framework,
                base_url=body.base_url,
                requested_by=body.requested_by,
                request_id=request_id,
            ),
            requested_by=body.requested_by,
            request_id=request_id,
        )
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=job,
            headers={"Location": f"/jobs/{job['id']}", "X-Request-ID": request_id},
        )
    started_at = metrics.start()
    try:
        proposal = await svc.create(
            design_id=body.design_id,
            case_ids=body.case_ids,
            framework=body.framework,
            base_url=body.base_url,
            requested_by=body.requested_by,
            request_id=request_id,
        )
    except DesignNotFoundError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=404, detail=str(error)) from error
    except RepositoryAccessError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=403, detail=str(error)) from error
    except ValueError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=400, detail=str(error)) from error
    except EngineerUnavailableError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=503, detail=str(error)) from error
    metrics.finish(started_at, success=proposal["status"] == "completed")
    return proposal


@router.get("/automation-proposals")
async def list_automation_proposals() -> list[dict[str, Any]]:
    return _service().store.list_proposals()


@router.get("/automation-proposals/{proposal_id}")
async def get_automation_proposal(proposal_id: str) -> dict[str, Any]:
    proposal = _service().store.get_proposal(proposal_id)
    if proposal is None:
        raise HTTPException(status_code=404, detail="Proposta não encontrada.")
    return proposal


@router.get("/automation-proposals/{proposal_id}/diff", response_model=None)
async def get_automation_diff(proposal_id: str) -> PlainTextResponse:
    proposal = _service().store.get_proposal(proposal_id)
    if proposal is None:
        raise HTTPException(status_code=404, detail="Proposta não encontrada.")
    if not proposal["diff"]:
        raise HTTPException(status_code=404, detail="A proposta não gerou nenhum teste válido.")
    return PlainTextResponse(
        proposal["diff"],
        media_type="text/x-diff; charset=utf-8",
        headers={"Content-Disposition": f'inline; filename="{proposal_id}.diff"'},
    )


@router.post("/automation-proposals/{proposal_id}/validate-sandbox")
async def validate_automation_in_sandbox(
    proposal_id: str,
    response: Response,
    async_mode: bool = Query(default=False, alias="async"),
) -> Any:
    request_id = str(uuid.uuid4())
    response.headers["X-Request-ID"] = request_id
    proposal = _service().store.get_proposal(proposal_id)
    if proposal is None:
        raise HTTPException(status_code=404, detail="Proposta não encontrada.")
    approvals = executions.approval_service
    if approvals is None:
        raise HTTPException(status_code=503, detail="Serviço de execução não inicializado.")
    if async_mode:
        job = jobs_api._manager().submit(
            "validate_sandbox",
            lambda _p: validate_proposal_in_sandbox(
                proposal,
                _service().inspector,
                approvals.policy,
                approvals.executor,
                request_id,
            ),
            requested_by=proposal.get("requested_by"),
            repository_path=proposal.get("repository_path"),
            request_id=request_id,
            target_id=proposal_id,
        )
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=job,
            headers={"Location": f"/jobs/{job['id']}", "X-Request-ID": request_id},
        )
    try:
        return await validate_proposal_in_sandbox(
            proposal,
            _service().inspector,
            approvals.policy,
            approvals.executor,
            request_id,
        )
    except RepositoryAccessError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except (ProposalEmptyError, ProposalConflictError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except (CommandNotAllowedError, ToolUnavailableError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except ExecutorBusyError as error:
        raise HTTPException(status_code=429, detail=str(error)) from error


@router.post("/automation-proposals/{proposal_id}/apply")
async def apply_automation_proposal(
    proposal_id: str,
    body: ApprovalDecision,
    response: Response,
    x_approval_token: str | None = Header(default=None),
) -> dict[str, Any]:
    request_id = str(uuid.uuid4())
    response.headers["X-Request-ID"] = request_id
    _require_approval_token(x_approval_token)
    proposal = _service().store.get_proposal(proposal_id)
    if proposal is None:
        raise HTTPException(status_code=404, detail="Proposta não encontrada.")
    try:
        return apply_proposal_to_repository(
            proposal,
            _service().inspector,
            decided_by=body.decided_by,
            note=body.note,
            request_id=request_id,
            audit=audit_log,
        )
    except RepositoryAccessError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except (ProposalEmptyError, ProposalConflictError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
