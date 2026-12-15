import json
import logging
from datetime import UTC, datetime
from typing import Any


logger = logging.getLogger("qa_agent.audit")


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
        self.events.append(entry)
        logger.info(json.dumps(entry, ensure_ascii=False, default=str))
        if self.store is not None:
            try:
                self.store.record_event(entry)
            except Exception:  # a auditoria em log nunca deve derrubar a requisição
                logger.exception("Falha ao persistir evento de auditoria")


audit_log = AuditLog()
