"""Endpoints de acompanhamento e controle de jobs assíncronos."""

import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse

from app.core.jobs import JobManager, JobNotFoundError, JobStateError

router = APIRouter(tags=["jobs assíncronos"])
SSE_HEARTBEAT_SECONDS = 15.0

# Definido em app.main ao montar a aplicação.
manager: JobManager | None = None


def _manager() -> JobManager:
    if manager is None:
        raise HTTPException(status_code=503, detail="Gerenciador de jobs não inicializado.")
    return manager


@router.get("/jobs")
async def list_jobs(
    status: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[dict[str, Any]]:
    return _manager().list(status=status, kind=kind, limit=limit)


@router.get("/jobs/{job_id}")
async def get_job(job_id: str) -> dict[str, Any]:
    try:
        return _manager().get(job_id)
    except JobNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str) -> dict[str, Any]:
    try:
        return _manager().cancel(job_id)
    except JobNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except JobStateError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.get("/jobs/{job_id}/events")
async def job_events(job_id: str) -> StreamingResponse:
    svc = _manager()
    try:
        svc.get(job_id)
    except JobNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error

    async def stream() -> AsyncIterator[str]:
        async for event in svc.subscribe(job_id, heartbeat_seconds=SSE_HEARTBEAT_SECONDS):
            payload = json.dumps(event, ensure_ascii=False, default=str)
            yield f"event: job\ndata: {payload}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
