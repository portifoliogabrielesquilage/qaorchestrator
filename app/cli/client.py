"""Cliente HTTP/SSE assíncrono para os endpoints do QA Agent Ecosystem."""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx


class QAClientError(RuntimeError):
    """Erro HTTP ou de comunicação retornado pela API do orquestrador."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class QAClient:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8000",
        *,
        approval_token: str = "",
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.approval_token = approval_token
        self.timeout = timeout
        self._transport = transport

    def _http(self, *, timeout: float | httpx.Timeout | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout if timeout is not None else self.timeout,
            transport=self._transport,
        )

    def _token_headers(self, token: str | None = None) -> dict[str, str]:
        effective = token if token is not None else self.approval_token
        return {"X-Approval-Token": effective} if effective else {}

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        expect_text: bool = False,
    ) -> Any:
        try:
            async with self._http() as client:
                response = await client.request(
                    method, path, json=json_body, params=params, headers=headers
                )
        except httpx.HTTPError as error:
            raise QAClientError(f"Falha ao conectar em {self.base_url}: {type(error).__name__}.") from error

        if response.status_code >= 400:
            detail = response.text
            try:
                body = response.json()
                if isinstance(body, dict) and "detail" in body:
                    detail = str(body["detail"])
            except ValueError:
                pass
            raise QAClientError(detail, status_code=response.status_code)

        return response.text if expect_text else response.json()

    # Sistema ------------------------------------------------------------------

    async def health(self) -> dict[str, Any]:
        return await self._request("GET", "/health")

    # Sessões de QA ------------------------------------------------------------

    async def list_runs(self) -> list[dict[str, Any]]:
        return await self._request("GET", "/qa-runs")

    async def get_run(self, run_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/qa-runs/{run_id}")

    async def get_run_report(self, run_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/qa-runs/{run_id}/report")

    async def create_run(
        self,
        *,
        repository_path: str,
        project_name: str,
        objective: str,
        requested_by: str,
        async_mode: bool = True,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/qa-runs",
            params={"async": "true"} if async_mode else None,
            json_body={
                "repository_path": repository_path,
                "project_name": project_name,
                "objective": objective,
                "requested_by": requested_by,
            },
        )

    async def advance_run(self, run_id: str, *, async_mode: bool = True) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/qa-runs/{run_id}/advance",
            params={"async": "true"} if async_mode else None,
        )

    # Aprovações ---------------------------------------------------------------

    async def list_requests(self) -> list[dict[str, Any]]:
        return await self._request("GET", "/executions/requests")

    async def approve_request(
        self,
        request_id: str,
        *,
        decided_by: str,
        note: str = "",
        token: str | None = None,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/executions/requests/{request_id}/approve",
            headers=self._token_headers(token),
            json_body={"decided_by": decided_by, "note": note},
        )

    async def reject_request(
        self,
        request_id: str,
        *,
        decided_by: str,
        note: str = "",
        token: str | None = None,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/executions/requests/{request_id}/reject",
            headers=self._token_headers(token),
            json_body={"decided_by": decided_by, "note": note},
        )

    # Jobs assíncronos e SSE ---------------------------------------------------

    async def list_jobs(
        self,
        *,
        status: str | None = None,
        kind: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if status:
            params["status"] = status
        if kind:
            params["kind"] = kind
        return await self._request("GET", "/jobs", params=params)

    async def get_job(self, job_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/jobs/{job_id}")

    async def cancel_job(self, job_id: str) -> dict[str, Any]:
        return await self._request("POST", f"/jobs/{job_id}/cancel")

    async def stream_job_events(self, job_id: str) -> AsyncIterator[dict[str, Any]]:
        try:
            stream_timeout = httpx.Timeout(
                connect=self.timeout,
                read=None,
                write=self.timeout,
                pool=self.timeout,
            )
            async with self._http(timeout=stream_timeout) as client:
                async with client.stream(
                    "GET",
                    f"/jobs/{job_id}/events",
                    headers={"Accept": "text/event-stream"},
                ) as response:
                    if response.status_code >= 400:
                        raise QAClientError(
                            f"Falha ao assinar eventos de {job_id}.",
                            status_code=response.status_code,
                        )
                    async for line in response.aiter_lines():
                        if line.startswith("data: "):
                            yield json.loads(line[6:])
        except httpx.HTTPError as error:
            raise QAClientError(f"Erro no stream SSE de {job_id}: {type(error).__name__}.") from error

    # Análises de projeto ------------------------------------------------------

    async def list_project_analyses(self) -> list[dict[str, Any]]:
        return await self._request("GET", "/project-analyses")

    async def create_project_analysis(
        self,
        *,
        repository_path: str,
        requested_by: str,
        paths: list[str] | None = None,
        max_chunks: int = 12,
        async_mode: bool = True,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/project-analyses",
            params={"async": "true"} if async_mode else None,
            json_body={
                "repository_path": repository_path,
                "requested_by": requested_by,
                "paths": paths or None,
                "max_chunks": max_chunks,
                "synthesize": True,
                "audit_tests": True,
            },
        )

    async def get_project_analysis_report(self, analysis_id: str) -> str:
        return await self._request("GET", f"/project-analyses/{analysis_id}/report", expect_text=True)

    # Investigações, Segurança e Automação -------------------------------------

    async def list_bug_investigations(self) -> list[dict[str, Any]]:
        return await self._request("GET", "/bug-investigations")

    async def get_bug_investigation_report(self, investigation_id: str) -> str:
        return await self._request("GET", f"/bug-investigations/{investigation_id}/report", expect_text=True)

    async def list_security_scans(self) -> list[dict[str, Any]]:
        return await self._request("GET", "/security-scans")

    async def get_security_scan_report(self, scan_id: str) -> str:
        return await self._request("GET", f"/security-scans/{scan_id}/report", expect_text=True)

    async def list_proposals(self) -> list[dict[str, Any]]:
        return await self._request("GET", "/automation-proposals")

    async def get_proposal_diff(self, proposal_id: str) -> str:
        return await self._request("GET", f"/automation-proposals/{proposal_id}/diff", expect_text=True)

    async def validate_proposal_sandbox(
        self, proposal_id: str, *, async_mode: bool = True
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/automation-proposals/{proposal_id}/validate-sandbox",
            params={"async": "true"} if async_mode else None,
        )

    async def apply_proposal(
        self,
        proposal_id: str,
        *,
        decided_by: str,
        note: str = "",
        token: str | None = None,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/automation-proposals/{proposal_id}/apply",
            headers=self._token_headers(token),
            json_body={"decided_by": decided_by, "note": note},
        )
