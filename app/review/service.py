"""QA Reviewer (Fase 8): revisão sob demanda do que os outros agentes produziram.

Alvos: propostas de automação (AP-), desenhos de casos (TD-), investigações
(BI-) e análises de segurança (SS-). O veredito parte das regras
determinísticas; o modelo só pode elevar "aprovado" para "ajustar". Nada é
alterado no artefato revisado: correções saem como sugestão (novo diff ou
texto) para o humano decidir.
"""

import ast
import difflib
import json
import re
import uuid
from types import SimpleNamespace
from time import perf_counter
from typing import Any

from app.agents.qa_reviewer import ADHERENCE, CASE_ASSESSMENT, SS_ASSESSMENT, qa_reviewer
from app.automation.codegen import GeneratedCodeError, assemble_file, new_file_diff
from app.automation.service import TestGenerator
from app.core.audit import AuditLog
from app.core.llm import LLMError, current_profile, describe_llm, get_llm_provider
from app.investigation.collector import _enclosing_range
from app.investigation.service import CODE_CITATION, check_citations, split_sections
from app.repositories.inspector import RepositoryInspector
from app.review.cases import review_case, unit_source
from app.review.generated_tests import VERDICTS, find_function, issue, project_routes, review_test, verdict_for
from app.review.reports import (
    FileCache,
    invented_in_fix,
    leaked,
    pinned_versions,
    project_names,
    redact_finding,
    secret_literals,
    report_lines,
    review_bi_line,
    review_finding,
)
from app.storage.audit_store import AutomationProposalStore, BugInvestigationStore, ReviewStore, SecurityScanStore

MAX_TESTS = 10
MAX_CASES = 20
CASE_FIELDS = ("title", "preconditions", "steps", "test_data", "expected_result")


class ReviewTargetNotFoundError(LookupError):
    pass


class ReviewerUnavailableError(RuntimeError):
    pass


