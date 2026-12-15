"""Traduz o inventário da Fase 2 e verificações solicitadas em propostas válidas."""

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.execution.policy import (
    CommandExecutionPolicy,
    CommandNotAllowedError,
    ToolUnavailableError,
)
from app.repositories.inspector import RepositoryInventory


@dataclass
class VerificationProposal:
    command: str
    arguments: list[str]
    required: bool
    reason: str
    source: str  # "planner" (derivada do inventário) ou "client" (pedida na sessão)
    valid: bool = False
    policy_error: str | None = None
    argv: list[str] | None = None
    request_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class VerificationPlanner:
    def __init__(self, policy: CommandExecutionPolicy) -> None:
        self.policy = policy

    def plan(
        self,
        inventory: RepositoryInventory,
        root: Path,
        requested: list[dict[str, Any]] | None = None,
    ) -> list[VerificationProposal]:
        proposals: list[VerificationProposal] = []
        if requested:
            proposals = [
                VerificationProposal(
                    command=item["command"],
                    arguments=list(item.get("arguments") or []),
                    required=bool(item.get("required", True)),
                    reason=item.get("reason") or "Solicitada na criação da sessão.",
                    source="client",
                )
                for item in requested
            ]
        else:
            proposals = self._from_inventory(inventory)

        seen: set[tuple[str, tuple[str, ...]]] = set()
        unique: list[VerificationProposal] = []
        for proposal in proposals:
            key = (proposal.command, tuple(proposal.arguments))
            if key in seen:
                continue
            seen.add(key)
            self._validate(proposal, root)
            unique.append(proposal)
        return unique

    def _from_inventory(self, inventory: RepositoryInventory) -> list[VerificationProposal]:
        is_python = "Python" in inventory.languages
        has_pytest = bool(inventory.test_files) or "Pytest" in inventory.frameworks
        if is_python and has_pytest:
            return [
                VerificationProposal(
                    command="pytest",
                    arguments=["-q", "--tb=short"],
                    required=True,
                    reason=(
                        f"Projeto Python com {len(inventory.test_files)} arquivo(s) de teste "
                        "detectado(s) no inventário."
                    ),
                    source="planner",
                )
            ]
        return []

    def _validate(self, proposal: VerificationProposal, root: Path) -> None:
        try:
            validated = self.policy.validate(proposal.command, proposal.arguments, root)
        except (CommandNotAllowedError, ToolUnavailableError) as error:
            proposal.valid = False
            proposal.policy_error = str(error)
            return
        proposal.valid = True
        proposal.arguments = list(validated.arguments)
        proposal.argv = list(validated.argv)
