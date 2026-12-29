"""Endpoints do Bug Investigator (Fase 7)."""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field, model_validator

from app.api import jobs as jobs_api
from app.core.metrics import metrics
from app.core.llm import LLMError
from app.investigation.service import BugInvestigationService, InvestigatorUnavailableError
from app.repositories.inspector import RepositoryAccessError

router = APIRouter(tags=["bug investigator"])

# Definido em app.main ao montar a aplicação.
service: BugInvestigationService | None = None


def _service() -> BugInvestigationService:
    if service is None:
        raise HTTPException(status_code=503, detail="Bug Investigator não inicializado.")
    return service


class BugInvestigationCreate(BaseModel):
    repository_path: str = Field(min_length=1, max_length=1000)
    requested_by: str = Field(min_length=1, max_length=100)
    # O QA relata a falha que observou; o sistema não executa nada.
    description: str | None = Field(default=None, max_length=10_000)
    test_output: str | None = Field(default=None, max_length=200_000)
    logs: str | None = Field(default=None, max_length=200_000)

    @model_validator(mode="after")
    def _has_failure_input(self) -> "BugInvestigationCreate":
        if not any((v or "").strip() for v in (self.description, self.test_output, self.logs)):
            raise ValueError("Informe ao menos um dos campos: description, test_output ou logs.")
        return self


@router.post("/bug-investigations", status_code=status.HTTP_201_CREATED)
async def create_bug_investigation(
    body: BugInvestigationCreate,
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
            "bug_investigation",
            lambda _p: svc.create(
                repository_path=body.repository_path,
                requested_by=body.requested_by,
                description=body.description,
                test_output=body.test_output,
                logs=body.logs,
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
        investigation = await svc.create(
            repository_path=body.repository_path,
            requested_by=body.requested_by,
            description=body.description,
            test_output=body.test_output,
            logs=body.logs,
            request_id=request_id,
        )
    except RepositoryAccessError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=403, detail=str(error)) from error
    except ValueError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=400, detail=str(error)) from error
    except InvestigatorUnavailableError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=503, detail=str(error)) from error
    except LLMError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=502, detail=f"Falha ao consultar o modelo: {error}") from error
    metrics.finish(started_at, success=True)
    return investigation


@router.get("/bug-investigations")
async def list_bug_investigations() -> list[dict[str, Any]]:
    return _service().store.list_investigations()


@router.get("/bug-investigations/{investigation_id}")
async def get_bug_investigation(investigation_id: str) -> dict[str, Any]:
    investigation = _service().store.get_investigation(investigation_id)
    if investigation is None:
        raise HTTPException(status_code=404, detail="Investigação não encontrada.")
    return investigation


@router.get("/bug-investigations/{investigation_id}/report", response_class=PlainTextResponse)
async def get_bug_investigation_report(investigation_id: str) -> PlainTextResponse:
    investigation = _service().store.get_investigation(investigation_id)
    if investigation is None:
        raise HTTPException(status_code=404, detail="Investigação não encontrada.")
    header = (
        f"# Investigação {investigation['id']}\n\n"
        f"> {investigation['source_note']}\n\n"
    )
    check = investigation["citation_check"]
    if not check["citations_valid"]:
        header += f"> Atenção: citações inválidas: {', '.join(check['invalid_citations'])}\n\n"
    return PlainTextResponse(header + investigation["report"], media_type="text/markdown; charset=utf-8")
