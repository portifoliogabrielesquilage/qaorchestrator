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
import re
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
    """Audita testes Python, Java, C#, JS/TS, Elixir e Ruby, e cruza unidades Python."""
    root = inspector.validate_path(repository_path)
    inventory = inspector.inspect(str(root))
    py_test_files = [f for f in inventory.test_files if f.endswith(".py") and Path(f).name != "conftest.py"]
    multi_test_files = [f for f in inventory.test_files if Path(f).suffix.lower() in _LANGUAGE_SPECS]
    source_files = [f.path for f in inventory.files if f.extension == ".py" and f.path not in inventory.test_files]
    routes = project_routes(root, source_files)
    audit = TestAudit(test_files=len(py_test_files) + len(multi_test_files))

    test_calls: list[tuple[str, str]] = []
    for relative in py_test_files:
        raw = _read_test_file(root, relative, audit)
        if raw is None:
            continue
        try:
            tree = ast.parse(raw, filename=relative)
        except SyntaxError as error:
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

    for relative in multi_test_files:
        _audit_multilang_file(root, relative, audit)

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


@dataclass(frozen=True)
class _ExtractedCase:
    name: str
    line: int
    skipped: bool
    body: str
    body_start: int
    has_expected_exception: bool = False


@dataclass(frozen=True)
class _LangAuditSpec:
    c_style_comments: bool
    hash_comments: bool
    assert_re: re.Pattern[str]
    sleep_re: re.Pattern[str]
    catch_re: re.Pattern[str] | None
    rethrow_re: re.Pattern[str] | None
    block_mode: str  # "brace" | "do_end"
    extractor: str


def _read_test_file(root: Path, relative: str, audit: TestAudit) -> str | None:
    path = root / relative
    try:
        if path.is_symlink() or path.stat().st_size > MAX_SOURCE_FILE_BYTES:
            audit.files_skipped[relative] = "link simbólico ou arquivo grande demais"
            return None
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        audit.files_skipped[relative] = f"não foi possível analisar ({type(error).__name__})"
        return None


