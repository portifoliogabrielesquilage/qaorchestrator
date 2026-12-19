"""Regras determinísticas do QA Reviewer para casos de teste (desenhos TD-).

Comparam o caso com o código da unidade, lido do repositório (nada é executado):
  contradicts-code       caso espera status/exceção que o código nunca produz;
  missing-precondition   sucesso em recurso com {id} ou conflito sem preparar o registro;
  unverifiable-expected  resultado esperado sem nada observável para o teste comparar.
"""

import ast
import builtins
import re
from pathlib import Path
from typing import Any

from app.review.generated_tests import EXCEPTION_NAME, expected_statuses, issue, route_pattern

# Exceções que o Python levanta sozinho (int("x"), d["k"], 1/0...): plausíveis sem raise explícito.
IMPLICIT_EXCEPTIONS = {
    name for name in dir(builtins)
    if isinstance(getattr(builtins, name), type) and issubclass(getattr(builtins, name), BaseException)
}
HTTP_STATUS_IN_CODE = re.compile(r"HTTP_(\d{3})|status_code\s*=\s*(\d{3})|HTTPException\(\s*(\d{3})")
AUTH_HINT = re.compile(r"(?i)Depends\([^)]*(auth|user|token|verify|permission|security)")
VAGUE = re.compile(
    r"(?i)\b(funciona(r)? (corretamente|bem|normalmente)|como esperado|corretamente|adequad[ao]|"
    r"com sucesso|sem (erros?|problemas)|comportamento (correto|esperado)|deve funcionar)\b"
)
CONCRETE = re.compile(
    r"(?i)(\d|[\"'`]|\b[A-Z]\w*(Error|Exception)\b|\b(true|false|none|null|vazi[ao]s?|lista|"
    r"retorn\w*|lanç\w*|levant\w*|cont[ée]m|igual|mensagem|campo|exceç\w*|erro|não (existe|aparece)|"
    r"removid\w*|ausente|presente|aparece\w*)\b)"
)
CREATES = re.compile(r"(?i)(exist|cadastr|criad|criar|registr|inserid|previamente|já há|já existe)")
CONFLICT = re.compile(r"(?i)(duplicad|já existe|conflit)")
TWO_RECORDS = re.compile(r"(?i)(dois|duas|2 (dicion|registr|itens|usu)|outro (dicion|registr|item|usu)|segundo|ambos)")


def unit_source(root: Path, unit: dict[str, Any]) -> tuple[str, str]:
    """(código da unidade, código do arquivo inteiro), lidos do repositório."""
    try:
        text = (root / unit["file"]).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return unit.get("snippet") or "", unit.get("snippet") or ""
    lines = text.splitlines()
    return "\n".join(lines[unit["line_start"] - 1:unit["line_end"]]), text


def codes_in(source: str) -> set[int]:
    return {int(next(g for g in m.groups() if g)) for m in HTTP_STATUS_IN_CODE.finditer(source)}


def raised_names(source: str) -> set[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set(EXCEPTION_NAME.findall(source))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Raise) and node.exc is not None:
            target = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
            names.add(ast.unparse(target).split(".")[-1])
        if isinstance(node, ast.ExceptHandler) and node.type is not None:
            names.add(ast.unparse(node.type).split(".")[-1])
    return names | set(EXCEPTION_NAME.findall(source))


def allowed_statuses(
    unit: dict[str, Any], unit_code: str, file_code: str, routes: list[tuple[str, re.Pattern[str], int]]
) -> set[int]:
    """Status que a rota pode devolver segundo o código (sem executar)."""
    allowed = codes_in(unit_code) | codes_in(file_code)  # helpers do mesmo arquivo contam
    route = unit.get("route") or ""
    method, _, path = route.partition(" ")
    declared = next((s for m, p, s in routes if m == method and p.match(path.replace("{", "x").replace("}", ""))), None)
    allowed.add(declared or 200)
    if "(" in unit.get("signature", "") and unit.get("signature", "").split("(", 1)[1].strip(") "):
        allowed.add(422)  # validação automática de parâmetros e corpo
    if AUTH_HINT.search(unit_code):
        allowed |= {401, 403}
    return allowed


def review_case(
    case: dict[str, Any],
    unit: dict[str, Any],
    unit_code: str,
    file_code: str,
    routes: list[tuple[str, re.Pattern[str], int]],
) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    expected_text = case.get("expected_result") or ""

    expected = expected_statuses(expected_text)
    # Casos de segurança descrevem o comportamento seguro que o código ainda não tem.
    security = case.get("type") == "seguranca"
    if unit.get("kind") == "route" and expected and not security:
        allowed = allowed_statuses(unit, unit_code, file_code, routes)
        missing = sorted(expected - allowed)
        if missing and len(missing) == len(expected):
            issues.append(issue(
                "contradicts-code", "rejeitar",
                f"O caso espera status {missing}, mas o código da rota não produz esse status "
                f"(possíveis pelo código: {sorted(allowed)}).",
            ))
        elif missing:
            issues.append(issue(
                "contradicts-code", "ajustar",
                f"Parte dos status esperados não aparece no código: {missing}.",
            ))

    names = set(EXCEPTION_NAME.findall(expected_text)) - {"HTTPException"} - IMPLICIT_EXCEPTIONS
    raised = raised_names(unit_code) | raised_names(file_code)
    for name in sorted(names - raised if not security else set()):
        issues.append(issue(
            "contradicts-code", "rejeitar", f"O caso espera {name}, mas o código não levanta nem trata {name}.",
        ))

    preconditions = " ".join(case.get("preconditions") or [])
    route = unit.get("route") or ""
    if unit.get("kind") == "route" and route:
        method, _ = route_pattern(route)
        success = any(200 <= c < 300 for c in expected) or (not expected and case.get("type") == "positivo")
        if "{" in route and method in {"GET", "PUT", "PATCH", "DELETE"} and success and not CREATES.search(preconditions):
            issues.append(issue(
                "missing-precondition", "ajustar",
                f"Sucesso em {route} exige um registro existente, mas o caso não tem pré-condição que o crie.",
            ))
        conflict = 409 in expected or CONFLICT.search(expected_text)
        steps = " ".join(case.get("steps") or [])
        if conflict and not (CREATES.search(preconditions) or re.search(r"(?i)(criar|cadastrar).*(depois|novamente|de novo|segunda)", steps)):
            issues.append(issue(
                "missing-precondition", "ajustar",
                "Conflito por registro existente, mas o caso não cria o primeiro registro na pré-condição.",
            ))
        elif conflict and method in {"PUT", "PATCH"} and not TWO_RECORDS.search(preconditions + " " + steps):
            # Validação real: a reescrita criava um registro e atualizava um "id 2" inexistente.
            issues.append(issue(
                "missing-precondition", "ajustar",
                "Conflito ao atualizar exige dois registros: criar um com o nome e outro que será "
                "renomeado para ele.",
            ))

    # Vago = expressão genérica ("com sucesso", "corretamente") sem nada concreto ao lado.
    if not expected_text.strip() or (VAGUE.search(expected_text) and not CONCRETE.search(VAGUE.sub("", expected_text))):
        issues.append(issue(
            "unverifiable-expected", "ajustar",
            "Resultado esperado vago: diga o status, o valor retornado, a exceção ou o campo a verificar.",
        ))
    return issues
