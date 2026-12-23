"""Auditoria determinística da suíte de testes existente (sem modelo, nada é executado).

Duas partes:
1. Regras do QA Reviewer aplicadas a cada teste já existente no projeto (sem
   verificação, verificação fraca, exceção engolida, espera fixa, cliente
   errado, status divergente do declarado na rota) e regras próprias de suíte
   existente (rota chamada que não existe no projeto, teste pulado, arquivo com
   nome de teste sem nenhum teste).
2. Cruzamento testes × unidades extraídas por AST (Fase 5): rotas chamadas por
   algum teste, unidades só mencionadas e unidades que nenhum teste cita.

O resultado vira constatações já verificadas (a prova é a própria linha do
arquivo, lida pelo sistema) para a síntese usar. Só Python.
"""

import ast
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.automation.codegen import ASSERTION_CALLS, _call_name
from app.repositories.inspector import RepositoryInspector
from app.review.generated_tests import (
    HTTP_METHODS,
    _is_weak,
    _path_text,
    declared_status_mismatches,
    project_routes,
    route_pattern,
)
from app.test_design.units import MAX_SOURCE_FILE_BYTES, extract_units

# Chamadas que contam como verificação em suítes reais (unittest, mocks, helpers).
VERIFYING_PREFIXES = ("assert", "check_", "verify_", "expect", "validate_")
SKIP_MARKERS = {"skip", "skipif", "xfail"}
MAX_EVIDENCE_CHARS = 160
MAX_UNITS = 2_000
MAX_NAMES_PER_FINDING = 6
# Constatações de "unidades sem teste": só os arquivos mais relevantes (rotas primeiro),
# para não afogar a síntese; a lista completa fica em test_audit.units_uncovered.
MAX_UNCOVERED_FILE_FINDINGS = 10

RULE_LABELS = {
    "no-assertion": "teste(s) sem nenhuma verificação",
    "weak-assertion": "teste(s) só com verificações fracas (assert objeto, is not None, isinstance)",
    "swallowed-exception": "teste(s) com try/except que não relança (pode esconder a falha)",
    "sleep": "teste(s) com espera fixa (sleep), lentos e instáveis",
    "async-client-in-sync-with": "teste(s) com httpx.AsyncClient em `with` comum (falha ao rodar)",
    "wrong-framework-client": "teste(s) com app.test_client() (API do Flask) em vez de TestClient",
    "declared-status-mismatch": "teste(s) que esperam status de sucesso diferente do declarado na rota",
    "unknown-route": "teste(s) que chamam rota inexistente no projeto (teste desatualizado ou rota externa)",
    "skipped": "teste(s) pulados ou marcados como falha esperada (skip/skipif/xfail)",
}
RISK_RULES = {
    "no-assertion", "swallowed-exception", "async-client-in-sync-with",
    "wrong-framework-client", "declared-status-mismatch", "unknown-route",
}


@dataclass
class TestIssue:
    rule: str
    file: str
    test: str
    line: int
    message: str


@dataclass
class TestAudit:
    test_files: int = 0
    test_functions: int = 0
    files_without_tests: list[str] = field(default_factory=list)
    files_skipped: dict[str, str] = field(default_factory=dict)
    issues: list[TestIssue] = field(default_factory=list)
    units_total: int = 0
    routes_called: list[dict[str, Any]] = field(default_factory=list)
    units_mentioned: list[dict[str, Any]] = field(default_factory=list)
    units_uncovered: list[dict[str, Any]] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        by_rule: dict[str, int] = defaultdict(int)
        for item in self.issues:
            by_rule[item.rule] += 1
        return {
            "test_files": self.test_files,
            "test_functions": self.test_functions,
            "files_without_tests": len(self.files_without_tests),
            "issues": len(self.issues),
            "issues_by_rule": dict(sorted(by_rule.items())),
            "units_total": self.units_total,
            "routes_called_by_tests": len(self.routes_called),
            "units_only_mentioned": len(self.units_mentioned),
            "units_uncovered": len(self.units_uncovered),
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            "summary": self.summary(),
            "files_without_tests": self.files_without_tests,
            "files_skipped": self.files_skipped,
            "issues": [vars(item) for item in self.issues],
            "routes_called": self.routes_called,
            "units_mentioned": self.units_mentioned,
            "units_uncovered": self.units_uncovered,
        }


