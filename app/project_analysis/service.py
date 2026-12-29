"""Project Analyst: análise do projeto inteiro (ou de um escopo) pelo modelo, com prova conferida."""

import json
import uuid
from collections import Counter
from pathlib import PurePosixPath
from time import perf_counter
from typing import Any

from app.agents.project_analyst import KIND_LABELS, KINDS, project_analyst
from app.core.audit import AuditLog
from app.core.llm import LLMError, current_profile, describe_llm, get_llm_provider
from app.project_analysis.chunking import (
    CATEGORY_ORDER,
    chunk_limits_for,
    Chunk,
    ChunkLimits,
    build_chunks,
    read_project_files,
)
from app.project_analysis.suite_audit import (
    RULE_LABELS,
    audit_findings,
    audit_overview,
    audit_test_suite,
)
from app.project_analysis.synthesis import (
    synthesis_limits_for,
    SynthesisLimits,
    run_synthesis,
)
from app.project_analysis.verification import verify_finding
from app.repositories.inspector import RepositoryInspector
from app.storage.audit_store import ProjectAnalysisStore

MAX_CONSECUTIVE_ERRORS = 3
MAX_INVENTORY_FILES = 20_000
CATEGORY_LABELS = {
    "dependencias": "Dependências",
    "configuracao": "Configuração",
    "readme": "README",
    "codigo": "Código",
    "testes": "Testes",
    "documentacao": "Documentação",
}


class ProjectAnalystUnavailableError(RuntimeError):
    pass


class ProjectAnalysisNotFoundError(LookupError):
    pass


