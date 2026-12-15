"""Ciclo de vida das solicitações de execução com aprovação humana.

Estados: pending -> approved -> running -> executed | failed
         pending -> rejected
         approved -> expired (aprovação não usada dentro do prazo)
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.audit import AuditLog
from app.execution.evidence_analysis import evidence_status  # noqa: F401 (reexportado)
from app.execution.executor import CommandExecutor
from app.execution.policy import CommandExecutionPolicy, CommandNotAllowedError
from app.repositories.inspector import RepositoryInspector
from app.storage.audit_store import AuditStore


class RequestNotFoundError(LookupError):
    pass


class ApprovalStateError(RuntimeError):
    """A operação não é permitida no status atual da solicitação."""


class ApprovalService:
    AGENT = "command-executor"

    def __init__(
        self,
        store: AuditStore,
        policy: CommandExecutionPolicy,
        inspector: RepositoryInspector,
        executor: CommandExecutor,
        audit: AuditLog,
        approval_ttl_seconds: int = 900,
    ) -> None:
        self.store = store
        self.policy = policy
        self.inspector = inspector
        self.executor = executor
        self.audit = audit
        self.approval_ttl = timedelta(seconds=approval_ttl_seconds)

    def _audit(self, request: dict[str, Any], status: str, **extra: Any) -> None:
        self.audit.record(
            request_id=request["id"],
            operation="command_execution",
            agent=self.AGENT,
            tool=request["command"],
            requester=request["requested_by"],
            arguments=request["arguments"],
            repository_path=request["repository_path"],
            status=status,
            **extra,
        )

    def get(self, request_id: str) -> dict[str, Any]:
        request = self.store.get_request(request_id)
        if request is None:
            raise RequestNotFoundError(f"Solicitação '{request_id}' não encontrada.")
        return request

    def create(
        self,
        *,
        repository_path: str,
        command: str,
        arguments: list[str],
        requested_by: str,
        justification: str,
    ) -> dict[str, Any]:
        root = self.inspector.validate_path(repository_path)
        validated = self.policy.validate(command, arguments, root)
        request = self.store.create_request(
            requested_by=requested_by,
            justification=justification,
            repository_path=str(root),
            command=command,
            arguments=list(validated.arguments),
            argv=list(validated.argv),
        )
        self._audit(request, "pending", justification=justification)
        return request

    def approve(self, request_id: str, approved_by: str, note: str = "") -> dict[str, Any]:
        request = self.get(request_id)
        expires_at = (datetime.now(UTC) + self.approval_ttl).isoformat()
        if not self.store.transition_request(
            request_id,
            ("pending",),
            "approved",
            decided_by=approved_by,
            decided_at=datetime.now(UTC).isoformat(),
            decision_note=note,
            expires_at=expires_at,
        ):
            raise ApprovalStateError(f"Só é possível aprovar solicitações 'pending' (atual: '{request['status']}').")
        request = self.get(request_id)
        self._audit(request, "approved", approved_by=approved_by, note=note, expires_at=expires_at)
        return request

    def reject(self, request_id: str, rejected_by: str, reason: str) -> dict[str, Any]:
        request = self.get(request_id)
        if not self.store.transition_request(
            request_id,
            ("pending", "approved"),
            "rejected",
            decided_by=rejected_by,
            decided_at=datetime.now(UTC).isoformat(),
            decision_note=reason,
        ):
            raise ApprovalStateError(f"Não é possível rejeitar no status '{request['status']}'.")
        request = self.get(request_id)
        self._audit(request, "rejected", rejected_by=rejected_by, reason=reason)
        return request

    def expire_if_due(self, request_id: str) -> dict[str, Any]:
        """Marca como 'expired' uma aprovação vencida e retorna a solicitação atual."""
        request = self.get(request_id)
        if (
            request["status"] == "approved"
            and request["expires_at"]
            and datetime.fromisoformat(request["expires_at"]) < datetime.now(UTC)
            and self.store.transition_request(request_id, ("approved",), "expired")
        ):
            request = self.get(request_id)
            self._audit(request, "expired")
        return request

    async def execute(self, request_id: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Executa uma solicitação aprovada. Retorna (solicitação, evidência)."""
        request = self.get(request_id)
        if request["status"] != "approved":
            self._audit(request, "execution_blocked", current_status=request["status"])
            raise ApprovalStateError(
                f"Execução bloqueada: a solicitação precisa estar 'approved' (atual: '{request['status']}')."
            )
        if request["expires_at"] and datetime.fromisoformat(request["expires_at"]) < datetime.now(UTC):
            self.store.transition_request(request_id, ("approved",), "expired")
            request = self.get(request_id)
            self._audit(request, "expired")
            raise ApprovalStateError("A aprovação expirou; crie uma nova solicitação.")

        # Revalida contra a política e a allowlist atuais: o comando executado deve
        # ser exatamente o comando aprovado.
        try:
            root = self.inspector.validate_path(request["repository_path"])
            validated = self.policy.validate(request["command"], request["arguments"], root)
        except (CommandNotAllowedError, ValueError, RuntimeError) as error:
            self.store.transition_request(
                request_id, ("approved",), "failed", failure_reason=f"revalidação: {error}"
            )
            self._audit(self.get(request_id), "failed", reason=str(error))
            raise
        if list(validated.argv) != request["argv"]:
            self.store.transition_request(
                request_id, ("approved",), "failed", failure_reason="comando divergente do aprovado"
            )
            self._audit(self.get(request_id), "failed", reason="argv divergente")
            raise CommandNotAllowedError("O comando atual difere do comando aprovado.")

        self.executor.reserve()
        try:
            if not self.store.transition_request(request_id, ("approved",), "running"):
                raise ApprovalStateError("A solicitação já foi executada ou alterada.")
            self._audit(self.get(request_id), "running")
            try:
                evidence = await self.executor.run(validated, request_id)
            except Exception as error:  # falha ao iniciar o processo, limites etc.
                self.store.transition_request(
                    request_id, ("running",), "failed", failure_reason=type(error).__name__
                )
                self._audit(self.get(request_id), "failed", error_type=type(error).__name__)
                raise
        finally:
            self.executor.release()

        self.store.save_evidence(evidence)
        final_status = "failed" if evidence["timed_out"] else "executed"
        self.store.transition_request(
            request_id,
            ("running",),
            final_status,
            evidence_id=evidence["id"],
            failure_reason="timeout" if evidence["timed_out"] else None,
        )
        request = self.get(request_id)
        self._audit(
            request,
            final_status,
            evidence_id=evidence["id"],
            exit_code=evidence["exit_code"],
            timed_out=evidence["timed_out"],
            duration_seconds=evidence["duration_seconds"],
            repository_modified=evidence["repository_modified"],
        )
        return request, evidence

