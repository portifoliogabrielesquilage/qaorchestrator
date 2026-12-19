"""Gera propostas de testes automatizados (diff) a partir de casos escolhidos."""

import logging
import uuid
from time import perf_counter
from typing import Any

from app.agents.automation_engineer import automation_engineer
from app.test_design.units import full_route
from app.automation.codegen import (
    GeneratedCodeError,
    ValidatedTest,
    assemble_file,
    class_context,
    declared_dependencies,
    find_fastapi_app,
    module_import_for,
    project_test_context,
    new_file_diff,
    project_packages,
    validate_generated_test,
)
from app.core.audit import AuditLog
from app.core.llm import LLMError, describe_llm, get_llm_provider
from app.repositories.inspector import RepositoryInspector
from app.storage.audit_store import AutomationProposalStore, ReviewStore

logger = logging.getLogger("qa_agent.automation")

MAX_CASES = 10


class DesignNotFoundError(LookupError):
    pass


class EngineerUnavailableError(RuntimeError):
    pass


class TestGenerator:
    """Contexto de geração de um repositório: usado pelo Automation Engineer e pelo QA Reviewer."""

    __test__ = False

    def __init__(self, inspector: RepositoryInspector, repository_path: str) -> None:
        # A allowlist é verificada de novo: o repositório pode ter sido removido dela.
        self.root = inspector.validate_path(repository_path)
        self.local_packages = project_packages(self.root)
        self.packages = self.local_packages | declared_dependencies(self.root)
        inventory = inspector.inspect(str(self.root), max_files=500)
        self.test_files = inventory.test_files
        self.python_files = [
            f.path for f in inventory.files if f.extension == ".py" and f.path not in inventory.test_files
        ]
        self.app_import = find_fastapi_app(self.root, self.python_files)

    def resolve_unit(self, unit: dict[str, Any]) -> dict[str, Any]:
        # Desenhos gerados antes da resolução de prefixos guardam só o caminho do decorador.
        return {**unit, "route": full_route(self.root, self.python_files, unit)}

    async def write(
        self,
        case: dict[str, Any],
        unit: dict[str, Any],
        framework: str,
        review_feedback: list[str] | None = None,
        previous_code: str | None = None,
    ) -> str:
        return await automation_engineer.write_test(
            framework=framework,
            case=case,
            unit=unit,
            module_import=module_import_for(unit),
            app_import=self.app_import if unit["kind"] == "route" else None,
            class_context=class_context(self.root, unit),
            project_tests=project_test_context(self.root, unit, self.test_files),
            review_feedback=review_feedback,
            previous_code=previous_code,
        )

    def validate(self, raw: str, case: dict[str, Any], unit: dict[str, Any], framework: str) -> ValidatedTest:
        return validate_generated_test(
            raw, case, self.packages, framework, root=self.root, local_packages=self.local_packages,
            unit_import=module_import_for(unit),
        )


