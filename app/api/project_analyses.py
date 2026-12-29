"""Endpoints do Project Analyst: análise do projeto (ou de um escopo) com prova conferida."""

from typing import Any

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from app.api import jobs as jobs_api
from app.core.audit import current_request_id
from app.core.llm import LLMError
from app.core.metrics import metrics
from app.project_analysis.service import (
    ProjectAnalysisNotFoundError,
    ProjectAnalysisService,
    ProjectAnalystUnavailableError,
    render_report,
)
from app.repositories.inspector import RepositoryAccessError

router = APIRouter(tags=["project analyst"])

# Definido em app.main ao montar a aplicação.
service: ProjectAnalysisService | None = None


def _service() -> ProjectAnalysisService:
    if service is None:
        raise HTTPException(status_code=503, detail="Project Analyst não inicializado.")
    return service


class ProjectAnalysisCreate(BaseModel):
    repository_path: str = Field(min_length=1, max_length=1000)
    requested_by: str = Field(min_length=1, max_length=100)
    # Escopo: pastas ou arquivos relativos à raiz. Vazio = projeto inteiro.
    paths: list[str] | None = Field(default=None, max_length=50)
    # Cada pedaço é uma chamada ao modelo (~30 s a 2 min no 4B em CPU).
    max_chunks: int = Field(default=12, ge=1, le=300)
    synthesize: bool = Field(default=True)
    # Regras sobre os testes existentes + cruzamento com o código; sem modelo, segundos.
    audit_tests: bool = Field(default=True)


class ProjectAnalysisSynthesisRequest(BaseModel):
    requested_by: str | None = Field(default=None, min_length=1, max_length=100)


@router.post("/project-analyses", status_code=status.HTTP_201_CREATED)
async def create_project_analysis(
    body: ProjectAnalysisCreate,
    async_mode: bool = Query(default=False, alias="async"),
) -> Any:
    svc = _service()
    request_id = current_request_id()
    if async_mode:
        try:
            root = svc.inspector.validate_path(body.repository_path)
        except RepositoryAccessError as error:
            raise HTTPException(status_code=403, detail=str(error)) from error
        job = jobs_api._manager().submit(
            "project_analysis",
            lambda on_progress: svc.create(
                repository_path=body.repository_path,
                requested_by=body.requested_by,
                paths=body.paths,
                max_chunks=body.max_chunks,
                request_id=request_id,
                synthesize=body.synthesize,
                audit_tests=body.audit_tests,
                on_progress=on_progress,
            ),
            requested_by=body.requested_by,
            repository_path=str(root),
            request_id=request_id,
        )
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=job,
            headers={"Location": f"/jobs/{job['id']}"},
        )
    started_at = metrics.start()
    try:
        analysis = await svc.create(
            repository_path=body.repository_path,
            requested_by=body.requested_by,
            paths=body.paths,
            max_chunks=body.max_chunks,
            request_id=request_id,
            synthesize=body.synthesize,
            audit_tests=body.audit_tests,
        )
    except RepositoryAccessError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=403, detail=str(error)) from error
    except ValueError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=400, detail=str(error)) from error
    except ProjectAnalystUnavailableError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=503, detail=str(error)) from error
    except LLMError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=502, detail=f"Falha ao consultar o modelo: {error}") from error
    metrics.finish(started_at, success=True)
    return analysis


@router.post("/project-analyses/{analysis_id}/synthesis")
async def resynthesize_project_analysis(
    analysis_id: str,
    body: ProjectAnalysisSynthesisRequest | None = None,
) -> dict[str, Any]:
    started_at = metrics.start()
    try:
        analysis = await _service().resynthesize(
            analysis_id=analysis_id,
            requested_by=body.requested_by if body else None,
            request_id=current_request_id(),
        )
    except ProjectAnalysisNotFoundError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=400, detail=str(error)) from error
    except ProjectAnalystUnavailableError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=503, detail=str(error)) from error
    except LLMError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=502, detail=f"Falha ao consultar o modelo: {error}") from error
    metrics.finish(started_at, success=True)
    return analysis


@router.get("/project-analyses")
async def list_project_analyses() -> list[dict[str, Any]]:
    return _service().store.list_analyses()


@router.get("/project-analyses/{analysis_id}")
async def get_project_analysis(analysis_id: str) -> dict[str, Any]:
    analysis = _service().store.get_analysis(analysis_id)
    if analysis is None:
        raise HTTPException(status_code=404, detail="Análise não encontrada.")
    return analysis


@router.get("/project-analyses/{analysis_id}/report", response_class=PlainTextResponse)
async def get_project_analysis_report(analysis_id: str) -> PlainTextResponse:
    analysis = _service().store.get_analysis(analysis_id)
    if analysis is None:
        raise HTTPException(status_code=404, detail="Análise não encontrada.")
    return PlainTextResponse(render_report(analysis), media_type="text/markdown; charset=utf-8")
