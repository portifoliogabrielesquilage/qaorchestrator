"""Regras determinísticas do QA Reviewer para testes gerados.

Cada regra compara o código do teste (AST) com o caso e a unidade que ele
deveria verificar. Nada é executado. Severidades:
  rejeitar = o teste não verifica o caso (rota errada, status incompatível, sem verificação);
  ajustar  = verifica parcialmente ou de forma frágil.
"""

import ast
import re
from pathlib import Path
from typing import Any

from app.automation.codegen import ASSERTION_CALLS, _call_name
from app.test_design.units import HTTP_METHODS as ROUTE_METHODS
from app.test_design.units import MAX_SOURCE_FILE_BYTES, router_prefixes

HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}
# Status HTTP citados no texto: 200–599, sem números de id ("id 123", "#404").
STATUS_CODE = re.compile(r"(?<![#\w])(?<!id )(?<!ID )(?<!Id )([2-5]\d{2})\b")
EXCEPTION_NAME = re.compile(r"\b([A-Z][A-Za-z]*(?:Error|Exception))\b")
QUOTED = re.compile(r"\"([^\"]{3,})\"")

VERDICTS = ["aprovado", "ajustar", "rejeitar"]
VERDICT_ORDER = {v: i for i, v in enumerate(VERDICTS)}


def issue(rule: str, severity: str, message: str) -> dict[str, str]:
    return {"rule": rule, "severity": severity, "message": message}


def worst(verdicts: list[str]) -> str:
    return max(verdicts, key=VERDICT_ORDER.__getitem__, default="aprovado")


def verdict_for(issues: list[dict[str, str]]) -> str:
    return worst([i["severity"] for i in issues])


def find_function(source: str, name: str) -> ast.FunctionDef | None:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    return next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name), None)


def expected_statuses(text: str) -> set[int]:
    return {int(code) for code in STATUS_CODE.findall(text or "")}


def _ints(node: ast.expr) -> set[int]:
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return {node.value}
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return {e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, int)}
    if isinstance(node, ast.Call) and _call_name(node) == "range" and len(node.args) == 2:
        a, b = node.args
        if isinstance(a, ast.Constant) and isinstance(b, ast.Constant):
            return set(range(a.value, b.value))
    return set()


def asserted_statuses(function: ast.FunctionDef) -> set[int]:
    """Códigos HTTP comparados com algo chamado status/status_code dentro de asserts."""
    found: set[int] = set()
    for node in ast.walk(function):
        if not isinstance(node, ast.Assert):
            continue
        for compare in ast.walk(node.test):
            if not isinstance(compare, ast.Compare):
                continue
            sides = [compare.left, *compare.comparators]
            if any("status" in ast.unparse(side) for side in sides):
                for side in sides:
                    found |= _ints(side)
    return found


def _path_text(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            v.value if isinstance(v, ast.Constant) else "X" for v in node.values
        )
    return None


def http_calls(function: ast.FunctionDef) -> list[tuple[str, str]]:
    """(MÉTODO, caminho) das chamadas client.get('/x') / context.post(f'/x/{id}')."""
    calls = []
    for node in ast.walk(function):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in HTTP_METHODS
            and node.args
        ):
            path = _path_text(node.args[0])
            if path is not None and path.startswith(("/", "http")):
                path = re.sub(r"^https?://[^/]+", "", path).split("?")[0]
                calls.append((node.func.attr.upper(), path))
    return calls


def route_pattern(route: str) -> tuple[str, re.Pattern[str]]:
    method, _, path = route.partition(" ")
    escaped = re.escape(path.rstrip("/") or "/")
    escaped = re.sub(r"\\\{[^}]+\\\}", r"[^/]+", escaped)
    return method.upper(), re.compile(rf"^{escaped}/?$")


def _string_values(function: ast.FunctionDef) -> list[str]:
    values = []
    for node in ast.walk(function):
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            values.append(node.value.decode("utf-8", "ignore") if isinstance(node.value, bytes) else node.value)
    return values


