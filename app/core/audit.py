import json
import logging
from contextvars import ContextVar, Token
from datetime import UTC, datetime
from typing import Any


logger = logging.getLogger("qa_agent.audit")

# ID da requisição HTTP em andamento, definido pelo middleware da API. Todo
# evento gravado durante a requisição (inclusive cada chamada ao modelo,
# `llm_call`) herda esse ID quando não informa outro.
_current_request_id: ContextVar[str | None] = ContextVar("request_id", default=None)


def current_request_id() -> str | None:
    return _current_request_id.get()


def bind_request_id(request_id: str) -> Token[str | None]:
    return _current_request_id.set(request_id)


def reset_request_id(token: Token[str | None]) -> None:
    _current_request_id.reset(token)


class AuditLog:
    """Auditoria em memória e log JSON, com persistência opcional em SQLite."""

    def __init__(self, store: Any | None = None) -> None:
        self.events: list[dict[str, Any]] = []
        self.store = store

    def attach_store(self, store: Any) -> None:
        self.store = store

    def record(self, **event: Any) -> None:
        entry = {
            "timestamp": datetime.now(UTC).isoformat(),
            **event,
        }
        if entry.get("request_id") is None and (request_id := current_request_id()):
            entry["request_id"] = request_id
        self.events.append(entry)
        logger.info(json.dumps(entry, ensure_ascii=False, default=str))
        if self.store is not None:
            try:
                self.store.record_event(entry)
            except Exception:  # a auditoria em log nunca deve derrubar a requisição
                logger.exception("Falha ao persistir evento de auditoria")


audit_log = AuditLog()
