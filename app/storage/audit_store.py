"""Persistência de auditoria, solicitações de execução e evidências em SQLite."""

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    request_id TEXT,
    operation TEXT,
    agent TEXT,
    tool TEXT,
    requester TEXT,
    status TEXT,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_request ON audit_events(request_id);

CREATE TABLE IF NOT EXISTS execution_requests (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    justification TEXT NOT NULL,
    repository_path TEXT NOT NULL,
    command TEXT NOT NULL,
    arguments TEXT NOT NULL,
    argv TEXT NOT NULL,
    status TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    decision_note TEXT,
    expires_at TEXT,
    evidence_id TEXT,
    failure_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_requests_status ON execution_requests(status);

CREATE TABLE IF NOT EXISTS evidences (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL REFERENCES execution_requests(id),
    created_at TEXT NOT NULL,
    command TEXT NOT NULL,
    argv TEXT NOT NULL,
    cwd TEXT NOT NULL,
    exit_code INTEGER,
    timed_out INTEGER NOT NULL,
    duration_seconds REAL NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    stdout TEXT NOT NULL,
    stderr TEXT NOT NULL,
    stdout_truncated INTEGER NOT NULL,
    stderr_truncated INTEGER NOT NULL,
    stdout_bytes INTEGER NOT NULL,
    stderr_bytes INTEGER NOT NULL,
    output_sha256 TEXT NOT NULL,
    repository_modified INTEGER NOT NULL,
    repository_changes TEXT NOT NULL,
    limits TEXT NOT NULL,
    sandbox_isolated INTEGER NOT NULL DEFAULT 0,
    sandbox_backend TEXT NOT NULL DEFAULT 'local',
    sandbox_runtime TEXT,
    sandbox_deps TEXT
);
"""

_JSON_REQUEST_FIELDS = ("arguments", "argv")
_JSON_EVIDENCE_FIELDS = ("argv", "repository_changes", "limits", "sandbox_runtime", "sandbox_deps")
_BOOL_EVIDENCE_FIELDS = (
    "timed_out",
    "stdout_truncated",
    "stderr_truncated",
    "repository_modified",
    "sandbox_isolated",
)


class AuditStore:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).expanduser()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(SCHEMA)
            cols = {row["name"] for row in connection.execute("PRAGMA table_info(evidences)")}
            if "sandbox_isolated" not in cols:
                connection.execute(
                    "ALTER TABLE evidences ADD COLUMN sandbox_isolated INTEGER NOT NULL DEFAULT 0"
                )
            if "sandbox_backend" not in cols:
                connection.execute(
                    "ALTER TABLE evidences ADD COLUMN sandbox_backend TEXT NOT NULL DEFAULT 'local'"
                )
            if "sandbox_runtime" not in cols:
                connection.execute(
                    "ALTER TABLE evidences ADD COLUMN sandbox_runtime TEXT"
                )
            if "sandbox_deps" not in cols:
                connection.execute(
                    "ALTER TABLE evidences ADD COLUMN sandbox_deps TEXT"
                )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.db_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    # Auditoria -----------------------------------------------------------------

    def record_event(self, event: dict[str, Any]) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO audit_events
                    (timestamp, request_id, operation, agent, tool, requester, status, payload)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.get("timestamp") or utc_now(),
                    event.get("request_id"),
                    event.get("operation"),
                    event.get("agent"),
                    event.get("tool"),
                    event.get("requester"),
                    event.get("status"),
                    json.dumps(event, ensure_ascii=False, default=str),
                ),
            )

    def list_events(self, request_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        query = "SELECT payload FROM audit_events"
        params: tuple[Any, ...] = ()
        if request_id:
            query += " WHERE request_id = ?"
            params = (request_id,)
        query += " ORDER BY id DESC LIMIT ?"
        with self._connect() as connection:
            rows = connection.execute(query, (*params, limit)).fetchall()
        return [json.loads(row["payload"]) for row in rows]

    # Solicitações de execução ----------------------------------------------------

    def create_request(
        self,
        *,
        requested_by: str,
        justification: str,
        repository_path: str,
        command: str,
        arguments: list[str],
        argv: list[str],
    ) -> dict[str, Any]:
        request_id = f"EXR-{uuid.uuid4().hex[:12]}"
        now = utc_now()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO execution_requests
                    (id, created_at, updated_at, requested_by, justification,
                     repository_path, command, arguments, argv, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')
                """,
                (
                    request_id,
                    now,
                    now,
                    requested_by,
                    justification,
                    repository_path,
                    command,
                    json.dumps(arguments),
                    json.dumps(argv),
                ),
            )
        request = self.get_request(request_id)
        assert request is not None
        return request

    def get_request(self, request_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM execution_requests WHERE id = ?", (request_id,)
            ).fetchone()
        return self._request_row(row) if row else None

    def list_requests(self, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        query = "SELECT * FROM execution_requests"
        params: tuple[Any, ...] = ()
        if status:
            query += " WHERE status = ?"
            params = (status,)
        query += " ORDER BY created_at DESC LIMIT ?"
        with self._connect() as connection:
            rows = connection.execute(query, (*params, limit)).fetchall()
        return [self._request_row(row) for row in rows]

    def transition_request(
        self,
        request_id: str,
        from_statuses: tuple[str, ...],
        to_status: str,
        **fields: Any,
    ) -> bool:
        """Muda o status de forma atômica; retorna False se o status atual não permitir."""
        allowed = {"decided_by", "decided_at", "decision_note", "expires_at", "evidence_id", "failure_reason"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"Campos não permitidos: {sorted(unknown)}")
        assignments = ", ".join(f"{name} = ?" for name in fields)
        set_clause = "status = ?, updated_at = ?" + (f", {assignments}" if assignments else "")
        placeholders = ", ".join("?" for _ in from_statuses)
        with self._connect() as connection:
            cursor = connection.execute(
                f"UPDATE execution_requests SET {set_clause} "
                f"WHERE id = ? AND status IN ({placeholders})",
                (to_status, utc_now(), *fields.values(), request_id, *from_statuses),
            )
        return cursor.rowcount == 1

    @staticmethod
    def _request_row(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        for name in _JSON_REQUEST_FIELDS:
            data[name] = json.loads(data[name])
        return data

    # Evidências ------------------------------------------------------------------

    def save_evidence(self, evidence: dict[str, Any]) -> None:
        data = dict(evidence)
        for name in _JSON_EVIDENCE_FIELDS:
            data[name] = json.dumps(data[name], ensure_ascii=False)
        for name in _BOOL_EVIDENCE_FIELDS:
            data[name] = int(bool(data[name]))
        columns = ", ".join(data)
        placeholders = ", ".join(f":{name}" for name in data)
        with self._connect() as connection:
            connection.execute(
                f"INSERT INTO evidences ({columns}) VALUES ({placeholders})", data
            )

    def get_evidence(self, evidence_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM evidences WHERE id = ?", (evidence_id,)
            ).fetchone()
        if not row:
            return None
        data = dict(row)
        for name in _JSON_EVIDENCE_FIELDS:
            data[name] = json.loads(data[name])
        for name in _BOOL_EVIDENCE_FIELDS:
            data[name] = bool(data[name])
        return data


# Sessões de QA (Fase 4) ----------------------------------------------------------

QA_RUN_SCHEMA = """
CREATE TABLE IF NOT EXISTS qa_runs (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    state TEXT NOT NULL,
    repository_path TEXT NOT NULL,
    project_name TEXT NOT NULL,
    objective TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    options TEXT NOT NULL,
    inventory_summary TEXT,
    plan TEXT NOT NULL DEFAULT '[]',
    approval_ids TEXT NOT NULL DEFAULT '[]',
    evidence_ids TEXT NOT NULL DEFAULT '[]',
    context_analysis TEXT,
    context_analysis_error TEXT,
    quality_gate TEXT,
    final_analysis TEXT,
    bug_investigation TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_qa_runs_state ON qa_runs(state);

CREATE TABLE IF NOT EXISTS qa_run_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES qa_runs(id),
    timestamp TEXT NOT NULL,
    from_state TEXT,
    to_state TEXT NOT NULL,
    request_id TEXT,
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_qa_run_steps_run ON qa_run_steps(run_id);
"""

_JSON_RUN_FIELDS = (
    "options",
    "inventory_summary",
    "plan",
    "approval_ids",
    "evidence_ids",
    "quality_gate",
    "final_analysis",
    "bug_investigation",
)
_UPDATABLE_RUN_FIELDS = {
    "inventory_summary",
    "plan",
    "approval_ids",
    "evidence_ids",
    "context_analysis",
    "context_analysis_error",
    "quality_gate",
    "final_analysis",
    "bug_investigation",
    "error",
}


class QARunStore(AuditStore):
    """Sessões de QA e o histórico de transições, no mesmo banco da auditoria."""

    def __init__(self, db_path: str | Path) -> None:
        super().__init__(db_path)
        with self._connect() as connection:
            connection.executescript(QA_RUN_SCHEMA)
            cols = {row["name"] for row in connection.execute("PRAGMA table_info(qa_runs)")}
            if "bug_investigation" not in cols:
                connection.execute("ALTER TABLE qa_runs ADD COLUMN bug_investigation TEXT")

    def create_run(
        self,
        *,
        repository_path: str,
        project_name: str,
        objective: str,
        requested_by: str,
        options: dict[str, Any],
        request_id: str | None,
    ) -> dict[str, Any]:
        run_id = f"RUN-{uuid.uuid4().hex[:12]}"
        now = utc_now()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO qa_runs
                    (id, created_at, updated_at, state, repository_path, project_name,
                     objective, requested_by, options)
                VALUES (?, ?, ?, 'created', ?, ?, ?, ?, ?)
                """,
                (run_id, now, now, repository_path, project_name, objective, requested_by,
                 json.dumps(options, ensure_ascii=False)),
            )
            connection.execute(
                "INSERT INTO qa_run_steps (run_id, timestamp, from_state, to_state, request_id, detail) "
                "VALUES (?, ?, NULL, 'created', ?, '{}')",
                (run_id, now, request_id),
            )
        run = self.get_run(run_id)
        assert run is not None
        return run

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM qa_runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            return None
        data = dict(row)
        for name in _JSON_RUN_FIELDS:
            if data[name] is not None:
                data[name] = json.loads(data[name])
        return data

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT id FROM qa_runs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [run for row in rows if (run := self.get_run(row["id"]))]

    def transition_run(
        self,
        run_id: str,
        from_state: str,
        to_state: str,
        *,
        request_id: str | None,
        detail: dict[str, Any] | None = None,
        **fields: Any,
    ) -> bool:
        """Muda o estado atomicamente e registra a transição; False se o estado mudou."""
        unknown = set(fields) - _UPDATABLE_RUN_FIELDS
        if unknown:
            raise ValueError(f"Campos não permitidos: {sorted(unknown)}")
        values = [
            json.dumps(value, ensure_ascii=False) if name in _JSON_RUN_FIELDS else value
            for name, value in fields.items()
        ]
        assignments = "".join(f", {name} = ?" for name in fields)
        now = utc_now()
        with self._connect() as connection:
            cursor = connection.execute(
                f"UPDATE qa_runs SET state = ?, updated_at = ?{assignments} WHERE id = ? AND state = ?",
                (to_state, now, *values, run_id, from_state),
            )
            if cursor.rowcount != 1:
                return False
            connection.execute(
                "INSERT INTO qa_run_steps (run_id, timestamp, from_state, to_state, request_id, detail) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, now, from_state, to_state, request_id,
                 json.dumps(detail or {}, ensure_ascii=False, default=str)),
            )
        return True

    def list_steps(self, run_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM qa_run_steps WHERE run_id = ? ORDER BY id", (run_id,)
            ).fetchall()
        return [{**dict(row), "detail": json.loads(row["detail"])} for row in rows]


# Desenhos de teste (Fase 5) -------------------------------------------------------

TEST_DESIGN_SCHEMA = """
CREATE TABLE IF NOT EXISTS test_designs (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    repository_path TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL
);
"""


class TestDesignStore(AuditStore):
    """Desenhos de teste gerados pelo Test Designer, no mesmo banco da auditoria."""

    __test__ = False

    def __init__(self, db_path: str | Path) -> None:
        super().__init__(db_path)
        with self._connect() as connection:
            connection.executescript(TEST_DESIGN_SCHEMA)

    def save_design(self, design: dict[str, Any]) -> None:
        design.setdefault("created_at", utc_now())
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO test_designs (id, created_at, repository_path, requested_by, status, payload) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    design["id"],
                    design["created_at"],
                    design["repository_path"],
                    design["requested_by"],
                    design["status"],
                    json.dumps(design, ensure_ascii=False),
                ),
            )

    def get_design(self, design_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload FROM test_designs WHERE id = ?", (design_id,)
            ).fetchone()
        return json.loads(row["payload"]) if row else None

    def list_designs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT id, created_at, repository_path, requested_by, status, payload "
                "FROM test_designs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "created_at": row["created_at"],
                "repository_path": row["repository_path"],
                "requested_by": row["requested_by"],
                "status": row["status"],
                "summary": json.loads(row["payload"])["summary"],
            }
            for row in rows
        ]


# Propostas de automação (Fase 6) ----------------------------------------------------

AUTOMATION_SCHEMA = """
CREATE TABLE IF NOT EXISTS automation_proposals (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    design_id TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL
);
"""


class AutomationProposalStore(TestDesignStore):
    """Propostas de testes automatizados (diffs), junto dos desenhos de teste."""

    def __init__(self, db_path: str | Path) -> None:
        super().__init__(db_path)
        with self._connect() as connection:
            connection.executescript(AUTOMATION_SCHEMA)

    def save_proposal(self, proposal: dict[str, Any]) -> None:
        proposal.setdefault("created_at", utc_now())
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO automation_proposals (id, created_at, design_id, requested_by, status, payload) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    proposal["id"],
                    proposal["created_at"],
                    proposal["design_id"],
                    proposal["requested_by"],
                    proposal["status"],
                    json.dumps(proposal, ensure_ascii=False),
                ),
            )

    def get_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload FROM automation_proposals WHERE id = ?", (proposal_id,)
            ).fetchone()
        return json.loads(row["payload"]) if row else None

    def list_proposals(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM automation_proposals ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            {k: p[k] for k in ("id", "created_at", "design_id", "requested_by", "status", "framework", "summary")}
            for p in (json.loads(row["payload"]) for row in rows)
        ]


BUG_INVESTIGATION_SCHEMA = """
CREATE TABLE IF NOT EXISTS bug_investigations (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    repository_path TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL
);
"""


class BugInvestigationStore(AuditStore):
    """Investigações do Bug Investigator, no mesmo banco da auditoria."""

    def __init__(self, db_path: str | Path) -> None:
        super().__init__(db_path)
        with self._connect() as connection:
            connection.executescript(BUG_INVESTIGATION_SCHEMA)

    def save_investigation(self, investigation: dict[str, Any]) -> None:
        investigation.setdefault("created_at", utc_now())
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO bug_investigations (id, created_at, repository_path, requested_by, status, payload) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    investigation["id"],
                    investigation["created_at"],
                    investigation["repository_path"],
                    investigation["requested_by"],
                    investigation["status"],
                    json.dumps(investigation, ensure_ascii=False),
                ),
            )

    def get_investigation(self, investigation_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload FROM bug_investigations WHERE id = ?", (investigation_id,)
            ).fetchone()
        return json.loads(row["payload"]) if row else None

    def list_investigations(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM bug_investigations ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            {k: p.get(k) for k in ("id", "created_at", "repository_path", "requested_by", "status", "citation_check")}
            for p in (json.loads(row["payload"]) for row in rows)
        ]


# Análises de segurança (Fase 7b) ------------------------------------------------------

SECURITY_SCAN_SCHEMA = """
CREATE TABLE IF NOT EXISTS security_scans (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    repository_path TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL
);
"""


class SecurityScanStore(TestDesignStore):
    """Análises do Security Tester; os casos gerados vão para test_designs."""

    def __init__(self, db_path: str | Path) -> None:
        super().__init__(db_path)
        with self._connect() as connection:
            connection.executescript(SECURITY_SCAN_SCHEMA)

    def save_scan(self, scan: dict[str, Any]) -> None:
        scan.setdefault("created_at", utc_now())
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO security_scans (id, created_at, repository_path, requested_by, status, payload) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    scan["id"],
                    scan["created_at"],
                    scan["repository_path"],
                    scan["requested_by"],
                    scan["status"],
                    json.dumps(scan, ensure_ascii=False),
                ),
            )

    def update_scan(self, scan: dict[str, Any]) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE security_scans SET status = ?, payload = ? WHERE id = ?",
                (scan["status"], json.dumps(scan, ensure_ascii=False), scan["id"]),
            )

    def get_scan(self, scan_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload FROM security_scans WHERE id = ?", (scan_id,)
            ).fetchone()
        return json.loads(row["payload"]) if row else None

    def list_scans(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM security_scans ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            {k: p.get(k) for k in ("id", "created_at", "repository_path", "requested_by", "status", "design_id")}
            | {"by_severity": p["summary"]["by_severity"]}
            for p in (json.loads(row["payload"]) for row in rows)
        ]


# Revisões do QA Reviewer (Fase 8) -----------------------------------------------------

REVIEW_SCHEMA = """
CREATE TABLE IF NOT EXISTS reviews (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    target_id TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL
);
"""


class ReviewStore(AuditStore):
    """Revisões do QA Reviewer, no mesmo banco da auditoria."""

    def __init__(self, db_path: str | Path) -> None:
        super().__init__(db_path)
        with self._connect() as connection:
            connection.executescript(REVIEW_SCHEMA)

    def save_review(self, review: dict[str, Any]) -> None:
        review.setdefault("created_at", utc_now())
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO reviews (id, created_at, target_id, requested_by, status, payload) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    review["id"],
                    review["created_at"],
                    review["target_id"],
                    review["requested_by"],
                    review["status"],
                    json.dumps(review, ensure_ascii=False),
                ),
            )

    def get_review(self, review_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute("SELECT payload FROM reviews WHERE id = ?", (review_id,)).fetchone()
        return json.loads(row["payload"]) if row else None

    def list_reviews(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM reviews ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            {k: p.get(k) for k in ("id", "created_at", "target_id", "requested_by", "status", "verdict")}
            | {"by_verdict": p["summary"]["by_verdict"]}
            for p in (json.loads(row["payload"]) for row in rows)
        ]

    def rejected_cases(self, design_id: str) -> dict[str, str]:
        """{case_id: review_id} dos casos rejeitados na revisão mais recente de cada caso do desenho."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM reviews WHERE target_id = ? ORDER BY created_at DESC", (design_id,)
            ).fetchall()
        latest: dict[str, tuple[str, str]] = {}
        for row in rows:
            review = json.loads(row["payload"])
            for item in review["items"]:
                if item.get("case_id"):
                    latest.setdefault(item["case_id"], (review["id"], item["verdict"]))
        return {case_id: rid for case_id, (rid, verdict) in latest.items() if verdict == "rejeitar"}


# Análises do projeto (Project Analyst) -------------------------------------------------

PROJECT_ANALYSIS_SCHEMA = """
CREATE TABLE IF NOT EXISTS project_analyses (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    repository_path TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL
);
"""


class ProjectAnalysisStore(AuditStore):
    """Análises do Project Analyst, no mesmo banco da auditoria."""

    def __init__(self, db_path: str | Path) -> None:
        super().__init__(db_path)
        with self._connect() as connection:
            connection.executescript(PROJECT_ANALYSIS_SCHEMA)

    def save_analysis(self, analysis: dict[str, Any]) -> None:
        analysis.setdefault("created_at", utc_now())
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO project_analyses (id, created_at, repository_path, requested_by, status, payload) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    analysis["id"],
                    analysis["created_at"],
                    analysis["repository_path"],
                    analysis["requested_by"],
                    analysis["status"],
                    json.dumps(analysis, ensure_ascii=False),
                ),
            )

    def update_analysis(self, analysis: dict[str, Any]) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE project_analyses SET status = ?, payload = ? WHERE id = ?",
                (
                    analysis["status"],
                    json.dumps(analysis, ensure_ascii=False),
                    analysis["id"],
                ),
            )

    def get_analysis(self, analysis_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload FROM project_analyses WHERE id = ?", (analysis_id,)
            ).fetchone()
        return json.loads(row["payload"]) if row else None

    def list_analyses(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT payload FROM project_analyses ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            {k: p.get(k) for k in ("id", "created_at", "repository_path", "paths", "requested_by", "status", "summary")}
            for p in (json.loads(row["payload"]) for row in rows)
        ]


