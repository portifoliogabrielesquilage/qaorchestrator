"""Security Tester: varredura determinística, triagem pelo modelo, casos e relatório."""

import json
import uuid
from datetime import UTC, datetime
from time import perf_counter
from typing import Any

from app.agents.security_tester import security_tester
from app.core.audit import AuditLog
from app.core.llm import LLMError, current_profile, describe_llm, get_llm_provider
from app.repositories.inspector import RepositoryInspector
from app.security.rules import SEVERITIES, SEVERITY_ORDER, code_excerpt, scan_repository
from app.storage.audit_store import SecurityScanStore
from app.test_design.service import CASE_STATUS, coverage
from app.test_design.units import CodeUnit, extract_units

TRIAGE_BATCH = 2
# Achados sem trecho de código para julgar: na validação real o modelo só
# inventava números de versão. A recomendação determinística basta.
UNTRIAGED_RULES = {"unpinned-dependency", "no-authentication"}
PRIORITY_BY_SEVERITY = {"critica": "alta", "alta": "alta", "media": "media", "baixa": "baixa"}


class ScanNotFoundError(LookupError):
    pass


class FindingNotFoundError(LookupError):
    pass


class SecurityTesterUnavailableError(RuntimeError):
    pass


# Casos de teste ----------------------------------------------------------------------------

SQL_PAYLOAD = "' OR '1'='1"
TRAVERSAL_PAYLOAD = "../../../../etc/passwd"
HOSTILE_ORIGIN = "https://origem-nao-autorizada.example"


def _parameter(finding: dict[str, Any], unit: CodeUnit, key: str) -> str:
    candidates = (finding.get("detail") or {}).get(key) or []
    signature = unit.signature
    for name in candidates:
        if name in signature:
            return name
    return candidates[0] if candidates else "parâmetro de entrada"


def case_template(finding: dict[str, Any], unit: CodeUnit) -> dict[str, Any] | None:
    """Caso de teste de segurança a partir de modelo fixo (não depende do modelo de linguagem)."""
    route = unit.route or unit.symbol
    rule = finding["rule"]
    base = {
        "unit_id": unit.id,
        "type": "seguranca",
        "priority": PRIORITY_BY_SEVERITY[finding["severity"]],
        "security_finding_id": finding["id"],
        "rule": rule,
        "status": CASE_STATUS,
    }
    if rule == "sql-injection":
        param = _parameter(finding, unit, "variables")
        return {**base,
                "title": f"Rejeitar injeção de SQL em {param}",
                "preconditions": ["Banco de teste com ao menos dois registros"],
                "steps": [f"Enviar {route} com {param} = \"{SQL_PAYLOAD}\"", "Ler status e corpo da resposta"],
                "test_data": [f"{param} = \"{SQL_PAYLOAD}\""],
                "expected_result": "Sem erro 500 e sem registros extras: a entrada é tratada como texto (resultado vazio ou status 4xx)."}
    if rule == "path-traversal":
        param = _parameter(finding, unit, "parameters")
        return {**base,
                "title": f"Bloquear '../' em {param}",
                "preconditions": [],
                "steps": [f"Enviar {route} com {param} = \"{TRAVERSAL_PAYLOAD}\"", "Ler status e corpo da resposta"],
                "test_data": [f"{param} = \"{TRAVERSAL_PAYLOAD}\""],
                "expected_result": "Status 400 ou 404; o conteúdo de arquivos fora da pasta permitida nunca aparece na resposta."}
    if rule == "route-without-auth":
        return {**base,
                "title": "Recusar requisição sem credenciais",
                "preconditions": [],
                "steps": [f"Enviar {route} sem cabeçalho Authorization, cookie ou chave de API"],
                "test_data": [],
                "expected_result": "Status 401 ou 403 e nenhuma alteração de dados."}
    if rule == "upload-without-size-limit":
        param = _parameter(finding, unit, "parameters")
        return {**base,
                "title": f"Recusar arquivo grande demais em {param}",
                "preconditions": [],
                "steps": [f"Enviar {route} com um arquivo de 11 MB em memória no campo {param}"],
                "test_data": ["arquivo de 11 MB gerado no teste (b'0' * 11 * 1024 * 1024)"],
                "expected_result": "Requisição recusada com 413 ou 400, sem processar o conteúdo."}
    if rule == "cors-wildcard":
        return {**base,
                "title": "Não liberar CORS para origem desconhecida",
                "preconditions": [],
                "steps": [f"Enviar {route} com cabeçalho Origin: {HOSTILE_ORIGIN}"],
                "test_data": [f"Origin: {HOSTILE_ORIGIN}"],
                "expected_result": "Access-Control-Allow-Origin ausente na resposta, sem '*' e sem ecoar a origem enviada."}
    return None


