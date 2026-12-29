"""Geração, validação determinística e persistência de desenhos de teste."""

import json
import uuid
from time import perf_counter
from typing import Any

from app.agents.case_designer import CASE_TYPES, PRIORITIES, case_designer
from app.core.audit import AuditLog
from app.core.llm import LLMError, current_profile, describe_llm, get_llm_provider
from app.repositories.inspector import RepositoryInspector
from app.storage.audit_store import TestDesignStore
from app.test_design.units import CodeUnit, ExtractionResult, batch_units, discover_units_with_model, extract_units

CASE_STATUS = "proposto, não executado"


def _limit_extraction(extraction: ExtractionResult, max_units: int) -> ExtractionResult:
    units = extraction.units[:max_units]
    for index, unit in enumerate(units, start=1):
        unit.id = f"U-{index:03d}"
    return ExtractionResult(
        units=units,
        total_units_found=extraction.total_units_found,
        files_analyzed=extraction.files_analyzed,
        files_skipped=extraction.files_skipped,
        unsupported_files=extraction.unsupported_files,
    )


class DesignerUnavailableError(RuntimeError):
    pass


class BatchParseError(ValueError):
    pass


def _clean_list(value: Any) -> list[str] | None:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return None
    return [v.strip() for v in value if v.strip()]


def parse_model_output(raw: str) -> tuple[list[Any], bool]:
    """Lê a lista 'cases'. Se o JSON vier cortado, recupera os casos completos.

    Retorna (itens, truncado?).
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as error:
        items = _salvage_cases(raw)
        if not items:
            raise BatchParseError(
                f"JSON inválido ({error.msg}) e nenhum caso completo recuperável; "
                "resposta possivelmente truncada."
            ) from error
        return items, True
    items = data.get("cases") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise BatchParseError("Resposta sem a lista 'cases'.")
    return items, False


def _salvage_cases(raw: str) -> list[Any]:
    """Extrai os objetos completos da lista 'cases' de um JSON truncado."""
    key = raw.find('"cases"')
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
            return items  # o último objeto está incompleto
        items.append(item)


def validate_cases(
    raw: str,
    units: list[CodeUnit],
    max_cases_per_unit: int,
    expected_type: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Valida a resposta do modelo. Retorna (casos aceitos, rejeitados com motivo)."""
    items, _ = parse_model_output(raw)

    by_id = {u.id: u for u in units}
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    per_unit: dict[str, int] = {}

    for item in items:
        def reject(reason: str) -> None:
            rejected.append({"reason": reason, "case": item})

        if not isinstance(item, dict):
            reject("caso não é um objeto")
            continue
        unit_id = item.get("unit_id")
        if unit_id not in by_id:
            reject(f"unit_id desconhecido: {unit_id!r}")
            continue
        title = item.get("title")
        expected = item.get("expected_result")
        if not isinstance(title, str) or not title.strip():
            reject("título vazio")
            continue
        if not isinstance(expected, str) or not expected.strip():
            reject("resultado esperado vazio")
            continue
        if item.get("type") not in CASE_TYPES:
            reject(f"tipo inválido: {item.get('type')!r}")
            continue
        if expected_type and item["type"] != expected_type:
            reject(f"tipo diferente do solicitado ({expected_type})")
            continue
        steps = _clean_list(item.get("steps"))
        preconditions = _clean_list(item.get("preconditions"))
        test_data = _clean_list(item.get("test_data"))
        if not steps:
            reject("sem passos")
            continue
        if preconditions is None or test_data is None:
            reject("pré-condições ou dados em formato inválido")
            continue
        key = (unit_id, " ".join(title.casefold().split()))
        if key in seen:
            reject("duplicado")
            continue
        if per_unit.get(unit_id, 0) >= max_cases_per_unit:
            reject("excede o máximo de casos por unidade")
            continue
        seen.add(key)
        per_unit[unit_id] = per_unit.get(unit_id, 0) + 1
        unit = by_id[unit_id]
        accepted.append(
            {
                "unit_id": unit_id,
                "title": title.strip(),
                "type": item["type"],
                "priority": item.get("priority") if item.get("priority") in PRIORITIES else "media",
                "preconditions": preconditions,
                "steps": steps,
                "test_data": test_data,
                "expected_result": expected.strip(),
                "status": CASE_STATUS,
                "trace": {
                    "file": unit.file,
                    "symbol": unit.symbol,
                    "route": unit.route,
                    "line_start": unit.line_start,
                    "line_end": unit.line_end,
                },
            }
        )
    return accepted, rejected