def _test_functions(tree: ast.Module) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Funções test_* do módulo e métodos test_* de classes Test*/unittest."""
    found = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            found.append((node.name, node))
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test"):
                    found.append((f"{node.name}.{item.name}", item))
    return found


def _is_verifying_call(node: ast.Call) -> bool:
    name = _call_name(node)
    last = name.rsplit(".", 1)[-1]
    return name in ASSERTION_CALLS or name.endswith(".raises") or last.startswith(VERIFYING_PREFIXES)


def _skip_marker(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for decorator in function.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        name = ast.unparse(target)
        if name.rsplit(".", 1)[-1] in SKIP_MARKERS and ("mark" in name or "unittest" in name):
            return True
    return False


def internal_http_calls(function: ast.FunctionDef | ast.AsyncFunctionDef) -> list[tuple[str, str]]:
    """Chamadas HTTP com caminho relativo; URL absoluta é serviço externo (ex.: mock com respx)."""
    calls = []
    for node in ast.walk(function):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in HTTP_METHODS
            and node.args
        ):
            path = _path_text(node.args[0])
            if path is not None and path.startswith("/"):
                calls.append((node.func.attr.upper(), path.split("?")[0]))
    return calls


def audit_function(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    routes: list[tuple[str, Any, int]],
) -> list[tuple[str, int, str]]:
    """(regra, linha, mensagem) de um teste existente."""
    issues: list[tuple[str, int, str]] = []
    if _skip_marker(function):
        issues.append(("skipped", function.lineno, "Teste pulado ou com falha esperada."))

    asserts = [n for n in ast.walk(function) if isinstance(n, ast.Assert)]
    verifying = [n for n in ast.walk(function) if isinstance(n, ast.Call) and _is_verifying_call(n)]
    if not asserts and not verifying:
        issues.append(("no-assertion", function.lineno, "O teste não tem nenhuma verificação."))
    elif asserts and not verifying and all(_is_weak(a.test) for a in asserts):
        issues.append(("weak-assertion", asserts[0].lineno, "Todas as verificações são fracas."))

    for node in ast.walk(function):
        if isinstance(node, ast.Try) and node.handlers and not any(
            isinstance(n, ast.Raise) for h in node.handlers for n in ast.walk(h)
        ):
            issues.append(("swallowed-exception", node.lineno, "try/except sem relançar."))
            break
    for node in ast.walk(function):
        if isinstance(node, ast.Call) and _call_name(node) in {"time.sleep", "sleep", "asyncio.sleep"}:
            issues.append(("sleep", node.lineno, "Espera fixa (sleep)."))
            break
    for node in ast.walk(function):
        if isinstance(node, ast.With):
            for item in node.items:
                if isinstance(item.context_expr, ast.Call) and _call_name(item.context_expr).endswith("AsyncClient"):
                    issues.append(("async-client-in-sync-with", node.lineno, "httpx.AsyncClient em `with` comum."))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "test_client":
            issues.append(("wrong-framework-client", node.lineno, "app.test_client() é API do Flask."))

    if routes:
        for mismatch in declared_status_mismatches(function, routes):  # type: ignore[arg-type]
            issues.append(("declared-status-mismatch", function.lineno, mismatch["message"]))
        for method, path in dict.fromkeys(internal_http_calls(function)):
            if not any(m == method and p.match(path) for m, p, _ in routes):
                issues.append(("unknown-route", function.lineno, f"{method} {path} não existe entre as rotas do projeto."))
    return list(dict.fromkeys(issues))


def audit_test_suite(
    inspector: RepositoryInspector,
    repository_path: str,
    paths: list[str] | None = None,
) -> TestAudit:
    """Audita todos os testes Python do projeto e cruza com as unidades do escopo."""
    root = inspector.validate_path(repository_path)
    inventory = inspector.inspect(str(root))
    test_files = [f for f in inventory.test_files if f.endswith(".py") and Path(f).name != "conftest.py"]
    source_files = [f.path for f in inventory.files if f.extension == ".py" and f.path not in inventory.test_files]
    routes = project_routes(root, source_files)
    audit = TestAudit(test_files=len(test_files))

    test_calls: list[tuple[str, str]] = []
    for relative in test_files:
        path = root / relative
        try:
            if path.is_symlink() or path.stat().st_size > MAX_SOURCE_FILE_BYTES:
                audit.files_skipped[relative] = "link simbólico ou arquivo grande demais"
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
        except (OSError, UnicodeDecodeError, SyntaxError) as error:
            audit.files_skipped[relative] = f"não foi possível analisar ({type(error).__name__})"
            continue
        functions = _test_functions(tree)
        if not functions:
            audit.files_without_tests.append(relative)
            continue
        audit.test_functions += len(functions)
        for name, function in functions:
            test_calls += internal_http_calls(function)
            for rule, line, message in audit_function(function, routes):
                audit.issues.append(TestIssue(rule=rule, file=relative, test=name, line=line, message=message))

    extraction = extract_units(inspector, str(root), paths=paths, max_units=MAX_UNITS)
    audit.units_total = extraction.total_units_found
    for unit in extraction.units:
        entry = {"kind": unit.kind, "symbol": unit.symbol, "file": unit.file, "line": unit.line_start,
                 "route": unit.route, "tests": unit.existing_test_references}
        if unit.route:
            method, pattern = route_pattern(unit.route)
            if any(m == method and pattern.match(p) for m, p in test_calls):
                audit.routes_called.append(entry)
                continue
        if unit.existing_test_references:
            audit.units_mentioned.append(entry)
        else:
            audit.units_uncovered.append(entry)
    return audit


def _line_text(root: Path, relative: str, line: int) -> str:
    try:
        lines = (root / relative).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return ""
    text = lines[line - 1].strip() if 0 < line <= len(lines) else ""
    return text[:MAX_EVIDENCE_CHARS]


def audit_findings(audit: TestAudit, root: Path) -> list[dict[str, Any]]:
    """Constatações agregadas (uma por regra e arquivo; uma por arquivo de código sem teste)."""
    findings: list[dict[str, Any]] = []

    def add(kind: str, statement: str, file: str, line: int) -> None:
        evidence = _line_text(root, file, line)
        findings.append({
            "kind": kind, "statement": statement, "file": file, "line": line, "evidence": evidence,
            "verified": bool(evidence), "source": "regra",
            "verification": "regra determinística" if evidence else "linha não encontrada",
        })

    grouped: dict[tuple[str, str], list[TestIssue]] = defaultdict(list)
    for item in audit.issues:
        grouped[(item.rule, item.file)].append(item)
    for (rule, file), items in sorted(grouped.items()):
        names = ", ".join(dict.fromkeys(i.test for i in items[:MAX_NAMES_PER_FINDING]))
        more = len(items) - MAX_NAMES_PER_FINDING
        detail = f" ({names}{f' e mais {more}' if more > 0 else ''})"
        kind = "risco" if rule in RISK_RULES else "teste"
        add(kind, f"{len(items)} {RULE_LABELS[rule]}{detail}.", file, items[0].line)

    if audit.files_without_tests:
        files = audit.files_without_tests
        names = ", ".join(files[:MAX_NAMES_PER_FINDING])
        more = len(files) - MAX_NAMES_PER_FINDING
        add(
            "teste",
            f"{len(files)} arquivo(s) com nome de teste sem nenhuma função test_ (scripts soltos ou suítes vazias): "
            f"{names}{f' e mais {more}' if more > 0 else ''}.",
            files[0],
            1,
        )

    by_file: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for unit in audit.units_uncovered:
        by_file[unit["file"]].append(unit)
    ranked = sorted(
        by_file.items(),
        key=lambda item: (-sum(1 for u in item[1] if u["route"]), -len(item[1]), item[0]),
    )
    for file, units in ranked[:MAX_UNCOVERED_FILE_FINDINGS]:
        names = ", ".join(u["route"] or u["symbol"] for u in units[:MAX_NAMES_PER_FINDING])
        more = len(units) - MAX_NAMES_PER_FINDING
        routes = sum(1 for u in units if u["route"])
        what = f"{len(units)} unidade(s) sem nenhuma referência nos testes" + (f", {routes} rota(s)" if routes else "")
        add("teste", f"{what}: {names}{f' e mais {more}' if more > 0 else ''}.", file, units[0]["line"])
    return findings


def audit_overview(audit: TestAudit) -> str:
    """Uma linha com os números da auditoria, para a entrada da síntese e o relatório."""
    summary = audit.summary()
    routes_total = sum(1 for u in audit.routes_called + audit.units_mentioned + audit.units_uncovered if u["route"])
    routes_uncovered = sum(1 for u in audit.units_uncovered if u["route"])
    return (
        f"{summary['test_functions']} testes em {summary['test_files']} arquivos "
        f"({summary['files_without_tests']} sem nenhum teste); {summary['issues']} problemas nos testes; "
        f"unidades no escopo: {summary['units_total']} — chamadas por teste: {summary['routes_called_by_tests']} "
        f"rota(s), só mencionadas: {summary['units_only_mentioned']}, sem nenhuma referência: "
        f"{summary['units_uncovered']} (rotas sem teste: {routes_uncovered} de {routes_total})"
    )
