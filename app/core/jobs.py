"""Gerenciador de jobs assíncronos em processo com persistência SQLite e SSE."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from app.core.audit import AuditLog
from app.repositories.inspector import RepositoryInspector
from app.storage.audit_store import JobStore, utc_now

TERMINAL_JOB_STATUSES = {"completed", "failed", "cancelled"}
ProgressCallback = Callable[..., None]
JobFactory = Callable[[ProgressCallback], Awaitable[Any]]


class JobNotFoundError(LookupError):
    pass


class JobStateError(RuntimeError):
    """O job já foi encerrado e não pode mudar de estado."""


class JobManager:
    AGENT = "job-manager"

    def __init__(self, store: JobStore, audit: AuditLog | None = None) -> None:
        self.store = store
        self.audit = audit
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._subscribers: dict[str, list[asyncio.Queue[dict[str, Any]]]] = {}

    def recover_orphans(self) -> int:
        """Marca jobs presos em queued/running após reinício do servidor como failed."""
        count = self.store.recover_orphans()
        if count and self.audit:
            self.audit.record(
                operation="job_recovery",
                agent=self.AGENT,
                status="recovered",
                recovered_count=count,
            )
        return count

    def get(self, job_id: str) -> dict[str, Any]:
        job = self.store.get_job(job_id)
        if job is None:
            raise JobNotFoundError(f"Job '{job_id}' não encontrado.")
        return job

    def list(
        self,
        *,
        status: str | None = None,
        kind: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        return self.store.list_jobs(status=status, kind=kind, limit=limit)

    def submit(
        self,
        kind: str,
        coro_factory: JobFactory,
        *,
        requested_by: str | None = None,
        repository_path: str | None = None,
        request_id: str | None = None,
        target_id: str | None = None,
    ) -> dict[str, Any]:
        """Agenda um job assíncrono e retorna imediatamente o snapshot inicial (`queued`)."""
        job = self.store.create_job(
            kind=kind,
            requested_by=requested_by,
            repository_path=repository_path,
            request_id=request_id,
            target_id=target_id,
            progress={"step": "queued", "current": 0, "total": None, "message": "Na fila."},
        )
        job_id = job["id"]
        self._record_audit(job, "queued")

        def report_progress(
            step: str,
            *,
            current: int | None = None,
            total: int | None = None,
            message: str = "",
        ) -> None:
            payload = {
                "step": step,
                "current": current,
                "total": total,
                "message": RepositoryInspector.redact_secrets(message)[:500],
            }
            updated = self.store.update_job(job_id, progress=payload)
            if updated is not None:
                self._notify(job_id, updated)

        async def _runner() -> None:
            running = self.store.update_job(
                job_id,
                status="running",
                started_at=utc_now(),
                progress={"step": "running", "current": None, "total": None, "message": "Executando."},
            )
            if running is not None:
                self._notify(job_id, running)
                self._record_audit(running, "running")
            try:
                result = await coro_factory(report_progress)
            except asyncio.CancelledError:
                cancelled = self.store.update_job(
                    job_id,
                    status="cancelled",
                    finished_at=utc_now(),
                    progress={"step": "cancelled", "current": None, "total": None, "message": "Cancelado."},
                )
                if cancelled is not None:
                    self._notify(job_id, cancelled)
                    self._record_audit(cancelled, "cancelled")
                raise
            except Exception as error:  # noqa: BLE001
                message = RepositoryInspector.redact_secrets(f"{type(error).__name__}: {error}")[:1000]
                failed = self.store.update_job(
                    job_id,
                    status="failed",
                    finished_at=utc_now(),
                    error=message,
                    progress={"step": "failed", "current": None, "total": None, "message": message},
                )
                if failed is not None:
                    self._notify(job_id, failed)
                    self._record_audit(failed, "failed", error=message)
            else:
                resolved_target = target_id
                if isinstance(result, dict):
                    resolved_target = (
                        result.get("id")
                        or result.get("proposal_id")
                        or result.get("analysis_id")
                        or resolved_target
                    )
                completed = self.store.update_job(
                    job_id,
                    status="completed",
                    finished_at=utc_now(),
                    target_id=resolved_target,
                    result=result if isinstance(result, (dict, list)) else {"value": result},
                    progress={"step": "completed", "current": None, "total": None, "message": "Concluído."},
                )
                if completed is not None:
                    self._notify(job_id, completed)
                    self._record_audit(completed, "completed")
            finally:
                self._tasks.pop(job_id, None)

        task = asyncio.create_task(_runner(), name=f"qa-job-{job_id}")
        self._tasks[job_id] = task
        return job

    def cancel(self, job_id: str) -> dict[str, Any]:
        job = self.get(job_id)
        if job["status"] in TERMINAL_JOB_STATUSES:
            raise JobStateError(f"Job '{job_id}' já está em estado terminal ('{job['status']}').")
        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()
        cancelled = self.store.update_job(
            job_id,
            status="cancelled",
            finished_at=utc_now(),
            progress={"step": "cancelled", "current": None, "total": None, "message": "Cancelado."},
        )
        assert cancelled is not None
        self._notify(job_id, cancelled)
        self._record_audit(cancelled, "cancelled")
        return cancelled

    async def subscribe(
        self, job_id: str, *, heartbeat_seconds: float | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        """Emite estado, atualizações e heartbeats opcionais até um estado terminal."""
        current = self.get(job_id)
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers.setdefault(job_id, []).append(queue)
        try:
            yield current
            if current["status"] in TERMINAL_JOB_STATUSES:
                return
            while True:
                if heartbeat_seconds is None:
                    event = await queue.get()
                else:
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
                    except asyncio.TimeoutError:
                        yield {
                            **current,
                            "heartbeat": True,
                            "progress": current.get("progress") or {},
                        }
                        continue
                current = event
                yield event
                if event["status"] in TERMINAL_JOB_STATUSES:
                    return
        finally:
            subs = self._subscribers.get(job_id)
            if subs and queue in subs:
                subs.remove(queue)
                if not subs:
                    self._subscribers.pop(job_id, None)

    def _notify(self, job_id: str, snapshot: dict[str, Any]) -> None:
        for queue in list(self._subscribers.get(job_id, ())):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(snapshot)
            except asyncio.QueueFull:
                pass

    def _record_audit(self, job: dict[str, Any], status: str, **extra: Any) -> None:
        if self.audit is None:
            return
        self.audit.record(
            request_id=job.get("request_id"),
            operation="async_job",
            agent=self.AGENT,
            requester=job.get("requested_by"),
            repository_path=job.get("repository_path"),
            job_id=job["id"],
            job_kind=job["kind"],
            target_id=job.get("target_id"),
            status=status,
            **extra,
        )
