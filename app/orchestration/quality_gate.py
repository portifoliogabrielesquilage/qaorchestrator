"""Quality Gate determinístico: o veredito não depende do modelo de linguagem.

Precedência: FAIL > INCONCLUSIVE > PASS.

FAIL
  - qualquer evidência da sessão com exit_code != 0 (ou ausente), timed_out ou
    repository_modified, inclusive de verificações opcionais;
  - violação crítica de política: execução recusada na revalidação ou com
    comando divergente do aprovado.
INCONCLUSIVE
  - nenhuma verificação obrigatória planejada;
  - alguma verificação obrigatória sem evidência aprovada (recusada pela
    política, rejeitada, expirada, pendente ou não executada).
PASS
  - todas as verificações obrigatórias (ao menos uma) têm evidência EV-* com
    exit_code == 0, timed_out == false e repository_modified == false.

Segurança (qg-2, só quando a sessão aponta uma análise SS-*):
  - achado aberto de severidade crítica -> FAIL;
  - achado aberto de severidade alta -> INCONCLUSIVE (precisa de revisão humana);
  - análise apontada não encontrada -> INCONCLUSIVE;
  - média e baixa só aparecem no resumo de segurança.
  "Aberto" = não descartado por humano. A triagem do modelo não conta.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

RULES_VERSION = "qg-2"

CRITICAL_POLICY_FAILURES = ("revalidação", "comando divergente")


@dataclass(frozen=True)
class GateInput:
    command: str
    required: bool
    request_id: str | None = None
    request_status: str | None = None
    failure_reason: str | None = None
    evidence: dict[str, Any] | None = None
    policy_error: str | None = None


@dataclass
class GateResult:
    verdict: str
    reasons: list[dict[str, Any]] = field(default_factory=list)
    evaluated_evidence_ids: list[str] = field(default_factory=list)
    required_total: int = 0
    required_passed: int = 0
    rules_version: str = RULES_VERSION
    evaluated_at: str = ""
    security: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "reasons": self.reasons,
            "evaluated_evidence_ids": self.evaluated_evidence_ids,
            "required_total": self.required_total,
            "required_passed": self.required_passed,
            "rules_version": self.rules_version,
            "evaluated_at": self.evaluated_at,
            "security": self.security,
            "deterministic": True,
        }


def _evidence_failures(item: GateInput) -> list[dict[str, Any]]:
    evidence = item.evidence
    assert evidence is not None
    base = {"command": item.command, "request_id": item.request_id, "evidence_id": evidence["id"]}
    failures = []
    if evidence.get("timed_out"):
        failures.append({**base, "rule": "timed_out", "detail": "Execução excedeu o tempo limite."})
    elif evidence.get("exit_code") != 0:
        failures.append(
            {**base, "rule": "exit_code", "detail": f"exit_code = {evidence.get('exit_code')}."}
        )
    if evidence.get("repository_modified"):
        failures.append(
            {
                **base,
                "rule": "repository_modified",
                "detail": "A execução alterou arquivos do repositório.",
                "changes": evidence.get("repository_changes", [])[:10],
            }
        )
    return failures


def _passed(item: GateInput) -> bool:
    return item.evidence is not None and not _evidence_failures(item)


def _security_reasons(security: dict[str, Any] | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any] | None]:
    """(falhas, pendências de revisão, resumo) a partir do resumo da análise de segurança."""
    if security is None:
        return [], [], None
    base = {"command": None, "request_id": None, "evidence_id": None, "scan_id": security["scan_id"]}
    if security.get("missing"):
        review = [{**base, "rule": "security_scan_missing",
                   "detail": f"Análise de segurança {security['scan_id']} não encontrada."}]
        return [], review, {"scan_id": security["scan_id"], "missing": True}
    findings = security["open_findings"]
    counts = {s: sum(1 for f in findings if f["severity"] == s) for s in ("critica", "alta", "media", "baixa")}
    failures = [
        {**base, "rule": "security_critical", "finding_id": f["id"],
         "detail": f"Achado crítico aberto: {f['rule']} em {f['file']}:{f['line']}."}
        for f in findings if f["severity"] == "critica"
    ]
    review = [
        {**base, "rule": "security_review", "finding_id": f["id"],
         "detail": f"Achado de severidade alta aguardando revisão humana: {f['rule']} em {f['file']}:{f['line']}."}
        for f in findings if f["severity"] == "alta"
    ]
    summary = {"scan_id": security["scan_id"], "open_by_severity": counts,
               "dismissed": len(security.get("dismissed", []))}
    return failures, review, summary


class QualityGateEvaluator:
    def evaluate(self, items: list[GateInput], security: dict[str, Any] | None = None) -> GateResult:
        now = datetime.now(UTC).isoformat()
        security_failures, security_review, security_summary = _security_reasons(security)
        evidence_ids = [i.evidence["id"] for i in items if i.evidence]

        failures: list[dict[str, Any]] = []
        for item in items:
            if item.evidence is not None:
                failures.extend(_evidence_failures(item))
            if item.request_status == "failed" and (item.failure_reason or "").startswith(
                CRITICAL_POLICY_FAILURES
            ):
                failures.append(
                    {
                        "rule": "policy_violation",
                        "command": item.command,
                        "request_id": item.request_id,
                        "evidence_id": None,
                        "detail": f"Violação crítica de política: {item.failure_reason}.",
                    }
                )

        required = [i for i in items if i.required]
        passed = [i for i in required if _passed(i)]
        result = GateResult(
            verdict="",
            evaluated_evidence_ids=evidence_ids,
            required_total=len(required),
            required_passed=len(passed),
            evaluated_at=now,
            security=security_summary,
        )
        failures.extend(security_failures)

        if failures:
            result.verdict = "FAIL"
            result.reasons = failures
            return result

        missing = [
            {
                "rule": "missing_evidence",
                "command": i.command,
                "request_id": i.request_id,
                "evidence_id": None,
                "detail": self._missing_detail(i),
            }
            for i in required
            if not _passed(i)
        ]
        if not required:
            result.verdict = "INCONCLUSIVE"
            result.reasons = [
                {
                    "rule": "no_required_verification",
                    "command": None,
                    "request_id": None,
                    "evidence_id": None,
                    "detail": "Nenhuma verificação obrigatória foi planejada.",
                }
            ] + security_review
            return result
        if missing or security_review:
            result.verdict = "INCONCLUSIVE"
            result.reasons = missing + security_review
            return result

        result.verdict = "PASS"
        result.reasons = [
            {
                "rule": "required_passed",
                "command": i.command,
                "request_id": i.request_id,
                "evidence_id": i.evidence["id"],  # type: ignore[index]
                "detail": "exit_code = 0, sem timeout e sem alteração no repositório.",
            }
            for i in passed
        ]
        return result

    @staticmethod
    def _missing_detail(item: GateInput) -> str:
        if item.policy_error:
            return f"Recusada pela política de comandos: {item.policy_error}"
        if item.request_status in {"rejected", "expired", "pending", "approved"}:
            return f"Sem evidência: solicitação '{item.request_status}'."
        if item.request_status == "failed":
            return f"Sem evidência: execução falhou ({item.failure_reason})."
        return "Sem evidência de execução."