class AutomationService:
    AGENT = "automation-engineer"

    def __init__(
        self,
        store: AutomationProposalStore,
        inspector: RepositoryInspector,
        audit: AuditLog,
        reviews: ReviewStore | None = None,
    ) -> None:
        self.reviews = reviews
        self.store = store
        self.inspector = inspector
        self.audit = audit

    async def create(
        self,
        *,
        design_id: str,
        case_ids: list[str],
        framework: str,
        base_url: str | None,
        requested_by: str,
        request_id: str,
    ) -> dict[str, Any]:
        started = perf_counter()
        design = self.store.get_design(design_id)
        if design is None:
            raise DesignNotFoundError(f"Desenho '{design_id}' não encontrado.")
        wanted = list(dict.fromkeys(case_ids))
        cases_by_id = {c["id"]: c for c in design["cases"]}
        unknown = [cid for cid in wanted if cid not in cases_by_id]
        if unknown:
            raise ValueError(f"Casos inexistentes no desenho {design_id}: {', '.join(unknown)}.")
        if len(wanted) > MAX_CASES:
            raise ValueError(f"Máximo de {MAX_CASES} casos por proposta.")

        generator = TestGenerator(self.inspector, design["repository_path"])
        root = generator.root
        units = {u["id"]: u for u in design["units"]}

        # Só aviso: a decisão de automatizar um caso rejeitado é do QA.
        rejected_in_review = self.reviews.rejected_cases(design_id) if self.reviews else {}
        review_warnings = [
            f"{cid} foi rejeitado na revisão {rejected_in_review[cid]}; confira o relatório antes de aplicar."
            for cid in wanted if cid in rejected_in_review
        ]
        proposal_id = f"AP-{uuid.uuid4().hex[:12]}"
        tests, rejected, calls = [], [], []
        selected = [cases_by_id[cid] for cid in wanted]
        to_generate = []
        for case in selected:
            unit = units[case["unit_id"]]
            if framework == "playwright" and unit["kind"] != "route":
                rejected.append(
                    {"case_id": case["id"], "reason": "Playwright nesta fase só se aplica a endpoints (rotas)."}
                )
            else:
                to_generate.append((case, unit))

        if to_generate and not await get_llm_provider().health_check():
            raise EngineerUnavailableError("Ollama não está disponível.")

        for case, unit in to_generate:
            unit = generator.resolve_unit(unit)
            call_started = perf_counter()
            raw = ""
            try:
                raw = await generator.write(case, unit, framework)
                test = generator.validate(raw, case, unit, framework)
            except LLMError as error:
                rejected.append({"case_id": case["id"], "reason": str(error)})
                calls.append({"case_id": case["id"], "status": "error",
                              "duration_seconds": round(perf_counter() - call_started, 3)})
                continue
            except GeneratedCodeError as error:
                # Guarda o início da resposta para o humano entender a rejeição.
                rejected.append({"case_id": case["id"], "reason": str(error), "raw_excerpt": raw[:1500]})
                calls.append({"case_id": case["id"], "status": "rejected",
                              "duration_seconds": round(perf_counter() - call_started, 3)})
                continue
            except Exception as error:  # noqa: BLE001
                # Falha inesperada na validação rejeita só este caso, sem
                # descartar os testes já gerados (cada um custa uma chamada ao modelo).
                logger.exception("Erro inesperado ao validar o caso %s", case["id"])
                rejected.append({
                    "case_id": case["id"],
                    "reason": f"erro interno na validação ({type(error).__name__}); caso não aceito",
                    "raw_excerpt": raw[:1500],
                })
                calls.append({"case_id": case["id"], "status": "error",
                              "duration_seconds": round(perf_counter() - call_started, 3)})
                continue
            tests.append(test)
            calls.append({"case_id": case["id"], "status": "ok", "warnings": test.warnings,
                          "duration_seconds": round(perf_counter() - call_started, 3)})

        files: list[dict[str, str]] = []
        diff = ""
        if tests:
            target = f"tests/generated/test_{proposal_id.lower().replace('-', '_')}.py"
            content = assemble_file(proposal_id, design_id, framework, tests, base_url)
            files.append({"path": target, "content": content})
            if (root / target).exists():
                raise ValueError(f"O arquivo {target} já existe no repositório.")
            # tests/ é um pacote neste projeto: a subpasta também precisa de __init__.py.
            # (Um arquivo vazio não gera trecho em diff unificado, daí o comentário.)
            init_path = "tests/generated/__init__.py"
            if (root / "tests" / "__init__.py").exists() and not (root / init_path).exists():
                files.insert(0, {"path": init_path, "content": "# Testes gerados pelo Automation Engineer.\n"})
            diff = "".join(new_file_diff(f["path"], f["content"]) for f in files)

        status = "failed" if not tests else ("partial" if rejected else "completed")
        proposal = {
            "id": proposal_id,
            "design_id": design_id,
            "repository_path": str(root),
            "requested_by": requested_by,
            "status": status,
            "framework": framework,
            "base_url": base_url if framework == "playwright" else None,
            "case_ids": wanted,
            "note": (
                "Proposta: nenhum arquivo foi escrito e nenhum teste foi executado. "
                "Revise o código e aplique com `git apply` na raiz do repositório."
            ),
            "summary": {
                "cases_requested": len(wanted),
                "tests_generated": len(tests),
                "cases_rejected": len(rejected),
                "files": [f["path"] for f in files],
            },
            "tests": [
                {"case_id": t.case_id, "function": t.function_name, "warnings": t.warnings}
                for t in tests
            ],
            "rejected": rejected,
            "review_warnings": review_warnings,
            "generation_calls": calls,
            "files": files,
            "diff": diff,
            "apply_command": "git apply --check proposta.diff && git apply proposta.diff" if diff else None,
            "model": get_llm_provider().model if to_generate else None,
            "llm": describe_llm() if to_generate else None,
            "duration_seconds": round(perf_counter() - started, 3),
        }
        self.store.save_proposal(proposal)
        self.audit.record(
            request_id=request_id,
            operation="automation_proposal",
            agent=self.AGENT,
            requester=requested_by,
            repository_path=str(root),
            proposal_id=proposal_id,
            design_id=design_id,
            case_ids=wanted,
            framework=framework,
            status=status,
            tests=len(tests),
            rejected=len(rejected),
            duration_seconds=proposal["duration_seconds"],
        )
        return proposal