def coverage(units: list[CodeUnit], cases: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Cobertura por unidade e lacunas (sem casos, sem negativo, sem borda)."""
    summary, gaps = [], []
    for unit in units:
        unit_cases = [c for c in cases if c["unit_id"] == unit.id]
        counts = {t: sum(1 for c in unit_cases if c["type"] == t) for t in CASE_TYPES}
        summary.append(
            {
                "unit_id": unit.id,
                "symbol": unit.symbol,
                "route": unit.route,
                "case_ids": [c["id"] for c in unit_cases],
                "by_type": counts,
                "existing_test_references": unit.existing_test_references,
            }
        )
        if not unit_cases:
            gaps.append({"unit_id": unit.id, "gap": "nenhum caso proposto"})
            continue
        for case_type in ("negativo", "borda"):
            if not counts[case_type]:
                gaps.append({"unit_id": unit.id, "gap": f"sem caso {case_type}"})
    return summary, gaps


class TestDesignService:
    __test__ = False
    AGENT = "test-designer"

    def __init__(self, store: TestDesignStore, inspector: RepositoryInspector, audit: AuditLog) -> None:
        self.store = store
        self.inspector = inspector
        self.audit = audit

    async def create(
        self,
        *,
        repository_path: str,
        requested_by: str,
        paths: list[str] | None,
        max_units: int,
        max_cases_per_unit: int,
        include_private: bool,
        generate: bool,
        request_id: str,
        mode: str = "batch",
        max_cases_per_type: int = 2,
        discover_units: bool = True,
    ) -> dict[str, Any]:
        started = perf_counter()
        extraction = extract_units(
            self.inspector, repository_path, paths=paths,
            max_units=max(500, max_units) if discover_units and generate else max_units,
            include_private=include_private,
        )
        root = str(self.inspector.validate_path(repository_path))

        cases: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        batch_errors: list[dict[str, Any]] = []
        batch_warnings: list[dict[str, Any]] = []
        calls_log: list[dict[str, Any]] = []

        # Cada chamada ao modelo: (unidades, tipo de caso ou None para todos).
        # batch: lotes de até 3 unidades, todos os tipos, uma resposta maior.
        # per_type: uma unidade e um tipo por chamada, contexto limpo e resposta curta.
        calls: list[tuple[list[CodeUnit], str | None]] = []
        if generate and mode == "per_type":
            calls = [([unit], case_type) for unit in extraction.units for case_type in CASE_TYPES]
        elif generate:
            profile = current_profile()
            calls = [
                (batch, None)
                for batch in batch_units(
                    extraction.units,
                    max_batch_bytes=profile.input(3_000),
                    max_per_batch=profile.batch(3),
                )
            ]
        call_limit = max_cases_per_type if mode == "per_type" else max_cases_per_unit

        unit_discovery = "deterministic"
        if calls and not await get_llm_provider().health_check():
            raise DesignerUnavailableError("Ollama não está disponível.")

        if calls and discover_units:
            try:
                extraction, unit_discovery = await discover_units_with_model(
                    self.inspector, repository_path, extraction, paths, max_units
                )
                calls = []
                if mode == "per_type":
                    calls = [([unit], case_type) for unit in extraction.units for case_type in CASE_TYPES]
                else:
                    profile = current_profile()
                    calls = [
                        (batch, None)
                        for batch in batch_units(
                            extraction.units,
                            max_batch_bytes=profile.input(3_000),
                            max_per_batch=profile.batch(3),
                        )
                    ]
            except (LLMError, ValueError) as error:
                unit_discovery = f"fallback: {error}"
            if unit_discovery != "modelo-filtrado":
                extraction = _limit_extraction(extraction, max_units)

        for number, (call_units, case_type) in enumerate(calls, start=1):
            unit_ids = [u.id for u in call_units]
            call_started = perf_counter()
            log = {"call": number, "unit_ids": unit_ids, "case_type": case_type}
            try:
                raw = await case_designer.design(call_units, call_limit, case_type)
                _, truncated = parse_model_output(raw)
                accepted, refused = validate_cases(raw, call_units, call_limit, case_type)
            except (LLMError, BatchParseError) as error:
                batch_errors.append({"batch": number, "unit_ids": unit_ids, "case_type": case_type, "error": str(error)})
                calls_log.append({**log, "status": "error", "duration_seconds": round(perf_counter() - call_started, 3)})
                continue
            if truncated:
                batch_warnings.append(
                    {
                        "batch": number,
                        "unit_ids": unit_ids,
                        "case_type": case_type,
                        "warning": (
                            "Resposta do modelo cortada pelo limite de tokens; "
                            f"{len(accepted)} caso(s) completo(s) aproveitado(s), o restante foi perdido."
                        ),
                    }
                )
            calls_log.append(
                {
                    **log,
                    "status": "truncated" if truncated else ("empty" if not accepted else "ok"),
                    "accepted": len(accepted),
                    "rejected": len(refused),
                    "duration_seconds": round(perf_counter() - call_started, 3),
                }
            )
            cases.extend(accepted)
            rejected.extend({**r, "batch": number} for r in refused)

        # Duplicados entre chamadas diferentes (o modo per_type faz várias por unidade).
        unique: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for case in cases:
            key = (case["unit_id"], " ".join(case["title"].casefold().split()))
            if key in seen:
                rejected.append({"reason": "duplicado entre chamadas", "case": case})
                continue
            seen.add(key)
            unique.append(case)
        cases = unique

        order = {u.id: i for i, u in enumerate(extraction.units)}
        cases.sort(key=lambda c: order[c["unit_id"]])
        for index, case in enumerate(cases, start=1):
            case["id"] = f"TC-{index:03d}"
        unit_summary, gaps = coverage(extraction.units, cases)

        if not generate:
            status = "extracted"
        elif calls and len(batch_errors) == len(calls):
            status = "failed"
        elif batch_errors or batch_warnings:
            status = "partial"
        else:
            status = "completed"

        design = {
            "id": f"TD-{uuid.uuid4().hex[:12]}",
            "repository_path": root,
            "requested_by": requested_by,
            "status": status,
            "options": {
                "paths": paths,
                "max_units": max_units,
                "max_cases_per_unit": max_cases_per_unit,
                "include_private": include_private,
                "generate": generate,
                "mode": mode,
                "max_cases_per_type": max_cases_per_type if mode == "per_type" else None,
                "discover_units": discover_units,
            },
            "source_note": (
                "Comportamentos inferidos do código; não são requisitos confirmados. "
                "Casos propostos, não executados."
            ),
            "summary": {
                "files_analyzed": len(extraction.files_analyzed),
                "units_found": extraction.total_units_found,
                "units_selected": len(extraction.units),
                "mode": mode,
                "unit_discovery": unit_discovery,
                "batches": len(calls),
                "cases": len(cases),
                "rejected_cases": len(rejected),
                "unsupported_files": extraction.unsupported_files,
                "files_skipped": extraction.files_skipped,
            },
            "units": [u.as_dict() for u in extraction.units],
            "cases": cases,
            "coverage": unit_summary,
            "gaps": gaps,
            "rejected_cases": rejected,
            "batch_errors": batch_errors,
            "batch_warnings": batch_warnings,
            "generation_calls": calls_log,
            "model": get_llm_provider().model if generate else None,
            "llm": describe_llm() if generate else None,
            "duration_seconds": round(perf_counter() - started, 3),
        }
        self.store.save_design(design)
        self.audit.record(
            request_id=request_id,
            operation="test_design",
            agent=self.AGENT,
            requester=requested_by,
            repository_path=root,
            design_id=design["id"],
            status=status,
            units=len(extraction.units),
            cases=len(cases),
            rejected_cases=len(rejected),
            batch_errors=len(batch_errors),
            duration_seconds=design["duration_seconds"],
        )
        return design
