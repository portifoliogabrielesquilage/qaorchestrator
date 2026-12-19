"""QA Reviewer (Fase 8): revisão sob demanda do que os outros agentes produziram.

Alvos: propostas de automação (AP-), desenhos de casos (TD-), investigações
(BI-) e análises de segurança (SS-). O veredito parte das regras
determinísticas; o modelo só pode elevar "aprovado" para "ajustar". Nada é
alterado no artefato revisado: correções saem como sugestão (novo diff ou
texto) para o humano decidir.
"""

import ast
import json
import uuid
from time import perf_counter
from typing import Any

from app.agents.qa_reviewer import ADHERENCE, CASE_ASSESSMENT, qa_reviewer
from app.automation.codegen import GeneratedCodeError, assemble_file, new_file_diff
from app.automation.service import TestGenerator
from app.core.audit import AuditLog
from app.core.ollama import OllamaError, ollama_client
from app.repositories.inspector import RepositoryInspector
from app.review.cases import review_case, unit_source
from app.review.generated_tests import VERDICTS, find_function, issue, project_routes, review_test, verdict_for
from app.storage.audit_store import AutomationProposalStore, ReviewStore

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
    ) -> None:
        self.store = store
        self.artifacts = artifacts
        self.inspector = inspector
        self.audit = audit

    async def create(
        self, *, target_id: str, requested_by: str, use_model: bool, suggest_fixes: bool, request_id: str
    ) -> dict[str, Any]:
        started = perf_counter()
        kind = target_id.split("-", 1)[0]
        handlers = {"AP": self._review_proposal, "TD": self._review_design}
        if kind not in handlers:
            raise ValueError(f"Tipo de alvo não suportado: '{kind}'. Use AP- ou TD-.")
        if use_model and not await ollama_client.health_check():
            raise ReviewerUnavailableError("Ollama não está disponível.")
        review_id = f"RV-{uuid.uuid4().hex[:12]}"
        review = await handlers[kind](review_id, target_id, use_model, suggest_fixes and use_model)
        review.update({
            "id": review_id,
            "target_id": target_id,
            "target_kind": kind,
            "requested_by": requested_by,
            "options": {"use_model": use_model, "suggest_fixes": suggest_fixes},
            "model": ollama_client.model if use_model else None,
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
                except (OllamaError, ValueError) as error:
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
        except (OllamaError, GeneratedCodeError) as error:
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
                except (OllamaError, ValueError) as error:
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
        except (OllamaError, ValueError) as error:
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
           if review["summary"].get("corrected_design_id") else ""),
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
        for found in item["issues"]:
            lines.append(f"- **{found['severity']}** `{found['rule']}`: {found['message']}")
        if item.get("model"):
            m = item["model"]
            lines.append(f"- **Modelo ({m['adherence']}):** {m['explanation']}")
            lines += [f"  - {text}" for text in m["issues"]]
        suggestion = item.get("suggestion")
        if suggestion:
            lines.append(f"- **Correção sugerida:** {suggestion['status']}"
                         + (f" ({suggestion['reason']})" if suggestion.get("reason") else ""))
            if suggestion.get("code"):
                lines += ["", "```python", suggestion["code"], "```"]
            if suggestion.get("case"):
                rewritten = suggestion["case"]
                lines.append(f"  - Título: {rewritten['title']}")
                if rewritten["preconditions"]:
                    lines.append(f"  - Pré-condições: {'; '.join(rewritten['preconditions'])}")
                lines.append(f"  - Passos: {' → '.join(rewritten['steps'])}")
                lines.append(f"  - Esperado: {rewritten['expected_result']}")
        lines.append("")
    return "\n".join(lines)