def _is_weak(test: ast.expr) -> bool:
    if isinstance(test, (ast.Name, ast.Attribute)):
        return True  # assert response
    if isinstance(test, ast.Constant):
        return True  # assert True
    if isinstance(test, ast.Compare) and len(test.ops) == 1:
        op, right = test.ops[0], test.comparators[0]
        if isinstance(op, (ast.IsNot, ast.NotEq)) and isinstance(right, ast.Constant) and right.value is None:
            return True  # assert x is not None
    if isinstance(test, ast.Call) and _call_name(test) in {"isinstance", "hasattr", "callable"}:
        return True
    return False


def _declared_status(decorator: ast.Call) -> int:
    """status_code do decorador (201, status.HTTP_201_CREATED); FastAPI usa 200 por padrão."""
    value = next((k.value for k in decorator.keywords if k.arg == "status_code"), None)
    if isinstance(value, ast.Constant) and isinstance(value.value, int):
        return value.value
    if value is not None:
        match = re.search(r"HTTP_(\d{3})", ast.unparse(value))
        if match:
            return int(match.group(1))
    return 200


def project_routes(root: Path, python_files: list[str]) -> list[tuple[str, re.Pattern[str], int]]:
    """(MÉTODO, padrão do caminho completo, status de sucesso declarado) de cada rota FastAPI."""
    prefixes = router_prefixes(root, python_files)
    routes = []
    for file in python_files:
        path = root / file
        try:
            if path.stat().st_size > MAX_SOURCE_FILE_BYTES:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if (
                    isinstance(decorator, ast.Call)
                    and isinstance(decorator.func, ast.Attribute)
                    and decorator.func.attr in ROUTE_METHODS
                    and decorator.args
                    and isinstance(decorator.args[0], ast.Constant)
                    and isinstance(decorator.args[0].value, str)
                ):
                    owner = decorator.func.value
                    variable = owner.id if isinstance(owner, ast.Name) else ""
                    full = prefixes.get((file, variable), "") + decorator.args[0].value
                    method, pattern = route_pattern(f"{decorator.func.attr.upper()} {full}")
                    routes.append((method, pattern, _declared_status(decorator)))
    return routes


def _http_call(node: ast.AST) -> tuple[str, str] | None:
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in HTTP_METHODS
        and node.args
    ):
        path = _path_text(node.args[0])
        if path is not None and path.startswith(("/", "http")):
            return node.func.attr.upper(), re.sub(r"^https?://[^/]+", "", path).split("?")[0]
    return None


def declared_status_mismatches(
    function: ast.FunctionDef, routes: list[tuple[str, re.Pattern[str], int]]
) -> list[dict[str, str]]:
    """Sucesso esperado pelo teste (2xx) diferente do status declarado na rota, em qualquer chamada."""
    responses: dict[str, tuple[str, str]] = {}
    for node in ast.walk(function):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            call = _http_call(node.value)
            if call:
                responses[node.targets[0].id] = call
    found = []
    for node in ast.walk(function):
        if not isinstance(node, ast.Assert):
            continue
        for compare in ast.walk(node.test):
            if not isinstance(compare, ast.Compare) or not isinstance(compare.left, ast.Attribute):
                continue
            if compare.left.attr not in {"status_code", "status"}:
                continue
            target = compare.left.value
            call = responses.get(target.id) if isinstance(target, ast.Name) else _http_call(target)
            codes = set().union(*(_ints(c) for c in compare.comparators)) if compare.comparators else set()
            if not call or not codes or not all(200 <= c < 300 for c in codes):
                continue
            method, path = call
            declared = next((s for m, p, s in routes if m == method and p.match(path)), None)
            if declared is not None and 200 <= declared < 300 and declared not in codes:
                found.append(issue(
                    "declared-status-mismatch", "rejeitar",
                    f"O teste espera {sorted(codes)} em {method} {path}, mas a rota declara status {declared}.",
                ))
    return found