JOB_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    requested_by TEXT,
    repository_path TEXT,
    request_id TEXT,
    target_id TEXT,
    progress TEXT NOT NULL DEFAULT '{}',
    result TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_kind ON jobs(kind);
"""

_JSON_JOB_FIELDS = ("progress", "result")
_UPDATABLE_JOB_FIELDS = {
    "status",
    "started_at",
    "finished_at",
    "target_id",
    "progress",
    "result",
    "error",
}


class JobStore(AuditStore):
    """Persistência de jobs assíncronos no mesmo banco SQLite da auditoria."""

    def __init__(self, db_path: str | Path) -> None:
        super().__init__(db_path)
        with self._connect() as connection:
            connection.executescript(JOB_SCHEMA)

    def create_job(
        self,
        *,
        kind: str,
        requested_by: str | None = None,
        repository_path: str | None = None,
        request_id: str | None = None,
        target_id: str | None = None,
        progress: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        job_id = f"JOB-{uuid.uuid4().hex[:12]}"
        now = utc_now()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO jobs (
                    id, created_at, updated_at, kind, status,
                    requested_by, repository_path, request_id, target_id, progress
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    now,
                    now,
                    kind,
                    "queued",
                    requested_by,
                    repository_path,
                    request_id,
                    target_id,
                    json.dumps(progress or {}, ensure_ascii=False),
                ),
            )
        job = self.get_job(job_id)
        assert job is not None
        return job

    def update_job(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        invalid = set(fields) - _UPDATABLE_JOB_FIELDS
        if invalid:
            raise ValueError(f"Campos de job inválidos: {sorted(invalid)}")
        if not fields:
            return self.get_job(job_id)
        updates = dict(fields)
        updates["updated_at"] = utc_now()
        for name in _JSON_JOB_FIELDS:
            if name in updates and updates[name] is not None:
                updates[name] = json.dumps(updates[name], ensure_ascii=False, default=str)
        assignments = ", ".join(f"{name} = :{name}" for name in updates)
        updates["job_id"] = job_id
        with self._connect() as connection:
            connection.execute(f"UPDATE jobs SET {assignments} WHERE id = :job_id", updates)
        return self.get_job(job_id)

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._decode_job(row) if row else None

    def list_jobs(
        self,
        *,
        status: str | None = None,
        kind: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM jobs{where} ORDER BY created_at DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return [self._decode_job(row) for row in rows]

    def recover_orphans(self, reason: str = "servidor reiniciado") -> int:
        now = utc_now()
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE jobs
                SET status = 'failed', finished_at = ?, updated_at = ?, error = ?
                WHERE status IN ('queued', 'running')
                """,
                (now, now, reason),
            )
        return cursor.rowcount

    @staticmethod
    def _decode_job(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        for name in _JSON_JOB_FIELDS:
            raw = data.get(name)
            data[name] = json.loads(raw) if raw is not None else ({} if name == "progress" else None)
        return data
