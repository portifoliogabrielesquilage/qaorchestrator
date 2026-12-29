"""Endpoints do QA Reviewer (Fase 8)."""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from app.api import jobs as jobs_api

from app.core.metrics import metrics
from app.repositories.inspector import RepositoryAccessError
from app.review.service import ReviewerUnavailableError, ReviewService, ReviewTargetNotFoundError, to_markdown

router = APIRouter(tags=["qa reviewer"])

# Definido em app.main ao montar a aplicação.
service: ReviewService | None = None


def _service() -> ReviewService:
    if service is None:
        raise HTTPException(status_code=503, detail="QA Reviewer não inicializado.")
    return service


class ReviewCreate(BaseModel):
    target_id: str = Field(pattern=r"^(AP|TD|BI|SS)-[0-9a-f]{12}$")
    requested_by: str = Field(min_length=1, max_length=100)
    # Sem modelo: só regras determinísticas, em segundos.
    use_model: bool = True
    # Correções sugeridas (exigem o modelo): novo diff de testes ou texto.
    suggest_fixes: bool = True


@router.post("/reviews", status_code=status.HTTP_201_CREATED)
async def create_review(
    body: ReviewCreate,
    response: Response,
    async_mode: bool = Query(default=False, alias="async"),
) -> Any:
    request_id = str(uuid.uuid4())
    response.headers["X-Request-ID"] = request_id
    svc = _service()
    if async_mode:
        job = jobs_api._manager().submit(
            "review",
            lambda _p: svc.create(
                target_id=body.target_id,
                requested_by=body.requested_by,
                use_model=body.use_model,
                suggest_fixes=body.suggest_fixes,
                request_id=request_id,
            ),
            requested_by=body.requested_by,
            request_id=request_id,
            target_id=body.target_id,
        )
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=job,
            headers={"Location": f"/jobs/{job['id']}", "X-Request-ID": request_id},
        )
    started_at = metrics.start()
    try:
        review = await svc.create(
            target_id=body.target_id,
            requested_by=body.requested_by,
            use_model=body.use_model,
            suggest_fixes=body.suggest_fixes,
            request_id=request_id,
        )
    except ReviewTargetNotFoundError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=404, detail=str(error)) from error
    except RepositoryAccessError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=403, detail=str(error)) from error
    except ValueError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=400, detail=str(error)) from error
    except ReviewerUnavailableError as error:
        metrics.finish(started_at, success=False)
        raise HTTPException(status_code=503, detail=str(error)) from error
    metrics.finish(started_at, success=True)
    return review


@router.get("/reviews")
async def list_reviews() -> list[dict[str, Any]]:
    return _service().store.list_reviews()


def _get(review_id: str) -> dict[str, Any]:
    review = _service().store.get_review(review_id)
    if review is None:
        raise HTTPException(status_code=404, detail="Revisão não encontrada.")
    return review


@router.get("/reviews/{review_id}")
async def get_review(review_id: str) -> dict[str, Any]:
    return _get(review_id)


@router.get("/reviews/{review_id}/report", response_class=PlainTextResponse)
async def get_review_report(review_id: str) -> PlainTextResponse:
    return PlainTextResponse(to_markdown(_get(review_id)), media_type="text/markdown; charset=utf-8")


@router.get("/reviews/{review_id}/diff", response_class=PlainTextResponse)
async def get_review_diff(review_id: str) -> PlainTextResponse:
    review = _get(review_id)
    if not review.get("diff"):
        raise HTTPException(status_code=404, detail="Esta revisão não tem correções de teste aceitas.")
    return PlainTextResponse(review["diff"], media_type="text/x-diff; charset=utf-8")