def review_test(
    function: ast.FunctionDef,
    case: dict[str, Any],
    unit: dict[str, Any],
    routes: list[tuple[str, re.Pattern[str], int]] | None = None,
) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    if routes:
        issues += declared_status_mismatches(function, routes)
    asserts = [n for n in ast.walk(function) if isinstance(n, ast.Assert)]
    raises = [
        n for n in ast.walk(function)
        if isinstance(n, ast.Call) and (_call_name(n) in ASSERTION_CALLS or _call_name(n).endswith(".raises"))
    ]
    if not asserts and not raises:
        issues.append(issue("no-assertion", "rejeitar", "O teste não tem nenhuma verificação."))
    elif asserts and not raises and all(_is_weak(a.test) for a in asserts):
        issues.append(issue(
            "weak-assertion", "ajustar",
            "Todas as verificações são fracas (assert objeto, is not None, isinstance): "
            "não comprovam o resultado esperado.",
        ))

    expected_text = case.get("expected_result", "")
    expected = expected_statuses(expected_text)
    asserted = asserted_statuses(function)
    if expected and asserted and not (expected & asserted):
        issues.append(issue(
            "status-mismatch", "rejeitar",
            f"O caso espera status {sorted(expected)}, mas o teste verifica {sorted(asserted)}.",
        ))
    elif expected and not asserted and unit.get("kind") == "route":
        issues.append(issue(
            "status-not-checked", "ajustar",
            f"O caso espera status {sorted(expected)}, mas o teste não verifica o status da resposta.",
        ))

    route = unit.get("route")
    if route:
        method, pattern = route_pattern(route)
        calls = http_calls(function)
        if not calls:
            issues.append(issue("route-not-called", "rejeitar", f"O teste não chama a rota {route}."))
        elif not any(m == method and pattern.match(p) for m, p in calls):
            called = ", ".join(f"{m} {p}" for m, p in calls[:3])
            issues.append(issue(
                "route-mismatch", "rejeitar", f"O caso é sobre {route}, mas o teste chama {called}.",
            ))

    for node in ast.walk(function):
        if isinstance(node, ast.With):
            for item in node.items:
                if isinstance(item.context_expr, ast.Call) and _call_name(item.context_expr).endswith("AsyncClient"):
                    issues.append(issue(
                        "async-client-in-sync-with", "rejeitar",
                        "httpx.AsyncClient usado com `with` comum: falha ao rodar (exige async with). "
                        "Use fastapi.testclient.TestClient.",
                    ))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "test_client":
            issues.append(issue(
                "wrong-framework-client", "rejeitar",
                "app.test_client() é API do Flask; em FastAPI use `with TestClient(app) as client:`.",
            ))

    if route:
        method, _ = route_pattern(route)
        calls = http_calls(function)
        creates = [c for c in calls if c[0] in {"POST", "PUT"}]
        success = {code for code in expected if 200 <= code < 300}
        positive = success or (not expected and case.get("type") == "positivo")
        if "{" in route and method in {"GET", "PUT", "PATCH", "DELETE"} and positive and not any(
            c[0] == "POST" for c in calls
        ):
            issues.append(issue(
                "missing-precondition", "ajustar",
                f"O caso espera sucesso em {route}, mas o teste não cria o recurso antes "
                "(usa um id fixo que pode não existir).",
            ))
        conflict = 409 in expected or re.search(r"(?i)duplicad|já existe|conflit", expected_text)
        if conflict and len(creates) < 2:
            issues.append(issue(
                "missing-precondition", "ajustar",
                "O caso espera conflito (registro já existente), mas o teste não cria o primeiro registro.",
            ))

    strings = _string_values(function)
    for item in case.get("test_data", []) or []:
        for payload in QUOTED.findall(item):
            if not any(payload in value for value in strings):
                issues.append(issue(
                    "test-data-missing", "ajustar", f"O dado do caso \"{payload}\" não aparece no teste.",
                ))

    exceptions = set(EXCEPTION_NAME.findall(expected_text)) - {"HTTPException"}
    source = ast.unparse(function)
    for name in sorted(exceptions):
        if not raises or name not in source:
            issues.append(issue(
                "exception-not-checked", "ajustar",
                f"O caso espera {name}, mas o teste não usa pytest.raises({name}).",
            ))

    for node in ast.walk(function):
        if isinstance(node, ast.Try) and node.handlers and not any(
            isinstance(n, ast.Raise) for h in node.handlers for n in ast.walk(h)
        ):
            issues.append(issue(
                "swallowed-exception", "ajustar",
                "try/except sem relançar: o teste pode passar escondendo a falha.",
            ))
            break
        if isinstance(node, ast.Call) and _call_name(node) in {"time.sleep", "sleep"}:
            issues.append(issue("sleep", "ajustar", "Espera fixa (sleep) deixa o teste lento e instável."))
            break
    return issues
