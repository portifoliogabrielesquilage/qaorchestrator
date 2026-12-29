"""Endpoints do Security Tester (Fase 7b)."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from app.api import jobs as jobs_api

from app.api.executions import _require_approval_token
from app.core.metrics import metrics
from app.repositories.inspector import RepositoryAccessError
from app.security.service import (
    FindingNotFoundError,
    ScanNotFoundError,
    SecurityScanService,
    SecurityTesterUnavailableError,
    to_markdown,
)

router = APIRouter(tags=["security tester"])

# Definido em app.main ao montar a aplicação.
service: SecurityScanService | None = None


def _service() -> SecurityScanService:
    if service is None:
        raise HTTPException(status_code=503, detail="Security Tester não inicializado.")
    return service


class SecurityScanCreate(BaseModel):
    repository_path: str = Field(min_length=1, max_length=1000)
    requested_by: str = Field(min_length=1, max_length=100)
    paths: list[str] | None = Field(default=None, max_length=20)
    # Triagem pelo modelo local: lotes de 3 achados, mais graves primeiro.
    triage: bool = True
    max_triage: int = Field(default=9, ge=0, le=30)
    generate_cases: bool = True


class FindingDismissal(BaseModel):
    decided_by: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=5, max_length=1000)


@router.post("/security-scans", status_code=status.HTTP_201_CREATED)
async def create_security_scan(
    body: SecurityScanCreate,
    response: Response,
    async_mode: bool = Query(default=False, alias="async"),
) -> Any:
    request_id = str(uuid.uuid4())
    response.headers["X-Request-ID"] = request_id
    svc = _service()
    if async_mode:
        try:
            root = svc.inspector.validate_path(body.repository_path)
        except RepositoryAccessError as error:
            raise HTTPException(status_code=403, detail=str(error)) from error
        job = jobs_api._manager().submit(
            "security_scan",
            lambda _p: svc.create(
                repository_path=body.repository_path,
                requested_by=body.requested_by,
                paths=body.paths,
                triage=body.triage,
                max_triage=body.max_triage,
                generate_cases=body.generate_cases,
                request_id=request_id,
            ),
            requested_by=body.requested_by,
            repository_path=str(root),
            request_id=request_id,
        )
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=job,
            headers={"Location": f"/jobs/{job['id']}", "X-Request-ID": request_id},
        )
    started_at = metrics.start()
    try:
        scan = await svc.create(
            repository_path=body.repository_path,
            requested_by=body.requested_by,
            paths=body.paths,
            triage=body.triage,
            max_triage=body.max_triage,
            generate_cases=body.generate_cases,
            request_id=request_id,
        )
    except RepositoryAccessError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=403, detail=str(error)) from error
    except ValueError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=400, detail=str(error)) from error
    except SecurityTesterUnavailableError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=503, detail=str(error)) from error
    metrics.finish(started_at, success=True)
    return scan


@router.get("/security-scans")
async def list_security_scans() -> list[dict[str, Any]]:
    return _service().store.list_scans()


@router.get("/security-scans/{scan_id}")
async def get_security_scan(scan_id: str) -> dict[str, Any]:
    try:
        return _service().get(scan_id)
    except ScanNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.get("/security-scans/{scan_id}/report", response_class=PlainTextResponse)
async def get_security_scan_report(scan_id: str) -> PlainTextResponse:
    try:
        scan = _service().get(scan_id)
    except ScanNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return PlainTextResponse(to_markdown(scan), media_type="text/markdown; charset=utf-8")


@router.post("/security-scans/{scan_id}/findings/{finding_id}/dismiss")
async def dismiss_security_finding(
    scan_id: str,
    finding_id: str,
    body: FindingDismissal,
    response: Response,
    x_approval_token: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """Descarte é decisão humana: exige o mesmo token das aprovações de execução."""
    _require_approval_token(x_approval_token)
    request_id = str(uuid.uuid4())
    response.headers["X-Request-ID"] = request_id
    try:
        scan = _service().dismiss(scan_id, finding_id, body.decided_by, body.reason, request_id)
    except (ScanNotFoundError, FindingNotFoundError) as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return next(f for f in scan["findings"] if f["id"] == finding_id)