def build_security_design(
    inspector: RepositoryInspector, root: str, scan_id: str, requested_by: str, findings: list[dict[str, Any]]
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Desenho de teste (TD-) no formato do Test Designer, pronto para o Automation Engineer."""
    extraction = extract_units(inspector, root, max_units=10_000)
    routes = [u for u in extraction.units if u.kind == "route"]
    first_route = next((u for u in routes if u.route and u.route.startswith("GET ")), routes[0] if routes else None)

    chosen: dict[str, CodeUnit] = {}
    pairs: list[tuple[dict[str, Any], CodeUnit]] = []
    skipped: list[dict[str, Any]] = []
    for finding in findings:
        if finding["status"] != "open":
            continue
        if finding["rule"] == "cors-wildcard":
            unit = first_route
        else:
            unit = next(
                (u for u in routes if u.file == finding["file"] and u.line_start <= finding["line"] <= u.line_end),
                None,
            )
        if unit is None or case_template(finding, unit) is None:
            skipped.append({"finding_id": finding["id"], "reason": "sem caso automático para esta regra ou fora de rota"})
            continue
        chosen.setdefault(f"{unit.file}:{unit.line_start}", unit)
        pairs.append((finding, unit))
    if not pairs:
        return None, skipped

    units = list(chosen.values())
    for index, unit in enumerate(units, start=1):
        unit.id = f"U-{index:03d}"
    cases = []
    for number, (finding, unit) in enumerate(pairs, start=1):
        case = case_template(finding, unit)
        assert case is not None
        cases.append({"id": f"TC-{number:03d}", **case})
    unit_summary, _ = coverage(units, cases)  # lacunas positivo/negativo/borda não se aplicam aqui
    design = {
        "id": f"TD-{uuid.uuid4().hex[:12]}",
        "repository_path": root,
        "requested_by": requested_by,
        "status": "completed",
        "source": "security-tester",
        "security_scan_id": scan_id,
        "options": {"mode": "security"},
        "source_note": (
            "Casos de segurança gerados de modelos fixos a partir de achados de análise estática; "
            "propostos, não executados."
        ),
        "summary": {
            "files_analyzed": len({u.file for u in units}),
            "units_found": extraction.total_units_found,
            "units_selected": len(units),
            "mode": "security",
            "batches": 0,
            "cases": len(cases),
            "rejected_cases": 0,
            "unsupported_files": extraction.unsupported_files,
            "files_skipped": extraction.files_skipped,
        },
        "units": [u.as_dict() for u in units],
        "cases": cases,
        "coverage": unit_summary,
        "gaps": [],
        "rejected_cases": [],
        "batch_errors": [],
        "batch_warnings": [],
        "generation_calls": [],
        "model": None,
        "duration_seconds": 0.0,
    }
    return design, skipped


# Triagem --------------------------------------------------------------------------------


def parse_triage(raw: str, expected_ids: list[str]) -> dict[str, dict[str, str]]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ValueError(f"resposta do modelo não é JSON válido ({error.msg})") from error
    result: dict[str, dict[str, str]] = {}
    for item in data.get("assessments", []) if isinstance(data, dict) else []:
        if not isinstance(item, dict) or item.get("finding_id") not in expected_ids:
            continue
        if item.get("assessment") not in {"provavel", "possivel_falso_positivo", "incerto"}:
            continue
        result[item["finding_id"]] = {
            "assessment": item["assessment"],
            "explanation": RepositoryInspector.redact_secrets(str(item.get("explanation", "")).strip())[:600],
            "impact": RepositoryInspector.redact_secrets(str(item.get("impact", "")).strip())[:400],
            "fix": RepositoryInspector.redact_secrets(str(item.get("fix", "")).strip())[:600],
        }
    return result


# Relatório e Quality Gate ------------------------------------------------------------------


def severity_counts(findings: list[dict[str, Any]], status: str | None = "open") -> dict[str, int]:
    counts = {s: 0 for s in SEVERITIES}
    for finding in findings:
        if status is None or finding["status"] == status:
            counts[finding["severity"]] += 1
    return counts


def gate_summary(scan: dict[str, Any]) -> dict[str, Any]:
    """Entrada do Quality Gate: só achados abertos (não descartados por humano)."""
    return {
        "scan_id": scan["id"],
        "open_findings": [
            {k: f[k] for k in ("id", "rule", "severity", "file", "line")}
            for f in scan["findings"] if f["status"] == "open"
        ],
        "dismissed": [f["id"] for f in scan["findings"] if f["status"] == "dismissed"],
    }


ASSESSMENT_LABEL = {
    "provavel": "provável",
    "possivel_falso_positivo": "possível falso positivo",
    "incerto": "incerto",
}


def to_markdown(scan: dict[str, Any]) -> str:
    open_counts = severity_counts(scan["findings"])
    lines = [
        f"# Análise de segurança {scan['id']}",
        "",
        f"- **Repositório:** `{scan['repository_path']}`",
        f"- **Gerado em:** {scan['created_at']} por {scan['requested_by']}",
        f"- **Arquivos analisados:** {scan['summary']['files_scanned']} · **Rotas:** {scan['summary']['routes_found']}"
        f" ({scan['summary']['routes_with_auth']} com autenticação)",
        "- **Achados abertos:** " + ", ".join(f"{s} {n}" for s, n in open_counts.items())
        + f" · **Descartados:** {sum(1 for f in scan['findings'] if f['status'] == 'dismissed')}",
        f"- **Casos de teste:** {scan['design_id'] or 'nenhum'}",
        "",
        f"> {scan['source_note']}",
        "",
    ]
    if scan["summary"].get("truncated"):
        lines += ["> Atenção: a lista de achados foi cortada no limite configurado.", ""]
    if scan["triage_errors"]:
        lines += ["## Falhas na triagem", ""]
        lines += [f"- {', '.join(e['finding_ids'])}: {e['error']}" for e in scan["triage_errors"]]
        lines.append("")
    for severity in SEVERITIES:
        group = [f for f in scan["findings"] if f["severity"] == severity]
        if not group:
            continue
        lines += [f"## Severidade {severity}", ""]
        for f in group:
            where = f["route"] or f["symbol"] or ""
            lines.append(f"### {f['id']} · {f['title']}" + (" (descartado)" if f["status"] == "dismissed" else ""))
            lines.append("")
            lines.append(f"- **Local:** `{f['file']}:{f['line']}`" + (f" · `{where}`" if where else ""))
            lines.append(f"- **Regra:** {f['rule']} · {f['cwe'] or ''}")
            lines.append(f"- **Evidência:** `{f['evidence'].replace('`', "'")}`")
            lines.append(f"- **Risco:** {f['description']}")
            lines.append(f"- **Recomendação:** {f['recommendation']}")
            if f.get("triage"):
                t = f["triage"]
                lines.append(f"- **Triagem do modelo ({ASSESSMENT_LABEL[t['assessment']]}):** {t['explanation']}")
                if t["impact"]:
                    lines.append(f"  - Impacto: {t['impact']}")
                if t["fix"]:
                    lines.append(f"  - Correção sugerida: {t['fix']}")
            if f.get("case_id"):
                lines.append(f"- **Caso de teste:** {f['case_id']} em {scan['design_id']}")
            if f["status"] == "dismissed":
                d = f["dismissal"]
                lines.append(f"- **Descartado por** {d['decided_by']} em {d['decided_at']}: {d['reason']}")
            lines.append("")
    if not scan["findings"]:
        lines += ["Nenhum achado pelas regras atuais. Isso não garante ausência de vulnerabilidades.", ""]
    return "\n".join(lines)


class SecurityScanService:
    AGENT = "security-tester"

    def __init__(self, store: SecurityScanStore, inspector: RepositoryInspector, audit: AuditLog) -> None:
        self.store = store
        self.inspector = inspector
        self.audit = audit

    async def create(
        self,
        *,
        repository_path: str,
        requested_by: str,
        paths: list[str] | None,
        triage: bool,
        max_triage: int,
        generate_cases: bool,
        request_id: str,
    ) -> dict[str, Any]:
        started = perf_counter()
        result = scan_repository(self.inspector, repository_path, paths=paths)
        root_path = self.inspector.validate_path(repository_path)
        root = str(root_path)
        scan_id = f"SS-{uuid.uuid4().hex[:12]}"
        findings = [{**f.as_dict(), "status": "open", "triage": None, "case_id": None} for f in result.findings]

        triage_errors: list[dict[str, Any]] = []
        triage_calls: list[dict[str, Any]] = []
        candidates = [f for f in findings if f["rule"] not in UNTRIAGED_RULES]
        to_triage = sorted(candidates, key=lambda f: SEVERITY_ORDER[f["severity"]])[:max_triage] if triage else []
        if to_triage and not await get_llm_provider().health_check():
            raise SecurityTesterUnavailableError("Ollama não está disponível.")
        size = current_profile().batch(TRIAGE_BATCH)
        batches = [to_triage[i:i + size] for i in range(0, len(to_triage), size)]
        while batches:
            batch = [{**f, "excerpt": code_excerpt(root_path, f)} for f in batches.pop(0)]
            ids = [f["id"] for f in batch]
            call_started = perf_counter()
            try:
                assessments = parse_triage(await security_tester.triage(batch), ids)
            except (LLMError, ValueError) as error:
                triage_calls.append({"finding_ids": ids, "status": "error", "error": str(error),
                                     "duration_seconds": round(perf_counter() - call_started, 3)})
                if isinstance(error, ValueError) and len(batch) > 1:
                    # JSON cortado: tenta cada achado sozinho, com resposta menor.
                    batches[:0] = [[f] for f in batch]
                else:
                    triage_errors.append({"finding_ids": ids, "error": str(error)})
                continue
            for finding in findings:
                if finding["id"] in assessments:
                    finding["triage"] = assessments[finding["id"]]
            missing = [i for i in ids if i not in assessments]
            if missing:
                triage_errors.append({"finding_ids": missing, "error": "modelo não avaliou estes achados"})
            triage_calls.append({"finding_ids": ids, "status": "ok" if not missing else "partial",
                                 "duration_seconds": round(perf_counter() - call_started, 3)})

        design_id = None
        cases_skipped: list[dict[str, Any]] = []
        if generate_cases and findings:
            design, cases_skipped = build_security_design(self.inspector, root, scan_id, requested_by, findings)
            if design is not None:
                self.store.save_design(design)
                design_id = design["id"]
                case_by_finding = {c["security_finding_id"]: c["id"] for c in design["cases"]}
                for finding in findings:
                    finding["case_id"] = case_by_finding.get(finding["id"])

        scan = {
            "id": scan_id,
            "repository_path": root,
            "requested_by": requested_by,
            "status": "partial" if triage_errors else "completed",
            "options": {"paths": paths, "triage": triage, "max_triage": max_triage, "generate_cases": generate_cases},
            "source_note": (
                "Achados de análise estática por regras determinísticas; nada foi executado. "
                "A triagem do modelo é opinião e não altera severidade nem Quality Gate."
            ),
            "summary": {
                "files_scanned": len(result.files_scanned),
                "files_skipped": result.files_skipped,
                "routes_found": result.routes_found,
                "routes_with_auth": result.routes_with_auth,
                "findings": len(findings),
                "by_severity": severity_counts(findings, None),
                "triaged": sum(1 for f in findings if f["triage"]),
                "truncated": result.truncated,
                "cases": sum(1 for f in findings if f["case_id"]),
            },
            "findings": findings,
            "design_id": design_id,
            "cases_skipped": cases_skipped,
            "triage_errors": triage_errors,
            "triage_calls": triage_calls,
            "model": get_llm_provider().model if to_triage else None,
            "llm": describe_llm() if to_triage else None,
            "duration_seconds": round(perf_counter() - started, 3),
        }
        self.store.save_scan(scan)
        self.audit.record(
            request_id=request_id,
            operation="security_scan",
            agent=self.AGENT,
            requester=requested_by,
            repository_path=root,
            scan_id=scan_id,
            status=scan["status"],
            findings=len(findings),
            by_severity=scan["summary"]["by_severity"],
            design_id=design_id,
            duration_seconds=scan["duration_seconds"],
        )
        return scan

    def get(self, scan_id: str) -> dict[str, Any]:
        scan = self.store.get_scan(scan_id)
        if scan is None:
            raise ScanNotFoundError(f"Análise de segurança '{scan_id}' não encontrada.")
        return scan

    def dismiss(self, scan_id: str, finding_id: str, decided_by: str, reason: str, request_id: str) -> dict[str, Any]:
        """Descarte humano (falso positivo ou risco aceito); o gate deixa de considerar o achado."""
        scan = self.get(scan_id)
        finding = next((f for f in scan["findings"] if f["id"] == finding_id), None)
        if finding is None:
            raise FindingNotFoundError(f"Achado '{finding_id}' não existe em {scan_id}.")
        if finding["status"] == "dismissed":
            raise ValueError(f"Achado '{finding_id}' já foi descartado.")
        finding["status"] = "dismissed"
        finding["dismissal"] = {
            "decided_by": decided_by,
            "reason": reason,
            "decided_at": datetime.now(UTC).isoformat(),
        }
        self.store.update_scan(scan)
        self.audit.record(
            request_id=request_id,
            operation="security_finding_dismissed",
            agent=self.AGENT,
            requester=decided_by,
            repository_path=scan["repository_path"],
            scan_id=scan_id,
            finding_id=finding_id,
            severity=finding["severity"],
            rule=finding["rule"],
        )
        return scan