def _strip_comments_and_strings(text: str, *, c_style: bool, hash_comments: bool) -> str:
    """Substitui comentários e strings por espaços preservando quebras de linha."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if c_style and ch == "/" and nxt == "/":
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
        elif c_style and ch == "/" and nxt == "*":
            out.extend((" ", " "))
            i += 2
            while i < n and not (text[i] == "*" and i + 1 < n and text[i + 1] == "/"):
                out.append("\n" if text[i] == "\n" else " ")
                i += 1
            if i < n:
                out.extend((" ", " "))
                i += 2
        elif hash_comments and ch == "#":
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
        elif ch in ('"', "'", "`"):
            quote = ch
            out.append(" ")
            i += 1
            while i < n and text[i] != quote:
                if text[i] == "\\" and i + 1 < n:
                    out.extend((" ", "\n" if text[i + 1] == "\n" else " "))
                    i += 2
                    continue
                out.append("\n" if text[i] == "\n" else " ")
                i += 1
            if i < n:
                out.append(" ")
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _brace_block_end(clean: str, open_brace_idx: int) -> int:
    depth = 0
    for idx in range(open_brace_idx, len(clean)):
        if clean[idx] == "{":
            depth += 1
        elif clean[idx] == "}":
            depth -= 1
            if depth == 0:
                return idx
    return len(clean) - 1


_DO_END_TOKEN = re.compile(r"\b(do|def|if|unless|case|cond|try|receive|begin|fn|end)\b")


def _do_end_block_end(clean: str, do_start_idx: int) -> int:
    depth = 0
    for m in _DO_END_TOKEN.finditer(clean, do_start_idx):
        tok = m.group(1)
        if tok == "end":
            depth -= 1
            if depth <= 0:
                return m.end()
        else:
            depth += 1
    return len(clean) - 1


_JAVA_ANN = re.compile(r"@(?:Test|ParameterizedTest|RepeatedTest)\b")
_JAVA_SKIP = re.compile(r"@(?:Disabled|Ignore)\b")
_JAVA_METHOD = re.compile(r"(?:public|protected|private|\s)*void\s+([A-Za-z_][A-Za-z0-9_]*)\s*\([^)]*\)\s*(?:throws\s+[\w.,\s]+)?\{")

_CS_ANN = re.compile(r"\[(?:Fact|Theory|Test|TestMethod|TestCase)\b([^\]]*)\]")
_CS_SKIP = re.compile(r"(?:Skip\s*=|\[Ignore\b)")
_CS_METHOD = re.compile(r"(?:public|private|protected|internal|async|static|\s)+(?:void|Task(?:<[^>]+>)?)\s+([A-Za-z_][A-Za-z0-9_]*)\s*\([^)]*\)\s*\{")

_JS_CALL = re.compile(r"(?<![\w.])(?:(x)?(?:it|test))(?:\.(skip|only))?\s*\(\s*,\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_]\w*)\s*=>\s*\{|(?<![\w.])(?:(x)?(?:it|test))(?:\.(skip|only))?\s*\(\s*,\s*(?:async\s*)?function\s*\([^)]*\)\s*\{")
_ELIXIR_TEST = re.compile(r"^[ \t]*test[ \t]+.+?\bdo\b", re.MULTILINE)
_RUBY_IT = re.compile(r"^[ \t]*(x?)(?:it|specify)[ \t]+.+?\bdo\b", re.MULTILINE)
_RUBY_DEF = re.compile(r"^[ \t]*def[ \t]+(test_[A-Za-z0-9_?!]+)", re.MULTILINE)


def _extract_java_cases(raw: str, clean: str) -> list[_ExtractedCase]:
    cases: list[_ExtractedCase] = []
    for ann in _JAVA_ANN.finditer(clean):
        sig = _JAVA_METHOD.search(clean, ann.end())
        if not sig or "\n\n" in clean[ann.end():sig.start()]:
            continue
        open_idx = sig.end() - 1
        close_idx = _brace_block_end(clean, open_idx)
        ann_block = clean[max(0, ann.start() - 120):sig.start()]
        cases.append(_ExtractedCase(
            name=sig.group(1),
            line=clean[:sig.start()].count("\n") + 1,
            skipped=bool(_JAVA_SKIP.search(ann_block)),
            body=clean[open_idx:close_idx + 1],
            body_start=open_idx,
            has_expected_exception="expected" in ann_block,
        ))
    return cases


def _extract_csharp_cases(raw: str, clean: str) -> list[_ExtractedCase]:
    cases: list[_ExtractedCase] = []
    for ann in _CS_ANN.finditer(clean):
        sig = _CS_METHOD.search(clean, ann.end())
        if not sig or "\n\n" in clean[ann.end():sig.start()]:
            continue
        open_idx = sig.end() - 1
        close_idx = _brace_block_end(clean, open_idx)
        ann_block = clean[max(0, ann.start() - 120):sig.start()]
        cases.append(_ExtractedCase(
            name=sig.group(1),
            line=clean[:sig.start()].count("\n") + 1,
            skipped=bool(_CS_SKIP.search(ann_block)),
            body=clean[open_idx:close_idx + 1],
            body_start=open_idx,
            has_expected_exception="ExpectedException" in ann_block,
        ))
    return cases


def _extract_js_cases(raw: str, clean: str) -> list[_ExtractedCase]:
    cases: list[_ExtractedCase] = []
    for m in _JS_CALL.finditer(clean):
        open_idx = m.end() - 1
        close_idx = _brace_block_end(clean, open_idx)
        line = clean[:m.start()].count("\n") + 1
        raw_line = raw.splitlines()[line - 1] if line <= len(raw.splitlines()) else ""
        title_match = re.search(r"""['"`]([^'"`]{1,60})['"`]""", raw_line)
        name = title_match.group(1) if title_match else f"test@{line}"
        skipped = bool(m.group(1) or m.group(2) or m.group(3) or m.group(4))
        cases.append(_ExtractedCase(
            name=name, line=line, skipped=skipped,
            body=clean[open_idx:close_idx + 1], body_start=open_idx,
        ))
    return cases


def _extract_elixir_cases(raw: str, clean: str) -> list[_ExtractedCase]:
    cases: list[_ExtractedCase] = []
    lines = clean.splitlines()
    raw_lines = raw.splitlines()
    for m in _ELIXIR_TEST.finditer(clean):
        do_idx = m.end() - 2
        end_idx = _do_end_block_end(clean, do_idx)
        line = clean[:m.start()].count("\n") + 1
        prev = "\n".join(lines[max(0, line - 4):line - 1])
        raw_line = raw_lines[line - 1] if line <= len(raw_lines) else ""
        title_match = re.search(r'"([^"]{1,60})"', raw_line)
        name = title_match.group(1) if title_match else f"test@{line}"
        cases.append(_ExtractedCase(
            name=name, line=line, skipped=":skip" in prev,
            body=clean[do_idx:end_idx], body_start=do_idx,
        ))
    return cases


def _extract_ruby_cases(raw: str, clean: str) -> list[_ExtractedCase]:
    cases: list[_ExtractedCase] = []
    raw_lines = raw.splitlines()
    for m in _RUBY_IT.finditer(clean):
        do_idx = m.end() - 2
        end_idx = _do_end_block_end(clean, do_idx)
        line = clean[:m.start()].count("\n") + 1
        raw_line = raw_lines[line - 1] if line <= len(raw_lines) else ""
        title_match = re.search(r"""['"]([^'"]{1,60})['"]""", raw_line)
        name = title_match.group(1) if title_match else f"it@{line}"
        body = clean[do_idx:end_idx]
        cases.append(_ExtractedCase(
            name=name, line=line, skipped=bool(m.group(1)) or bool(re.search(r"\bskip\b", body)),
            body=body, body_start=do_idx,
        ))
    for m in _RUBY_DEF.finditer(clean):
        end_idx = _do_end_block_end(clean, m.start())
        line = clean[:m.start()].count("\n") + 1
        body = clean[m.start():end_idx]
        cases.append(_ExtractedCase(
            name=m.group(1), line=line, skipped=bool(re.search(r"\bskip\b", body)),
            body=body, body_start=m.start(),
        ))
    return cases


_EXTRACTORS = {
    "java": _extract_java_cases,
    "csharp": _extract_csharp_cases,
    "js": _extract_js_cases,
    "elixir": _extract_elixir_cases,
    "ruby": _extract_ruby_cases,
}

_JAVA_SPEC = _LangAuditSpec(
    c_style_comments=True, hash_comments=False,
    assert_re=re.compile(r"\b(?:assert[A-Z]\w*|assertThat|verify|verifyNoInteractions|verifyNoMoreInteractions|expect\w*|Assertions\.\w+|Assert\.\w+|fail)\s*\(|\.(?:statusCode|andExpect|expectStatus|expectBody)\s*\("),
    sleep_re=re.compile(r"\bThread\.sleep\s*\("),
    catch_re=re.compile(r"\bcatch\s*\([^)]+\)\s*\{"),
    rethrow_re=re.compile(r"\b(?:throw|fail)\b"),
    block_mode="brace", extractor="java",
)
_CSHARP_SPEC = _LangAuditSpec(
    c_style_comments=True, hash_comments=False,
    assert_re=re.compile(r"\b(?:Assert\.\w+|Should\w*|\w+\.Should|Verify|Expect\w*|Fail)\s*\(|\.Should\s*\(\)"),
    sleep_re=re.compile(r"\b(?:Thread\.Sleep|Task\.Delay)\s*\("),
    catch_re=re.compile(r"\bcatch(?:\s*\([^)]+\))?\s*\{"),
    rethrow_re=re.compile(r"\b(?:throw|Assert\.Fail)\b"),
    block_mode="brace", extractor="csharp",
)
_JS_SPEC = _LangAuditSpec(
    c_style_comments=True, hash_comments=False,
    assert_re=re.compile(r"\b(?:expect|assert\w*|should)\s*[.(]|\.toBe\w*\(|\.toEqual\("),
    sleep_re=re.compile(r"\b(?:setTimeout|waitForTimeout)\s*\("),
    catch_re=re.compile(r"\bcatch(?:\s*\([^)]+\))?\s*\{"),
    rethrow_re=re.compile(r"\bthrow\b"),
    block_mode="brace", extractor="js",
)
_ELIXIR_SPEC = _LangAuditSpec(
    c_style_comments=False, hash_comments=True,
    assert_re=re.compile(r"\b(?:assert|refute|assert_raise|assert_receive|assert_received|assert_in_delta)\b"),
    sleep_re=re.compile(r"(?::timer\.sleep|Process\.sleep)\s*\("),
    catch_re=re.compile(r"\brescue\b"),
    rethrow_re=re.compile(r"\breraise\b"),
    block_mode="do_end", extractor="elixir",
)
_RUBY_SPEC = _LangAuditSpec(
    c_style_comments=False, hash_comments=True,
    assert_re=re.compile(r"\b(?:expect|assert\w*|refute\w*|flunk)\b|\.should\b"),
    sleep_re=re.compile(r"\bsleep\s*(?:\(|\d)"),
    catch_re=re.compile(r"\brescue\b"),
    rethrow_re=re.compile(r"\braise\b"),
    block_mode="do_end", extractor="ruby",
)

_LANGUAGE_SPECS: dict[str, _LangAuditSpec] = {
    ".java": _JAVA_SPEC,
    ".cs": _CSHARP_SPEC,
    ".js": _JS_SPEC, ".jsx": _JS_SPEC, ".ts": _JS_SPEC, ".tsx": _JS_SPEC,
    ".ex": _ELIXIR_SPEC, ".exs": _ELIXIR_SPEC,
    ".rb": _RUBY_SPEC,
}


def _audit_multilang_file(root: Path, relative: str, audit: TestAudit) -> None:
    spec = _LANGUAGE_SPECS[Path(relative).suffix.lower()]
    raw = _read_test_file(root, relative, audit)
    if raw is None:
        return
    clean = _strip_comments_and_strings(raw, c_style=spec.c_style_comments, hash_comments=spec.hash_comments)
    cases = _EXTRACTORS[spec.extractor](raw, clean)
    if not cases:
        if Path(relative).name.lower().endswith(("test.java", "tests.java", "it.java", "test.cs", "tests.cs", "_test.exs", "_spec.rb", "_test.rb")) and "abstract class " not in clean:
            audit.files_without_tests.append(relative)
        return

    audit.test_functions += len(cases)
    for case in cases:
        if case.skipped:
            audit.issues.append(TestIssue("skipped", relative, case.name, case.line, "Teste pulado."))
        if not case.has_expected_exception and not spec.assert_re.search(case.body):
            audit.issues.append(TestIssue("no-assertion", relative, case.name, case.line, "O teste não tem nenhuma verificação."))
        if sleep_match := spec.sleep_re.search(case.body):
            sleep_line = clean[:case.body_start + sleep_match.start()].count("\n") + 1
            audit.issues.append(TestIssue("sleep", relative, case.name, sleep_line, "Espera fixa (sleep)."))
        if spec.catch_re and spec.rethrow_re:
            for catch_match in spec.catch_re.finditer(case.body):
                if spec.block_mode == "brace":
                    c_end = _brace_block_end(case.body, catch_match.end() - 1)
                    catch_body = case.body[catch_match.end():c_end]
                else:
                    catch_body = case.body[catch_match.end():]
                if not spec.rethrow_re.search(catch_body):
                    catch_line = clean[:case.body_start + catch_match.start()].count("\n") + 1
                    audit.issues.append(TestIssue("swallowed-exception", relative, case.name, catch_line, "Exceção capturada sem relançar."))
                    break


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
