"""Validação de propostas AP-* em sandbox e aplicação controlada no repositório original."""

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from app.core.audit import AuditLog
from app.execution.executor import CommandExecutor, _prepare_sandbox_workspace
from app.execution.policy import CommandExecutionPolicy
from app.repositories.inspector import RepositoryInspector


class ProposalEmptyError(ValueError):
    """A proposta não possui diff ou arquivo gerado para aplicar."""


class ProposalConflictError(RuntimeError):
    """O diff não pode ser aplicado com segurança (arquivo já existe ou conflito no git apply)."""


def _safe_target(root: Path, target_file: str) -> Path:
    relative = Path(target_file)
    if relative.is_absolute() or ".." in relative.parts:
        raise ProposalConflictError(f"Caminho de destino inválido: '{target_file}'.")
    resolved = (root / relative).resolve()
    if resolved != root and root not in resolved.parents:
        raise ProposalConflictError(f"Caminho fora do repositório autorizado: '{target_file}'.")
    return resolved


def _test_target_file(files: list[dict[str, str]]) -> str:
    for item in files:
        if not item["path"].endswith("__init__.py"):
            return item["path"]
    return files[-1]["path"]


def _apply_diff_or_write(root: Path, diff_text: str, files: list[dict[str, str]]) -> str:
    """Aplica o diff com `git apply` quando há `.git`, ou cria os arquivos quando não há."""
    for item in files:
        _safe_target(root, item["path"])

    if (root / ".git").exists() and shutil.which("git"):
        check = subprocess.run(
            ["git", "apply", "--check", "-"],
            input=diff_text,
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if check.returncode != 0:
            raise ProposalConflictError(
                f"git apply --check falhou: {(check.stderr or check.stdout).strip()}"
            )
        applied = subprocess.run(
            ["git", "apply", "-"],
            input=diff_text,
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if applied.returncode != 0:
            raise ProposalConflictError(
                f"git apply falhou: {(applied.stderr or applied.stdout).strip()}"
            )
        return "git_apply"

    for item in files:
        target = _safe_target(root, item["path"])
        if target.exists() and not item["path"].endswith("__init__.py"):
            raise ProposalConflictError(f"O arquivo de destino já existe: '{item['path']}'.")
    for item in files:
        target = _safe_target(root, item["path"])
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(item["content"], encoding="utf-8")
    return "file_write"


async def validate_proposal_in_sandbox(
    proposal: dict[str, Any],
    inspector: RepositoryInspector,
    policy: CommandExecutionPolicy,
    executor: CommandExecutor,
    request_id: str,
) -> dict[str, Any]:
    """Aplica a proposta em uma cópia temporária e executa os testes gerados em sandbox."""
    files = proposal.get("files") or []
    if not proposal.get("diff") or not files:
        raise ProposalEmptyError("A proposta não gerou nenhum teste válido para validar.")

    target_file = _test_target_file(files)
    root = inspector.validate_path(proposal["repository_path"])
    with tempfile.TemporaryDirectory(prefix="qa-ap-sandbox-") as staging_dir:
        staged_repo = Path(staging_dir) / "repo"
        _prepare_sandbox_workspace(root, staged_repo)
        if (root / ".git").exists():
            shutil.copytree(root / ".git", staged_repo / ".git", symlinks=True)
        method = _apply_diff_or_write(staged_repo, proposal["diff"], files)
        validated = policy.validate("pytest", ["-q", "--tb=short", target_file], staged_repo)
        executor.reserve()
        try:
            evidence = await executor.run(validated, request_id)
        finally:
            executor.release()

    return {
        "proposal_id": proposal["id"],
        "target_file": target_file,
        "applied_in_sandbox": True,
        "apply_method": method,
        "passed": evidence["exit_code"] == 0 and not evidence["timed_out"],
        "evidence": evidence,
    }


def apply_proposal_to_repository(
    proposal: dict[str, Any],
    inspector: RepositoryInspector,
    *,
    decided_by: str,
    note: str,
    request_id: str,
    audit: AuditLog,
) -> dict[str, Any]:
    """Aplica a proposta aprovada pelo operador diretamente no repositório original."""
    files = proposal.get("files") or []
    if not proposal.get("diff") or not files:
        raise ProposalEmptyError("A proposta não gerou nenhum teste válido para aplicar.")

    target_file = _test_target_file(files)
    root = inspector.validate_path(proposal["repository_path"])
    method = _apply_diff_or_write(root, proposal["diff"], files)
    audit.record(
        request_id=request_id,
        operation="automation_apply",
        agent="automation-engineer",
        requester=decided_by,
        proposal_id=proposal["id"],
        repository_path=str(root),
        target_file=target_file,
        method=method,
        note=note,
        status="applied",
    )
    return {
        "proposal_id": proposal["id"],
        "repository_path": str(root),
        "target_file": target_file,
        "applied": True,
        "method": method,
        "decided_by": decided_by,
        "note": note,
    }