def parse_chunk_response(raw: str) -> tuple[str, list[Any], bool]:
    """Lê summary e findings. Se o JSON vier cortado, aproveita as constatações completas.

    Retorna (resumo, itens, truncado?). Lança ValueError se nada for aproveitável.
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as error:
        items = _salvage_findings(raw)
        if not items:
            raise ValueError(f"JSON inválido ({error.msg}); resposta possivelmente truncada.") from error
        return _salvage_summary(raw), items, True
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        raise ValueError("Resposta sem a lista 'findings'.")
    summary = data.get("summary") if isinstance(data.get("summary"), str) else ""
    return summary, data["findings"], False


def _salvage_findings(raw: str) -> list[Any]:
    key = raw.find('"findings"')
    start = raw.find("[", key) if key != -1 else -1
    if start == -1:
        return []
    decoder = json.JSONDecoder()
    position, items = start + 1, []
    while True:
        while position < len(raw) and raw[position] in " \t\r\n,":
            position += 1
        if position >= len(raw) or raw[position] != "{":
            return items
        try:
            item, position = decoder.raw_decode(raw, position)
        except json.JSONDecodeError:
            return items
        items.append(item)


def _salvage_summary(raw: str) -> str:
    key = raw.find('"summary"')
    if key == -1:
        return ""
    start = raw.find('"', raw.find(":", key) + 1)
    try:
        value, _ = json.JSONDecoder().raw_decode(raw, start)
    except (json.JSONDecodeError, ValueError):
        return ""
    return value if isinstance(value, str) else ""


def select_scope(all_files: list[str], paths: list[str] | None) -> list[str]:
    """Arquivos do projeto dentro do escopo pedido (pastas ou arquivos, relativos à raiz)."""
    if not paths:
        return all_files
    scope: list[str] = []
    for raw in paths:
        cleaned = raw.strip().strip("/")
        if not cleaned or cleaned == ".":
            return all_files
        if ".." in PurePosixPath(cleaned).parts or raw.strip().startswith("/"):
            raise ValueError(f"Caminho inválido em paths: {raw!r}. Use caminhos relativos à raiz do projeto.")
        scope.append(cleaned)
    selected = [f for f in all_files if any(f == p or f.startswith(p + "/") for p in scope)]
    if not selected:
        raise ValueError("Nenhum arquivo do projeto corresponde a 'paths'.")
    return selected


def coverage_report(
    files_by_category: dict[str, list[str]],
    chunks: list[Chunk],
    analyzed: set[int],
    skipped: dict[str, str],
    scope_count: int,
) -> dict[str, Any]:
    """Quanto do projeto o modelo de fato leu. Um arquivo dividido em vários pedaços
    só conta como analisado quando todos os pedaços foram lidos."""
    pieces: dict[str, list[bool]] = {}
    for chunk in chunks:
        for segment in chunk.segments:
            pieces.setdefault(segment.file, []).append(chunk.index in analyzed)
    full = {f for f, done in pieces.items() if all(done)}
    partial = {f for f, done in pieces.items() if any(done) and not all(done)}
    by_category = {}
    for category in CATEGORY_ORDER:
        names = files_by_category.get(category, [])
        if names:
            by_category[category] = {
                "arquivos": len(names),
                "analisados": sum(1 for n in names if n in full),
                "parciais": sum(1 for n in names if n in partial),
            }
    not_analyzed = sorted(f for f, done in pieces.items() if not any(done))
    return {
        "files_in_scope": scope_count,
        "files_analyzable": len(pieces),
        "files_analyzed": len(full),
        "files_partial": sorted(partial),
        "files_not_analyzed": not_analyzed,
        "files_skipped": skipped,
        "chunks_total": len(chunks),
        "chunks_analyzed": len(analyzed),
        "by_category": by_category,
    }


def _render_synthesis_section(synthesis: dict[str, Any]) -> list[str]:
    check = synthesis.get("citation_check") or {}
    lines = [
        "",
        synthesis["report"],
    ]
    if check.get("warnings"):
        lines += ["", "### Conferência da síntese", ""]
        lines += [f"- {warning}" for warning in check["warnings"]]
    return lines


MAX_REPORT_UNCOVERED = 60


def _render_test_audit(test_audit: dict[str, Any] | None) -> list[str]:
    if not test_audit:
        return []
    summary = test_audit["summary"]
    lines = [
        "",
        "## Auditoria da suíte de testes (regras, sem modelo)",
        "",
        test_audit["overview"] + ".",
    ]
    if summary["issues_by_rule"]:
        lines += ["", "| Problema | Testes |", "|---|---|"]
        lines += [f"| {RULE_LABELS.get(rule, rule)} | {count} |" for rule, count in summary["issues_by_rule"].items()]
        lines += ["", "Testes com problema:", ""]
        lines += [
            f"- `{i['file']}:{i['line']}` {i['test']}: {i['message']}" for i in test_audit["issues"][:MAX_REPORT_UNCOVERED]
        ]
    if test_audit["files_without_tests"]:
        lines += ["", "Arquivos com nome de teste sem nenhum teste: "
                  + ", ".join(f"`{f}`" for f in test_audit["files_without_tests"])]
    uncovered = test_audit["units_uncovered"]
    if uncovered:
        routes = [u for u in uncovered if u["route"]]
        others = [u for u in uncovered if not u["route"]]
        ordered = routes + others
        lines += ["", f"Sem nenhuma referência nos testes ({len(routes)} rota(s), {len(others)} função(ões)/método(s)):", ""]
        lines += [f"- {u['route'] or u['symbol']} — `{u['file']}:{u['line']}`" for u in ordered[:MAX_REPORT_UNCOVERED]]
        if len(ordered) > MAX_REPORT_UNCOVERED:
            lines.append(f"- … e mais {len(ordered) - MAX_REPORT_UNCOVERED} (lista completa em `test_audit.units_uncovered`).")
    lines += [
        "",
        "> \"Chamada por teste\" = algum teste faz a requisição à rota; \"mencionada\" = o nome aparece num "
        "arquivo de teste (não prova que é verificada); referência não é cobertura de linhas.",
    ]
    return lines


def render_report(analysis: dict[str, Any]) -> str:
    coverage = analysis["coverage"]
    counts = analysis["summary"]
    synthesis = analysis.get("synthesis")
    lines = [
        f"# Análise do projeto {analysis['id']}",
        "",
        f"> {analysis['source_note']}",
        "",
        f"- Projeto: `{analysis['repository_path']}`" + (f" · escopo: {', '.join(analysis['paths'])}" if analysis["paths"] else ""),
        f"- Modelo: {analysis['llm']['model']} ({analysis['llm']['provider']}) · status: {analysis['status']}",
        f"- Constatações: {counts['findings']} · verificadas: {counts['verified']} · não verificadas: {counts['unverified']}"
        + (f" ({counts['verified_ratio']:.0%} verificadas)" if counts["findings"] else ""),
    ]
    if synthesis:
        lines.append(
            f"- Síntese: modo `{synthesis.get('mode', 'single')}` · {synthesis.get('calls', 1)} chamada(s) · "
            f"citações válidas: {'sim' if (synthesis.get('citation_check') or {}).get('citations_valid') else 'não'}"
        )
        lines.append(f"- Status da síntese: {analysis.get('synthesis_status', 'completed')}")
        lines += _render_synthesis_section(synthesis)
        lines += ["", "---", "", "# Apêndice — Constatações detalhadas"]
    elif analysis.get("synthesis_error"):
        lines += ["", f"> Síntese não gerada: {analysis['synthesis_error']}"]
    lines += [
        "",
        "## Cobertura da leitura",
        "",
        f"Pedaços lidos: {coverage['chunks_analyzed']} de {coverage['chunks_total']} · "
        f"arquivos lidos por inteiro: {coverage['files_analyzed']} de {coverage['files_analyzable']} analisáveis "
        f"({coverage['files_in_scope']} no escopo).",
        "",
        "| Categoria | Arquivos | Lidos | Parciais |",
        "|---|---|---|---|",
    ]
    for category, row in coverage["by_category"].items():
        lines.append(f"| {CATEGORY_LABELS.get(category, category)} | {row['arquivos']} | {row['analisados']} | {row['parciais']} |")
    if coverage["files_not_analyzed"]:
        shown = coverage["files_not_analyzed"][:20]
        rest = len(coverage["files_not_analyzed"]) - len(shown)
        lines += ["", "Não lidos (limite de pedaços): " + ", ".join(f"`{f}`" for f in shown) + (f" e mais {rest}" if rest > 0 else "")]
    inventory = analysis["inventory"]
    lines += [
        "",
        "## Inventário determinístico (sem modelo)",
        "",
        f"Linguagens: {', '.join(inventory['languages']) or 'nenhuma'} · frameworks por nome de arquivo: "
        f"{', '.join(inventory['frameworks']) or 'nenhum'} · lista de arquivos: {inventory['file_listing']}",
    ]
    lines += _render_test_audit(analysis.get("test_audit"))
    verified = [f for f in analysis["findings"] if f["verified"]]
    for kind in KINDS:
        items = [f for f in verified if f["kind"] == kind]
        if items:
            lines += ["", f"## {KIND_LABELS[kind]}", ""]
            lines += [
                f"- {f['statement']} — `{f['file']}:{f['line']}` ({f['id']}"
                + ("; regra" if f.get("source") == "regra" else "") + ")"
                for f in items
            ]
    unverified = [f for f in analysis["findings"] if not f["verified"]]
    if unverified:
        lines += ["", "## Não verificadas (o trecho citado não confere; confira antes de usar)", ""]
        lines += [
            f"- [{f['kind']}] {f['statement']} — `{f['file']}:{f['line']}` ({f['id']}; {f['verification']})"
            for f in unverified
        ]
    if analysis["chunk_summaries"]:
        lines += ["", "## O que cada parte faz (resumo do modelo)", ""]
        lines += [f"- {', '.join(f'`{x}`' for x in s['files'])}: {s['summary']}" for s in analysis["chunk_summaries"] if s["summary"]]
    if analysis["chunk_errors"]:
        lines += ["", "## Pedaços com erro", ""]
        lines += [f"- pedaço {e['chunk']} ({', '.join(e['files'])}): {e['error']}" for e in analysis["chunk_errors"]]
    return "\n".join(lines) + "\n"


class ProjectAnalysisService:
    AGENT = "project-analyst"

    def __init__(
        self,
        store: ProjectAnalysisStore,
        inspector: RepositoryInspector,
        audit: AuditLog,
        limits: ChunkLimits | None = None,
        synthesis_limits: SynthesisLimits | None = None,
    ) -> None:
        self.store = store
        self.inspector = inspector
        self.audit = audit
        # None = segue o perfil do modelo ativo, lido a cada análise.
        self._limits = limits
        self._synthesis_limits = synthesis_limits

    @property
    def limits(self) -> ChunkLimits:
        return self._limits or chunk_limits_for(current_profile())

    @property
    def synthesis_limits(self) -> SynthesisLimits:
        return self._synthesis_limits or synthesis_limits_for(current_profile())

    async def create(
        self,
        *,
        repository_path: str,
        requested_by: str,
        paths: list[str] | None,
        max_chunks: int,
        request_id: str | None,
        synthesize: bool = True,
        audit_tests: bool = True,
        on_progress: Any = None,
    ) -> dict[str, Any]:
        started = perf_counter()
        root = self.inspector.validate_path(repository_path)
        if on_progress:
            on_progress("inventory", message="Inspecionando repositório.")
        inventory = self.inspector.inspect(str(root), max_files=MAX_INVENTORY_FILES)
        scope = select_scope([f.path for f in inventory.files], paths)
        limits = self.limits
        max_findings = current_profile().findings_per_chunk
        files, skipped = read_project_files(root, scope, limits)
        if not files:
            raise ValueError("Nenhum arquivo analisável no escopo (código, testes, documentação ou configuração).")
        chunks = build_chunks(files, limits)
        to_analyze = chunks[:max_chunks]
        if not await get_llm_provider().health_check():
            raise ProjectAnalystUnavailableError("O modelo não está disponível.")

        findings: list[dict[str, Any]] = []
        summaries: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        warnings: list[str] = []
        analyzed: set[int] = set()
        consecutive_errors = 0
        total_chunks = len(to_analyze)
        for pos, chunk in enumerate(to_analyze, start=1):
            if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                warnings.append(
                    f"Análise interrompida após {MAX_CONSECUTIVE_ERRORS} pedaços seguidos com erro; "
                    "os restantes não foram lidos."
                )
                break
            if on_progress:
                on_progress(
                    "chunk",
                    current=pos,
                    total=total_chunks,
                    message=f"Analisando pedaço {pos}/{total_chunks}.",
                )
            try:
                raw = await project_analyst.analyze_chunk(
                    chunk_text=chunk.render(), files=chunk.files, max_findings=max_findings
                )
                summary, items, truncated = parse_chunk_response(raw)
            except (LLMError, ValueError) as error:
                consecutive_errors += 1
                errors.append({"chunk": chunk.index, "files": chunk.files, "error": str(error)[:300]})
                continue
            consecutive_errors = 0
            analyzed.add(chunk.index)
            if truncated:
                warnings.append(f"Pedaço {chunk.index}: resposta cortada; aproveitadas {len(items)} constatações completas.")
            summaries.append({"chunk": chunk.index, "files": chunk.files, "summary": summary.strip()[:600]})
            for item in items[:max_findings]:
                if not isinstance(item, dict) or item.get("kind") not in KINDS:
                    continue
                statement = str(item.get("statement") or "").strip()
                if not statement:
                    continue
                checked = verify_finding({**item, "statement": statement[:400]}, chunk)
                findings.append({
                    "id": f"F-{len(findings) + 1:03d}",
                    "kind": checked["kind"],
                    "statement": checked["statement"],
                    "file": checked.get("file"),
                    "line": checked["line"],
                    "evidence": checked["evidence"][:300],
                    "verified": checked["verified"],
                    "verification": checked["verification"],
                    **({"cited_line": checked["cited_line"]} if "cited_line" in checked else {}),
                    "chunk": chunk.index,
                })

        test_audit: dict[str, Any] | None = None
        if audit_tests:
            if on_progress:
                on_progress("audit_tests", message="Executando auditoria determinística da suíte de testes.")
            # Sem modelo e em segundos: regras sobre os testes existentes e cruzamento com o código.
            try:
                suite = audit_test_suite(self.inspector, str(root), paths)
            except (ValueError, OSError) as error:
                warnings.append(f"Auditoria da suíte de testes não executada: {str(error)[:200]}")
            else:
                test_audit = {**suite.as_dict(), "overview": audit_overview(suite)}
                for item in audit_findings(suite, root):
                    findings.append({"id": f"F-{len(findings) + 1:03d}", **item, "chunk": None})

        files_by_category: dict[str, list[str]] = {}
        for project_file in files:
            files_by_category.setdefault(project_file.category, []).append(project_file.path)
        coverage = coverage_report(files_by_category, chunks, analyzed, skipped, len(scope))
        verified_count = sum(1 for f in findings if f["verified"])
        status = "completed" if not errors and not warnings else ("partial" if analyzed else "failed")
        analysis = {
            "id": f"PA-{uuid.uuid4().hex[:12]}",
            "repository_path": str(root),
            "requested_by": requested_by,
            "paths": paths or [],
            "status": status,
            "synthesis_status": (
                "not_requested" if not synthesize else ("pending" if analyzed else "not_run")
            ),
            "source_note": (
                "Constatações geradas pelo modelo a partir do código lido; cada uma cita arquivo, linha e "
                "trecho, conferidos pelo sistema. Nada foi executado. As não verificadas precisam de "
                "conferência humana."
            ),
            "options": {
                "max_chunks": max_chunks,
                "profile": current_profile().name,
                "max_chunk_chars": limits.max_chunk_chars,
                "max_findings_per_chunk": max_findings,
                "synthesize": synthesize,
                "audit_tests": audit_tests,
                "max_synthesis_input_chars": self.synthesis_limits.max_input_chars,
            },
            "inventory": {
                "languages": inventory.languages,
                "frameworks": inventory.frameworks,
                "file_listing": inventory.file_listing,
                "files": len(inventory.files),
                "test_files": len(inventory.test_files),
            },
            "coverage": coverage,
            "summary": {
                "findings": len(findings),
                "verified": verified_count,
                "unverified": len(findings) - verified_count,
                "verified_ratio": round(verified_count / len(findings), 3) if findings else 0.0,
                "by_kind": dict(Counter(f["kind"] for f in findings if f["verified"])),
                "from_rules": sum(1 for f in findings if f.get("source") == "regra"),
            },
            **({"test_audit": test_audit} if test_audit is not None else {}),
            "findings": findings,
            "chunk_summaries": summaries,
            "chunk_errors": errors,
            "warnings": warnings,
            "model": get_llm_provider().model,
            "llm": describe_llm(),
            "duration_seconds": round(perf_counter() - started, 3),
        }
        if synthesize and analyzed:
            if on_progress:
                on_progress("synthesis", message="Consolidando síntese final.")
            try:
                synthesis = await run_synthesis(analysis, self.synthesis_limits)
            except (LLMError, ValueError) as error:
                analysis["synthesis"] = None
                analysis["synthesis_error"] = str(error)[:300]
                analysis["warnings"].append(f"Síntese não gerada: {analysis['synthesis_error']}")
                analysis["synthesis_status"] = "failed"
            else:
                analysis["synthesis"] = synthesis
                analysis["synthesis_status"] = "completed"
                analysis["duration_seconds"] = round(perf_counter() - started, 3)
        self.store.save_analysis(analysis)
        synthesis_data = analysis.get("synthesis") or {}
        self.audit.record(
            request_id=request_id,
            operation="project_analysis",
            agent=self.AGENT,
            requester=requested_by,
            repository_path=str(root),
            analysis_id=analysis["id"],
            status=analysis["status"],
            chunks_total=coverage["chunks_total"],
            chunks_analyzed=coverage["chunks_analyzed"],
            findings=len(findings),
            verified=verified_count,
            synthesized=bool(synthesis_data),
            synthesis_calls=synthesis_data.get("calls", 0),
            citations_valid=(synthesis_data.get("citation_check") or {}).get("citations_valid"),
            synthesis_status=analysis["synthesis_status"],
            duration_seconds=analysis["duration_seconds"],
        )
        return analysis

    async def resynthesize(
        self,
        *,
        analysis_id: str,
        requested_by: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """Refaz só a síntese de uma análise existente, sem reler o código."""
        analysis = self.store.get_analysis(analysis_id)
        if analysis is None:
            raise ProjectAnalysisNotFoundError("Análise não encontrada.")
        if not await get_llm_provider().health_check():
            raise ProjectAnalystUnavailableError("O modelo não está disponível.")

        synthesis = await run_synthesis(analysis, self.synthesis_limits)
        analysis["synthesis"] = synthesis
        analysis["synthesis_status"] = "completed"
        analysis.pop("synthesis_error", None)
        read_warnings = [w for w in analysis.get("warnings") or [] if not w.startswith("Síntese não gerada:")]
        analysis["warnings"] = read_warnings
        chunk_errors = analysis.get("chunk_errors") or []
        chunks_analyzed = (analysis.get("coverage") or {}).get("chunks_analyzed", 0)
        if not chunk_errors and not read_warnings:
            analysis["status"] = "completed"
        elif chunks_analyzed:
            analysis["status"] = "partial"
        self.store.update_analysis(analysis)
        self.audit.record(
            request_id=request_id,
            operation="project_analysis_synthesis",
            agent=self.AGENT,
            requester=requested_by or analysis.get("requested_by", ""),
            repository_path=analysis["repository_path"],
            analysis_id=analysis["id"],
            status=analysis["status"],
            synthesis_mode=synthesis["mode"],
            synthesis_calls=synthesis["calls"],
            citations_valid=synthesis["citation_check"]["citations_valid"],
            synthesis_status=analysis["synthesis_status"],
            duration_seconds=synthesis["duration_seconds"],
        )
        return analysis
