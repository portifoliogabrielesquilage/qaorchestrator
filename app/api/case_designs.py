"""Endpoints do Test Designer (Fase 5)."""

import uuid
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from app.api import jobs as jobs_api

from app.core.metrics import metrics
from app.repositories.inspector import RepositoryAccessError
from app.test_design.export import to_markdown
from app.test_design.service import DesignerUnavailableError, TestDesignService

router = APIRouter(tags=["test designer"])

# Definido em app.main ao montar a aplicação.
service: TestDesignService | None = None


def _service() -> TestDesignService:
    if service is None:
        raise HTTPException(status_code=503, detail="Test Designer não inicializado.")
    return service


class TestDesignCreate(BaseModel):
    __test__ = False

    repository_path: str = Field(min_length=1, max_length=1000)
    requested_by: str = Field(min_length=1, max_length=100)
    # Restringe a análise a arquivos ou pastas (caminhos relativos ao repositório).
    paths: list[str] | None = Field(default=None, max_length=20)
    max_units: int = Field(default=6, ge=1, le=40)
    max_cases_per_unit: int = Field(default=4, ge=1, le=8)
    include_private: bool = False
    # false: só extrai as unidades, sem chamar o modelo (rápido).
    generate: bool = True
    # batch: lotes de até 3 unidades numa resposta (mais rápido).
    # per_type: uma chamada por unidade e por tipo (positivo, negativo, borda),
    # resposta de até 1.200 tokens; mais lento, força negativos e de borda.
    mode: Literal["batch", "per_type"] = "batch"
    max_cases_per_type: int = Field(default=2, ge=1, le=4)
    # Pede ao modelo a seleção semântica e filtra os símbolos contra o código real.
    discover_units: bool = True


@router.post("/test-designs", status_code=status.HTTP_201_CREATED)
async def create_test_design(
    body: TestDesignCreate,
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
            "test_design",
            lambda _p: svc.create(
                repository_path=body.repository_path,
                requested_by=body.requested_by,
                paths=body.paths,
                max_units=body.max_units,
                max_cases_per_unit=body.max_cases_per_unit,
                include_private=body.include_private,
                generate=body.generate,
                request_id=request_id,
                mode=body.mode,
                max_cases_per_type=body.max_cases_per_type,
                discover_units=body.discover_units,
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
        design = await svc.create(
            repository_path=body.repository_path,
            requested_by=body.requested_by,
            paths=body.paths,
            max_units=body.max_units,
            max_cases_per_unit=body.max_cases_per_unit,
            include_private=body.include_private,
            generate=body.generate,
            request_id=request_id,
            mode=body.mode,
            max_cases_per_type=body.max_cases_per_type,
            discover_units=body.discover_units,
        )
    except RepositoryAccessError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=403, detail=str(error)) from error
    except ValueError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=400, detail=str(error)) from error
    except DesignerUnavailableError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=503, detail=str(error)) from error
    metrics.finish(started_at, success=design["status"] in {"completed", "extracted"})
    return design


@router.get("/test-designs")
async def list_test_designs() -> list[dict[str, Any]]:
    return _service().store.list_designs()


@router.get("/test-designs/{design_id}")
async def get_test_design(design_id: str) -> dict[str, Any]:
    design = _service().store.get_design(design_id)
    if design is None:
        raise HTTPException(status_code=404, detail="Desenho de teste não encontrado.")
    return design


@router.get("/test-designs/{design_id}/export", response_model=None)
async def export_test_design(
    design_id: str, format: Literal["json", "markdown"] = Query(default="markdown")
) -> dict[str, Any] | PlainTextResponse:
    design = _service().store.get_design(design_id)
    if design is None:
        raise HTTPException(status_code=404, detail="Desenho de teste não encontrado.")
    if format == "json":
        return design
    return PlainTextResponse(
        to_markdown(design),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'inline; filename="{design_id}.md"'},
    )