def _json(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError as error:
        raise ValueError(f"resposta do modelo não é JSON válido ({error.msg})") from error


def parse_model_review(raw: str, field: str = "adherence", allowed: list[str] = ADHERENCE) -> dict[str, Any]:
    """Opinião do modelo normalizada em {adherence, issues, explanation}."""
    data = _json(raw)
    if not isinstance(data, dict) or data.get(field) not in allowed:
        raise ValueError(f"resposta do modelo sem '{field}' válido")
    data["adherence"] = data[field]
    issues = [
        RepositoryInspector.redact_secrets(str(i).strip())[:300]
        for i in (data.get("issues") or []) if str(i).strip()
    ][:4]
    return {
        "adherence": data["adherence"],
        "issues": issues,
        "explanation": RepositoryInspector.redact_secrets(str(data.get("explanation", "")).strip())[:600],
    }


def combine_verdict(rule_issues: list[dict[str, str]], model: dict[str, Any] | None) -> tuple[str, str]:
    """(veredito, origem). O modelo só eleva aprovado -> ajustar."""
    verdict = verdict_for(rule_issues)
    if verdict == "aprovado" and model and model["adherence"] in {"parcial", "divergente", "duvidoso", "contradiz_codigo"}:
        return "ajustar", "modelo"
    return verdict, "regras" if rule_issues else ("modelo" if model else "regras")


def verdict_counts(items: list[dict[str, Any]]) -> dict[str, int]:
    return {v: sum(1 for i in items if i["verdict"] == v) for v in VERDICTS}


class ReviewService:
    AGENT = "qa-reviewer"

    def __init__(
        self,
        store: ReviewStore,
        artifacts: AutomationProposalStore,
        inspector: RepositoryInspector,
        audit: AuditLog,
        investigations: BugInvestigationStore | None = None,
        scans: SecurityScanStore | None = None,
    ) -> None:
        self.store = store
        self.artifacts = artifacts
        self.investigations = investigations
        self.scans = scans
        self.inspector = inspector
        self.audit = audit

    async def create(
        self, *, target_id: str, requested_by: str, use_model: bool, suggest_fixes: bool, request_id: str
    ) -> dict[str, Any]:
        started = perf_counter()
        kind = target_id.split("-", 1)[0]
        handlers = {
            "AP": self._review_proposal, "TD": self._review_design,
            "BI": self._review_investigation, "SS": self._review_scan,
        }
        if kind not in handlers:
            raise ValueError(f"Tipo de alvo não suportado: '{kind}'. Use AP-, TD-, BI- ou SS-.")
        if use_model and not await get_llm_provider().health_check():
            raise ReviewerUnavailableError("Ollama não está disponível.")
        review_id = f"RV-{uuid.uuid4().hex[:12]}"
        review = await handlers[kind](review_id, target_id, use_model, suggest_fixes and use_model)
        review.update({
            "id": review_id,
            "target_id": target_id,
            "target_kind": kind,
            "requested_by": requested_by,
            "options": {"use_model": use_model, "suggest_fixes": suggest_fixes},
            "model": get_llm_provider().model if use_model else None,
            "llm": describe_llm() if use_model else None,
            "duration_seconds": round(perf_counter() - started, 3),
        })
        review["summary"]["by_verdict"] = verdict_counts(review["items"])
        review["verdict"] = max(
            (i["verdict"] for i in review["items"]), key=VERDICTS.index, default="aprovado"
        )
        self.store.save_review(review)
        self.audit.record(
            request_id=request_id,
            operation="qa_review",
            agent=self.AGENT,
            requester=requested_by,
            repository_path=review["repository_path"],
            review_id=review_id,
            target_id=target_id,
            status=review["status"],
            verdict=review["verdict"],
            by_verdict=review["summary"]["by_verdict"],
            duration_seconds=review["duration_seconds"],
        )
        return review

    # Propostas de automação ------------------------------------------------------------

    async def _review_proposal(
        self, review_id: str, proposal_id: str, use_model: bool, suggest_fixes: bool
    ) -> dict[str, Any]:
        proposal = self.artifacts.get_proposal(proposal_id)
        if proposal is None:
            raise ReviewTargetNotFoundError(f"Proposta '{proposal_id}' não encontrada.")
        design = self.artifacts.get_design(proposal["design_id"])
        if design is None:
            raise ReviewTargetNotFoundError(f"Desenho '{proposal['design_id']}' da proposta não encontrado.")
        if len(proposal["tests"]) > MAX_TESTS:
            raise ValueError(f"Máximo de {MAX_TESTS} testes por revisão.")
        generator = TestGenerator(self.inspector, proposal["repository_path"])
        cases = {c["id"]: c for c in design["cases"]}
        units = {u["id"]: u for u in design["units"]}
        source = next((f["content"] for f in proposal["files"] if "/test_" in f["path"]), "")
        framework = proposal["framework"]
        routes = project_routes(generator.root, generator.python_files)

        items: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        corrected = []
        for test in proposal["tests"]:
            case = cases[test["case_id"]]
            unit = generator.resolve_unit(units[case["unit_id"]])
            function = find_function(source, test["function"])
            if function is None:
                items.append({"case_id": case["id"], "function": test["function"], "verdict": "rejeitar",
                              "verdict_source": "regras", "model": None, "suggestion": None,
                              "issues": [issue("missing-function", "rejeitar", "Função não encontrada no arquivo da proposta.")]})
                continue
            code = ast.unparse(function)
            rule_issues = review_test(function, case, unit, routes)
            rule_issues += [issue("generation-warning", "ajustar", w) for w in test.get("warnings", [])]

            model = None
            if use_model:
                try:
                    model = parse_model_review(await qa_reviewer.review_test(
                        case=case, unit=unit, test_code=code, rule_issues=[i["message"] for i in rule_issues],
                    ))
                except (LLMError, ValueError) as error:
                    errors.append({"item": case["id"], "stage": "revisão", "error": str(error)})
            verdict, source_of_verdict = combine_verdict(rule_issues, model)
            item = {
                "case_id": case["id"], "function": test["function"], "verdict": verdict,
                "verdict_source": source_of_verdict, "issues": rule_issues, "model": model, "suggestion": None,
            }
            if suggest_fixes and rule_issues:
                item["suggestion"], fixed = await self._suggest_test_fix(
                    generator, case, unit, framework, code, rule_issues, model, errors, routes
                )
                if fixed is not None:
                    corrected.append(fixed)
            elif suggest_fixes and verdict != "aprovado":
                # Validação real: correções de problemas apontados só pelo modelo
                # inventavam comportamento e não havia como medir a melhora.
                item["suggestion"] = {
                    "status": "não gerada",
                    "reason": "problema apontado só pelo modelo; sem regra para verificar uma correção",
                    "code": None, "issues_after": [],
                }
            items.append(item)

        files, diff = [], ""
        if corrected:
            target = f"tests/generated/test_{review_id.lower().replace('-', '_')}.py"
            if (generator.root / target).exists():
                raise ValueError(f"O arquivo {target} já existe no repositório.")
            content = assemble_file(review_id, proposal["design_id"], framework, corrected, proposal.get("base_url"))
            content = content.replace(
                "Testes gerados pelo Automation Engineer", "Testes corrigidos por sugestão do QA Reviewer", 1
            )
            files.append({"path": target, "content": content})
            diff = new_file_diff(target, content)
        return {
            "repository_path": str(generator.root),
            "status": "partial" if errors else "completed",
            "source_note": (
                "Revisão estática e opinião do modelo; nada foi executado nem alterado. "
                "As correções são novas versões dos testes para o humano revisar; "
                "substituem as funções originais de mesmo caso."
            ),
            "summary": {
                "items": len(items),
                "suggestions_accepted": len(corrected),
                "suggestions_discarded": sum(
                    1 for i in items if i["suggestion"] and i["suggestion"]["status"] == "descartada"
                ),
            },
            "items": items,
            "errors": errors,
            "files": files,
            "diff": diff,
        }

    async def _suggest_test_fix(
        self,
        generator: TestGenerator,
        case: dict[str, Any],
        unit: dict[str, Any],
        framework: str,
        code: str,
        rule_issues: list[dict[str, str]],
        model: dict[str, Any] | None,
        errors: list[dict[str, Any]],
        routes: list | None = None,
    ) -> tuple[dict[str, Any], Any]:
        """Pede ao Automation Engineer uma nova versão e a aceita só se melhorar pelas regras."""
        feedback = [i["message"] for i in rule_issues] + (model["issues"] if model else [])
        try:
            raw = await generator.write(case, unit, framework, review_feedback=feedback, previous_code=code)
            fixed = generator.validate(raw, case, unit, framework)
        except (LLMError, GeneratedCodeError) as error:
            errors.append({"item": case["id"], "stage": "correção", "error": str(error)})
            return {"status": "descartada", "reason": f"correção não passou na validação: {error}",
                    "code": None, "issues_after": []}, None
        new_function = find_function("\n".join([*fixed.imports, fixed.code]), fixed.function_name)
        issues_after = review_test(new_function, case, unit, routes) if new_function else []
        improved = verdict_for(issues_after) != "rejeitar" and len(issues_after) < len(rule_issues)
        return {
            "status": "aceita" if improved else "descartada",
            "reason": None if improved else "a nova versão não reduziu os problemas apontados pelas regras",
            "code": fixed.code,
            "issues_after": issues_after,
        }, (fixed if improved else None)


    # Desenhos de casos ---------------------------------------------------------------------

    async def _review_design(
        self, review_id: str, design_id: str, use_model: bool, suggest_fixes: bool
    ) -> dict[str, Any]:
        design = self.artifacts.get_design(design_id)
        if design is None:
            raise ReviewTargetNotFoundError(f"Desenho '{design_id}' não encontrado.")
        if len(design["cases"]) > MAX_CASES:
            raise ValueError(f"Máximo de {MAX_CASES} casos por revisão; o desenho tem {len(design['cases'])}.")
        generator = TestGenerator(self.inspector, design["repository_path"])
        routes = project_routes(generator.root, generator.python_files)
        units = {u["id"]: u for u in design["units"]}

        items: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        rewritten: dict[str, dict[str, Any]] = {}
        for case in design["cases"]:
            unit = generator.resolve_unit(units[case["unit_id"]])
            unit_code, file_code = unit_source(generator.root, unit)
            rule_issues = review_case(case, unit, unit_code, file_code, routes)
            model = None
            if use_model:
                try:
                    model = parse_model_review(await qa_reviewer.review_case(
                        case=case, unit=unit, unit_code=unit_code, rule_issues=[i["message"] for i in rule_issues],
                    ), field="assessment", allowed=CASE_ASSESSMENT)
                except (LLMError, ValueError) as error:
                    errors.append({"item": case["id"], "stage": "revisão", "error": str(error)})
            verdict, source_of_verdict = combine_verdict(rule_issues, model)
            item = {
                "case_id": case["id"], "title": case["title"], "verdict": verdict,
                "verdict_source": source_of_verdict, "issues": rule_issues, "model": model, "suggestion": None,
            }
            if suggest_fixes and rule_issues:
                item["suggestion"] = await self._suggest_case_fix(
                    case, unit, unit_code, file_code, routes, rule_issues, model, errors
                )
                if item["suggestion"]["status"] == "aceita":
                    rewritten[case["id"]] = item["suggestion"]["case"]
            elif suggest_fixes and verdict != "aprovado":
                item["suggestion"] = {
                    "status": "não gerada",
                    "reason": "problema apontado só pelo modelo; sem regra para verificar uma reescrita",
                    "case": None, "issues_after": [],
                }
            items.append(item)

        corrected_id = None
        removed = [i["case_id"] for i in items if i["verdict"] == "rejeitar" and i["case_id"] not in rewritten]
        if rewritten or removed:
            corrected = self._corrected_design(design, review_id, items, rewritten, removed)
            self.artifacts.save_design(corrected)
            corrected_id = corrected["id"]
        return {
            "repository_path": str(generator.root),
            "status": "partial" if errors else "completed",
            "source_note": (
                "Revisão estática e opinião do modelo; nada foi executado. O desenho original "
                "não foi alterado: as reescritas aceitas estão num novo desenho, para o humano revisar."
            ),
            "summary": {
                "items": len(items),
                "suggestions_accepted": len(rewritten),
                "suggestions_discarded": sum(
                    1 for i in items if i["suggestion"] and i["suggestion"]["status"] == "descartada"
                ),
                "removed_cases": removed,
                "corrected_design_id": corrected_id,
            },
            "items": items,
            "errors": errors,
            "files": [],
            "diff": "",
        }

    async def _suggest_case_fix(
        self,
        case: dict[str, Any],
        unit: dict[str, Any],
        unit_code: str,
        file_code: str,
        routes: list,
        rule_issues: list[dict[str, str]],
        model: dict[str, Any] | None,
        errors: list[dict[str, Any]],
    ) -> dict[str, Any]:
        problems = [i["message"] for i in rule_issues] + (model["issues"] if model else [])
        try:
            data = _json(await qa_reviewer.rewrite_case(case=case, unit=unit, unit_code=unit_code, problems=problems))
            if not isinstance(data, dict) or not str(data.get("title", "")).strip() or not data.get("steps"):
                raise ValueError("reescrita sem título ou passos")
        except (LLMError, ValueError) as error:
            errors.append({"item": case["id"], "stage": "reescrita", "error": str(error)})
            return {"status": "descartada", "reason": f"reescrita inválida: {error}", "case": None, "issues_after": []}
        new_case = {**case}
        for field in CASE_FIELDS:
            value = data.get(field, case.get(field))
            if isinstance(value, list):
                value = [RepositoryInspector.redact_secrets(str(v).strip())[:300] for v in value if str(v).strip()][:5]
            else:
                value = RepositoryInspector.redact_secrets(str(value).strip())[:400]
            new_case[field] = value
        issues_after = review_case(new_case, unit, unit_code, file_code, routes)
        improved = verdict_for(issues_after) != "rejeitar" and len(issues_after) < len(rule_issues)
        return {
            "status": "aceita" if improved else "descartada",
            "reason": None if improved else "a reescrita não reduziu os problemas apontados pelas regras",
            "case": {k: new_case[k] for k in CASE_FIELDS},
            "issues_after": issues_after,
        }

    @staticmethod
    def _corrected_design(
        design: dict[str, Any], review_id: str, items: list[dict[str, Any]],
        rewritten: dict[str, dict[str, Any]], removed: list[str],
    ) -> dict[str, Any]:
        verdicts = {i["case_id"]: i["verdict"] for i in items}
        cases = []
        for case in design["cases"]:
            if case["id"] in removed:
                continue
            new = {**case, **rewritten.get(case["id"], {})}
            new["review"] = {
                "review_id": review_id,
                "verdict": verdicts[case["id"]],
                "rewritten": case["id"] in rewritten,
            }
            cases.append(new)
        corrected = {
            **design,
            "id": f"TD-{uuid.uuid4().hex[:12]}",
            "status": "completed",
            "source": "qa-reviewer",
            "reviewed_from": design["id"],
            "review_id": review_id,
            "source_note": (
                f"Desenho corrigido pela revisão {review_id} a partir de {design['id']}: casos reescritos "
                "pelo modelo e aceitos pelas regras; casos rejeitados sem reescrita foram retirados. "
                "Propostos, não executados."
            ),
            "cases": cases,
            "summary": {**design.get("summary", {}), "cases": len(cases)},
        }
        corrected.pop("created_at", None)
        return corrected


    # Investigações de bug -----------------------------------------------------------------

    async def _review_investigation(
        self, review_id: str, investigation_id: str, use_model: bool, suggest_fixes: bool
    ) -> dict[str, Any]:
        investigation = self.investigations.get_investigation(investigation_id) if self.investigations else None
        if investigation is None:
            raise ReviewTargetNotFoundError(f"Investigação '{investigation_id}' não encontrada.")
        generator = TestGenerator(self.inspector, investigation["repository_path"])
        files = FileCache(generator.root)
        known = project_names(generator.root, generator.python_files + generator.test_files)
        excerpts = investigation["excerpts"]
        code = numbered_excerpts(files, excerpts)
        lines = report_lines(investigation["report"])

        flagged: dict[int, dict[str, Any]] = {}
        for section, index, text in lines:
            rule_issues = review_bi_line(section, text, excerpts, files, known)
            if rule_issues:
                flagged[index] = {"section": section, "text": text, "issues": rule_issues, "model": []}

        errors: list[dict[str, Any]] = []
        overall = None
        if use_model:
            try:
                raw = await qa_reviewer.review_investigation(
                    report=investigation["report"], code=code,
                    rule_issues=[f"{v['text'].strip()[:80]}: {i['message']}" for v in flagged.values() for i in v["issues"]],
                )
                overall, problems = parse_investigation_review(raw)
                problems, unproven = ground_problems(problems, files, excerpts)
                overall["unproven_discarded"] = unproven
                unmapped = []
                for problem in problems:
                    index = match_line(problem["quote"], lines)
                    if index is None:
                        unmapped.append(problem["explanation"])
                        continue
                    section, _, text = next(line for line in lines if line[1] == index)
                    flagged.setdefault(index, {"section": section, "text": text, "issues": [], "model": []})
                    flagged[index]["model"].append(problem)
                overall["issues"] = unmapped[:4]
            except (LLMError, ValueError) as error:
                errors.append({"item": investigation_id, "stage": "revisão", "error": str(error)})

        items: list[dict[str, Any]] = []
        replacements: dict[int, str | None] = {}
        for index in sorted(flagged):
            entry = flagged[index]
            model = None
            if entry["model"]:
                kinds = sorted({p["kind"] for p in entry["model"]})
                model = {
                    "adherence": "contradiz_codigo" if "contradicao" in kinds else "duvidoso",
                    "issues": [p["explanation"] for p in entry["model"]][:4],
                    "explanation": "Modelo: " + ", ".join(kinds).replace("_", " ") + ".",
                }
            verdict, source_of_verdict = combine_verdict(entry["issues"], model)
            item = {
                "title": f"{entry['section']} · linha {index + 1}", "line": index + 1,
                "text": entry["text"].strip(), "verdict": verdict, "verdict_source": source_of_verdict,
                "issues": entry["issues"], "model": model, "suggestion": None,
            }
            if suggest_fixes and entry["issues"]:
                item["suggestion"] = await self._suggest_line_fix(
                    entry, excerpts, files, known, code, errors, investigation_id
                )
                if item["suggestion"]["status"] == "aceita":
                    replacements[index] = item["suggestion"]["text"]
            elif suggest_fixes and verdict != "aprovado":
                item["suggestion"] = {
                    "status": "não gerada",
                    "reason": "problema apontado só pelo modelo; sem regra para verificar uma reescrita",
                    "text": None,
                }
            if verdict == "rejeitar" and index not in replacements:
                replacements[index] = None  # sem conserto aceito: sai do relatório corrigido
            items.append(item)
        if overall is not None:
            verdict, _ = combine_verdict([], overall)
            items.append({
                "title": "Relatório (visão geral)", "verdict": verdict, "verdict_source": "modelo",
                "issues": [], "model": overall, "suggestion": None,
            })

        corrected_id = None
        if replacements:
            corrected = self._corrected_investigation(investigation, review_id, replacements)
            self.investigations.save_investigation(corrected)
            corrected_id = corrected["id"]
        return {
            "repository_path": str(generator.root),
            "status": "partial" if errors else "completed",
            "source_note": (
                "Revisão estática e opinião do modelo; nada foi executado. A investigação original "
                "não foi alterada: linhas corrigidas e retiradas estão numa nova investigação."
            ),
            "summary": {
                "items": len(items),
                "lines_flagged": len(flagged),
                "suggestions_accepted": sum(1 for v in replacements.values() if v is not None),
                "lines_removed": sum(1 for v in replacements.values() if v is None),
                "suggestions_discarded": sum(
                    1 for i in items if i["suggestion"] and i["suggestion"]["status"] == "descartada"
                ),
                "corrected_id": corrected_id,
            },
            "items": items, "errors": errors, "files": [], "diff": "",
        }

    async def _suggest_line_fix(
        self, entry: dict[str, Any], excerpts: list[dict[str, Any]], files: FileCache, known: set[str],
        code: str, errors: list[dict[str, Any]], item_id: str,
    ) -> dict[str, Any]:
        problems = [i["message"] for i in entry["issues"]] + [p["explanation"] for p in entry["model"]]
        try:
            data = _json(await qa_reviewer.rewrite_report_line(
                line=entry["text"], section=entry["section"], code=code, problems=problems,
            ))
            if not isinstance(data, dict) or data.get("action") not in {"reescrever", "remover"}:
                raise ValueError("resposta sem 'action' válida")
        except (LLMError, ValueError) as error:
            errors.append({"item": item_id, "stage": "reescrita", "error": str(error)})
            return {"status": "descartada", "reason": f"reescrita inválida: {error}", "text": None, "issues_after": []}
        if data["action"] == "remover":
            return {"status": "aceita", "reason": "linha sem base no código: removida", "text": None, "issues_after": []}
        text = RepositoryInspector.redact_secrets(str(data.get("text", "")).strip())[:600]
        if not text:
            return {"status": "descartada", "reason": "reescrita vazia", "text": None, "issues_after": []}
        marker = re.match(r"^\s*(-|\d+\.)\s+", entry["text"])
        if marker and not re.match(r"^\s*(-|\d+\.)\s+", text):
            text = f"{marker.group(0).strip()} {text}"
        issues_after = review_bi_line(entry["section"], text, excerpts, files, known)
        improved = verdict_for(issues_after) != "rejeitar" and len(issues_after) < len(entry["issues"])
        return {
            "status": "aceita" if improved else "descartada",
            "reason": None if improved else "a reescrita não reduziu os problemas apontados pelas regras",
            "text": text, "issues_after": issues_after,
        }

    @staticmethod
    def _corrected_investigation(
        investigation: dict[str, Any], review_id: str, replacements: dict[int, str | None]
    ) -> dict[str, Any]:
        lines = investigation["report"].splitlines()
        new_lines = []
        for index, line in enumerate(lines):
            if index not in replacements:
                new_lines.append(line)
            elif replacements[index] is not None:
                new_lines.append(replacements[index])
        report = "\n".join(new_lines)
        context = SimpleNamespace(
            excerpts=[SimpleNamespace(**e) for e in investigation["excerpts"]],
            commits=investigation.get("commits") or [],
        )
        corrected = {
            **investigation,
            "id": f"BI-{uuid.uuid4().hex[:12]}",
            "source": "qa-reviewer",
            "reviewed_from": investigation["id"],
            "review_id": review_id,
            "source_note": (
                f"Investigação corrigida pela revisão {review_id} a partir de {investigation['id']}: "
                "linhas reescritas pelo modelo e aceitas pelas regras; linhas rejeitadas sem conserto "
                "foram retiradas. " + investigation.get("source_note", "")
            ).strip(),
            "report": report,
            "sections": split_sections(report),
            "citation_check": check_citations(report, context),
        }
        corrected.pop("created_at", None)
        return corrected

    # Análises de segurança ----------------------------------------------------------------

    async def _review_scan(
        self, review_id: str, scan_id: str, use_model: bool, suggest_fixes: bool
    ) -> dict[str, Any]:
        scan = self.scans.get_scan(scan_id) if self.scans else None
        if scan is None:
            raise ReviewTargetNotFoundError(f"Análise de segurança '{scan_id}' não encontrada.")
        generator = TestGenerator(self.inspector, scan["repository_path"])
        files = FileCache(generator.root)
        known = project_names(generator.root, generator.python_files + generator.test_files)
        pins = pinned_versions(generator.root)

        items: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        changed: dict[str, dict[str, Any]] = {}
        for finding in scan["findings"]:
            rule_issues = review_finding(finding, files, known, pins)
            triage = finding.get("triage")
            if not triage and not rule_issues:
                continue
            code = numbered_lines(files, finding.get("file") or "", finding.get("line") or 1)
            model = None
            if use_model and triage:
                try:
                    model = scrub(parse_finding_review(await qa_reviewer.review_finding(
                        finding=redact_finding(finding, files), code=code, rule_issues=[i["message"] for i in rule_issues],
                    ), finding, files), secret_literals(finding, files))
                except (LLMError, ValueError) as error:
                    errors.append({"item": finding["id"], "stage": "revisão", "error": str(error)})
            verdict, source_of_verdict = combine_verdict(rule_issues, model)
            item = {
                "title": f"{finding['id']} · {finding['rule']}", "finding_id": finding["id"],
                "verdict": verdict, "verdict_source": source_of_verdict,
                "issues": rule_issues, "model": model, "suggestion": None,
            }
            new = finding
            if any(i["rule"] == "secret-leak" for i in rule_issues):
                new = redact_finding(new, files)  # determinístico: não depende do modelo
            if suggest_fixes and any(i["rule"] == "invented-fix" for i in rule_issues):
                new, item["suggestion"] = await self._suggest_scan_fix(new, code, files, known, pins, rule_issues, errors)
            elif new is not finding:
                item["suggestion"] = {"status": "aceita", "reason": "segredo redigido automaticamente", "fix": None}
            elif suggest_fixes and verdict != "aprovado":
                item["suggestion"] = {
                    "status": "não gerada",
                    "reason": "problema apontado só pelo modelo; sem regra para verificar uma reescrita",
                    "fix": None,
                }
            if new is not finding:
                changed[finding["id"]] = new
            items.append(item)

        corrected_id = None
        if changed:
            corrected = self._corrected_scan(scan, review_id, items, changed)
            self.scans.save_scan(corrected)
            corrected_id = corrected["id"]
        return {
            "repository_path": str(generator.root),
            "status": "partial" if errors else "completed",
            "source_note": (
                "Revisão estática e segunda opinião do modelo sobre a triagem; nada foi executado. "
                "A análise original não foi alterada; achados nunca são retirados, só o texto é corrigido."
            ),
            "summary": {
                "items": len(items),
                "suggestions_accepted": len(changed),
                "suggestions_discarded": sum(
                    1 for i in items if i["suggestion"] and i["suggestion"]["status"] == "descartada"
                ),
                "second_opinion_disagrees": [
                    i["finding_id"] for i in items if i["model"] and i["model"]["adherence"] == "divergente"
                ],
                "corrected_id": corrected_id,
            },
            "items": items, "errors": errors, "files": [], "diff": "",
        }

    async def _suggest_scan_fix(
        self, finding: dict[str, Any], code: str, files: FileCache, known: set[str], pins: dict[str, str],
        rule_issues: list[dict[str, str]], errors: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        problems = [i["message"] for i in rule_issues if i["rule"] == "invented-fix"]
        try:
            data = _json(await qa_reviewer.rewrite_fix(finding=finding, code=code, problems=problems))
            fix = RepositoryInspector.redact_secrets(str((data or {}).get("fix", "")).strip())[:800]
            if not fix:
                raise ValueError("correção vazia")
        except (LLMError, ValueError, AttributeError) as error:
            errors.append({"item": finding["id"], "stage": "reescrita", "error": str(error)})
            return finding, {"status": "descartada", "reason": f"reescrita inválida: {error}", "fix": None}
        candidate = {**finding, "triage": {**finding["triage"], "fix": fix}}
        remaining = invented_in_fix(fix, candidate, files, known, pins)
        if remaining or leaked(candidate, files):
            return finding, {
                "status": "descartada", "fix": fix,
                "reason": "a reescrita ainda tem problemas: " + "; ".join(remaining or ["segredo no texto"]),
            }
        return candidate, {"status": "aceita", "reason": None, "fix": fix}

    @staticmethod
    def _corrected_scan(
        scan: dict[str, Any], review_id: str, items: list[dict[str, Any]], changed: dict[str, dict[str, Any]]
    ) -> dict[str, Any]:
        reviewed = {i["finding_id"]: i for i in items}
        findings = []
        for finding in scan["findings"]:
            new = dict(changed.get(finding["id"], finding))
            if finding["id"] in reviewed:
                item = reviewed[finding["id"]]
                new["review"] = {
                    "review_id": review_id,
                    "verdict": item["verdict"],
                    "corrected": finding["id"] in changed,
                    "second_opinion": item["model"]["second_opinion"] if item["model"] else None,
                }
            findings.append(new)
        corrected = {
            **scan,
            "id": f"SS-{uuid.uuid4().hex[:12]}",
            "source": "qa-reviewer",
            "reviewed_from": scan["id"],
            "review_id": review_id,
            "source_note": (
                f"Análise corrigida pela revisão {review_id} a partir de {scan['id']}: segredos redigidos e "
                "correções reescritas aceitas pelas regras. Os achados são os mesmos. "
                + scan.get("source_note", "")
            ).strip(),
            "findings": findings,
        }
        corrected.pop("created_at", None)
        return corrected


MAX_FUNCTION_LINES = 70
MAX_FINDING_CODE_CHARS = 3_200  # tem de caber inteiro no payload do modelo (validação: corte escondia a linha)
URL_SECRET = re.compile(r"(://[^:/\s@]+:)<REDACTED_SECRET>@")


def describe_redactions(text: str) -> str:
    """Troca o marcador genérico por um que diz que o valor EXISTE (o 4B lia
    "<REDACTED_SECRET>" como "não há segredo real"); o valor continua oculto."""
    text = URL_SECRET.sub(r"\1<SEGREDO_REAL_OCULTO: senha em URL>@", text)
    return text.replace("<REDACTED_SECRET>", "<SEGREDO_REAL_OCULTO: valor literal no código>")


def code_range(files: FileCache, relative: str, line: int, context: int = 8) -> tuple[int, int]:
    """Função que contém a linha. Se for grande, a parte dela a partir da linha
    (o achado costuma estar no cabeçalho e a prova no corpo); sem função, ±context."""
    lines = files.lines(relative) or []
    enclosing = _enclosing_range("\n".join(lines), line) if lines else None
    if not enclosing:
        return max(1, line - context), min(len(lines), line + context)
    start, end = enclosing
    profile = current_profile()
    max_function_lines = profile.input(MAX_FUNCTION_LINES)
    if end - start >= max_function_lines:
        start, end = max(start, line - 10), min(end, max(start, line - 10) + max_function_lines - 1)
    # Corta pelas bordas até caber, sempre mantendo a linha do achado.
    while sum(len(l) + 8 for l in lines[start - 1:end]) > profile.input(MAX_FINDING_CODE_CHARS) and end - start > 2 * context:
        if end - line > line - start:
            end -= 1
        else:
            start += 1
    return start, end


def numbered_lines(files: FileCache, relative: str, line: int, context: int = 8) -> str:
    """Função inteira em volta da linha, numerada e redigida: o modelo nunca vê (nem repete) um segredo."""
    lines = files.lines(relative) or []
    start, end = code_range(files, relative, line, context)
    return describe_redactions(RepositoryInspector.redact_secrets(
        "\n".join(f"{n}: {lines[n - 1]}" for n in range(start, min(len(lines), end) + 1))
    ))


def _norm_code(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().strip("`").strip()


def quote_found(files: FileCache, relative: str, line: int, quote: str, tolerance: int = 2) -> bool:
    """O trecho citado pelo modelo existe mesmo no código, perto da linha que ele indicou?"""
    wanted = _norm_code(quote)
    if len(wanted) < 4 or not relative or line < 1:
        return False
    lines = files.lines(relative) or []
    window = lines[max(0, line - 1 - tolerance):line + tolerance]
    redacted = [RepositoryInspector.redact_secrets(l) for l in window]
    described = [describe_redactions(l) for l in redacted]  # o modelo cita o que viu
    return any(wanted in _norm_code(l) for l in window + redacted + described) or wanted in _norm_code(" ".join(window))


def scrub(model: dict[str, Any] | None, literals: list[str]) -> dict[str, Any] | None:
    """Segunda barreira: tira da resposta do modelo os literais de segredo conhecidos."""
    if model is None or not literals:
        return model

    def clean(text: str) -> str:
        for literal in literals:
            text = text.replace(literal, "<REDACTED_SECRET>")
        return text

    return {**model, "explanation": clean(model["explanation"]), "issues": [clean(i) for i in model["issues"]]}


def numbered_excerpts(files: FileCache, excerpts: list[dict[str, Any]]) -> str:
    parts = []
    for e in excerpts:
        lines = files.lines(e["file"]) or []
        body = "\n".join(f"{n}: {lines[n - 1]}" for n in range(e["start"], min(e["end"], len(lines)) + 1))
        parts.append(f"# {e['file']}:{e['start']}-{e['end']}\n{body}")
    return describe_redactions(RepositoryInspector.redact_secrets("\n\n".join(parts)))


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", CODE_CITATION.sub("", text)).strip().lower()


def match_line(quote: str, lines: list[tuple[str, int, str]]) -> int | None:
    """Linha do relatório que contém o trecho citado pelo modelo (exato ou parecido)."""
    wanted = _normalize(quote).strip("-. ")
    if len(wanted) < 8:
        return None
    for _, index, text in lines:
        if wanted in _normalize(text):
            return index
    best = max(lines, key=lambda l: difflib.SequenceMatcher(None, wanted, _normalize(l[2])).ratio(), default=None)
    if best and difflib.SequenceMatcher(None, wanted, _normalize(best[2])).ratio() >= 0.6:
        return best[1]
    return None


def parse_investigation_review(raw: str) -> tuple[dict[str, Any], list[dict[str, str]]]:
    review = parse_model_review(raw, field="assessment", allowed=CASE_ASSESSMENT)
    data = _json(raw)
    problems = []
    for p in (data.get("problems") or [])[:5]:
        if isinstance(p, dict) and str(p.get("quote", "")).strip():
            problems.append({
                "quote": str(p["quote"])[:200],
                "kind": p.get("kind") if p.get("kind") in {"contradicao", "correcao_inventada", "sem_base"} else "sem_base",
                "explanation": RepositoryInspector.redact_secrets(str(p.get("explanation", "")).strip())[:300],
                "code_file": str(p.get("code_file") or "").strip(),
                "code_line": p.get("code_line") if isinstance(p.get("code_line"), int) else 0,
                "code_quote": str(p.get("code_quote") or "")[:200],
            })
    review["issues"] = []
    return review, problems


def ground_problems(
    problems: list[dict[str, Any]], files: FileCache, excerpts: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], int]:
    """Mantém contradição/correção inventada só com trecho que existe no código lido."""
    kept, unproven = [], 0
    for problem in problems:
        if problem["kind"] == "sem_base":
            kept.append(problem)
            continue
        candidates = [problem["code_file"]] if problem["code_file"] else []
        candidates += [e["file"] for e in excerpts if e["file"] not in candidates]
        line = problem["code_line"]
        proven = any(
            quote_found(files, f, line, problem["code_quote"])
            and any(e["file"] == f and e["start"] - 2 <= line <= e["end"] + 2 for e in excerpts)
            for f in candidates
        )
        if proven:
            kept.append(problem)
        else:
            unproven += 1
    return kept, unproven


def parse_finding_review(raw: str, finding: dict[str, Any], files: FileCache | None = None) -> dict[str, Any]:
    review = parse_model_review(raw, field="assessment", allowed=SS_ASSESSMENT)
    data = _json(raw)
    fix_valid = data.get("fix_valid") if data.get("fix_valid") in {"sim", "nao", "incerto"} else "incerto"
    triage = finding.get("triage") or {}
    doubted = triage.get("assessment") in {"possivel_falso_positivo", "incerto"} or finding.get("status") == "dismissed"
    # Só a direção perigosa eleva o veredito: achado posto em dúvida que a segunda opinião
    # considera real. Na validação, fix_valid e "falso positivo" do 4B erraram 3 de 5 vezes.
    disagrees = doubted and review["adherence"] == "provavel"
    proven = None
    if disagrees and files is not None:
        # "É real" só conta com a linha vulnerável citada literalmente.
        line = data.get("evidence_line") if isinstance(data.get("evidence_line"), int) else 0
        proven = quote_found(files, finding.get("file") or "", line, str(data.get("evidence_quote") or ""))
        disagrees = proven
    return {
        "adherence": "divergente" if disagrees else "aderente",
        "evidence_proven": proven,
        "second_opinion": review["adherence"],
        "fix_valid": fix_valid,
        "issues": review["issues"][:3],
        "explanation": review["explanation"],
    }


# Relatório ------------------------------------------------------------------------------

VERDICT_LABEL = {"aprovado": "✅ aprovado", "ajustar": "⚠️ ajustar", "rejeitar": "❌ rejeitar"}


def to_markdown(review: dict[str, Any]) -> str:
    counts = review["summary"]["by_verdict"]
    lines = [
        f"# Revisão {review['id']} de {review['target_id']}",
        "",
        f"- **Repositório:** `{review['repository_path']}`",
        f"- **Gerado em:** {review['created_at']} por {review['requested_by']}",
        f"- **Veredito geral:** {VERDICT_LABEL[review['verdict']]}"
        f" · aprovados {counts['aprovado']}, ajustar {counts['ajustar']}, rejeitar {counts['rejeitar']}",
        f"- **Correções aceitas:** {review['summary'].get('suggestions_accepted', 0)}"
        + (" (diff em GET /reviews/{id}/diff)".replace("{id}", review["id"]) if review.get("diff") else "")
        + (f" · desenho corrigido: {review['summary']['corrected_design_id']}"
           if review["summary"].get("corrected_design_id") else "")
        + (f" · versão corrigida: {review['summary']['corrected_id']}"
           if review["summary"].get("corrected_id") else ""),
        "",
        f"> {review['source_note']}",
        "",
    ]
    if review["errors"]:
        lines += ["## Falhas", ""] + [f"- {e['item']} ({e['stage']}): {e['error']}" for e in review["errors"]] + [""]
    for item in review["items"]:
        title = item.get("case_id") or item.get("title") or "item"
        lines += [f"## {title} · {VERDICT_LABEL[item['verdict']]} (por {item['verdict_source']})", ""]
        if item.get("function"):
            lines.append(f"Função: `{item['function']}`")
            lines.append("")
        if item.get("text"):
            lines += [f"> {item['text']}", ""]
        for found in item["issues"]:
            lines.append(f"- **{found['severity']}** `{found['rule']}`: {found['message']}")
        if item.get("model"):
            m = item["model"]
            label = m["adherence"]
            if m.get("second_opinion"):
                label = f"segunda opinião: {m['second_opinion']}; correção válida: {m['fix_valid']}"
                if m.get("evidence_proven") is False:
                    label += "; sem prova no código, não elevou o veredito"
            if m.get("unproven_discarded"):
                label += f"; {m['unproven_discarded']} apontamento(s) sem prova descartado(s)"
            lines.append(f"- **Modelo ({label}):** {m['explanation']}")
            lines += [f"  - {text}" for text in m["issues"]]
        suggestion = item.get("suggestion")
        if suggestion:
            lines.append(f"- **Correção sugerida:** {suggestion['status']}"
                         + (f" ({suggestion['reason']})" if suggestion.get("reason") else ""))
            if suggestion.get("code"):
                lines += ["", "```python", suggestion["code"], "```"]
            if "text" in suggestion and suggestion["status"] == "aceita":
                lines.append(f"  - Nova linha: {suggestion['text']}" if suggestion["text"] else "  - Remover a linha")
            if suggestion.get("fix"):
                lines.append(f"  - Correção: {suggestion['fix']}")
            if suggestion.get("case"):
                rewritten = suggestion["case"]
                lines.append(f"  - Título: {rewritten['title']}")
                if rewritten["preconditions"]:
                    lines.append(f"  - Pré-condições: {'; '.join(rewritten['preconditions'])}")
                lines.append(f"  - Passos: {' → '.join(rewritten['steps'])}")
                lines.append(f"  - Esperado: {rewritten['expected_result']}")
        lines.append("")
    return "\n".join(lines)
