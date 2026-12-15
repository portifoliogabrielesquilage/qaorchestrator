"""Validação estática do código de teste gerado, montagem do arquivo e diff.

Nada aqui executa o código gerado: tudo é análise sintática (AST).
"""

import ast
import difflib
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.repositories.inspector import RepositoryInspector

THIRD_PARTY_ALLOWED = {"pytest", "playwright", "httpx", "fastapi", "starlette", "pydantic"}
FORBIDDEN_MODULES = {"subprocess", "socket", "ctypes", "multiprocessing", "shutil", "pty", "requests", "urllib"}
FORBIDDEN_CALLS = {
    "eval", "exec", "compile", "__import__", "breakpoint", "input",
    "os.system", "os.popen", "os.remove", "os.unlink", "os.rmdir", "os.removedirs",
    "os.kill", "os.fork", "os.execv", "os.execl", "os.spawnl", "os.chmod", "os.rename",
}
ASSERTION_CALLS = {"pytest.raises", "pytest.approx", "expect", "pytest.fail"}


class GeneratedCodeError(ValueError):
    """O código gerado não passou na validação estática."""


@dataclass
class ValidatedTest:
    case_id: str
    function_name: str
    imports: list[str]
    code: str
    warnings: list[str] = field(default_factory=list)


def _call_name(node: ast.Call) -> str:
    target = node.func
    parts: list[str] = []
    while isinstance(target, ast.Attribute):
        parts.append(target.attr)
        target = target.value
    if isinstance(target, ast.Name):
        parts.append(target.id)
    return ".".join(reversed(parts))


def _top_module(node: ast.Import | ast.ImportFrom) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name.split(".")[0] for alias in node.names]
    if node.level:  # import relativo
        return ["."]
    return [(node.module or "").split(".")[0]]


def check_import(line: str, project_packages: set[str]) -> str:
    """Valida uma linha de import; retorna a linha normalizada."""
    try:
        tree = ast.parse(line.strip())
    except SyntaxError as error:
        raise GeneratedCodeError(f"import inválido: {line!r}") from error
    if len(tree.body) != 1 or not isinstance(tree.body[0], (ast.Import, ast.ImportFrom)):
        raise GeneratedCodeError(f"não é uma linha de import: {line!r}")
    for module in _top_module(tree.body[0]):
        if module in FORBIDDEN_MODULES:
            raise GeneratedCodeError(f"módulo proibido: {module}")
        allowed = (
            module in sys.stdlib_module_names
            or module in THIRD_PARTY_ALLOWED
            or module in project_packages
        )
        if not allowed:
            raise GeneratedCodeError(f"módulo não permitido: {module}")
    return ast.unparse(tree.body[0])


def validate_generated_test(
    raw: str, case: dict[str, Any], project_packages: set[str], framework: str
) -> ValidatedTest:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as error:
        raise GeneratedCodeError(f"resposta não é JSON válido ({error.msg})") from error
    if not isinstance(data, dict) or not isinstance(data.get("test_code"), str):
        raise GeneratedCodeError("resposta sem 'test_code'")
    imports_raw = data.get("imports") or []
    if not isinstance(imports_raw, list) or not all(isinstance(i, str) for i in imports_raw):
        raise GeneratedCodeError("'imports' deve ser uma lista de textos")

    imports = [check_import(line, project_packages) for line in imports_raw if line.strip()]
    try:
        tree = ast.parse(data["test_code"])
    except SyntaxError as error:
        raise GeneratedCodeError(f"código com erro de sintaxe (linha {error.lineno}): {error.msg}") from error

    # Imports dentro do código também são aceitos, desde que permitidos.
    body: list[ast.stmt] = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imports.append(check_import(ast.unparse(node), project_packages))
        else:
            body.append(node)
    if any(isinstance(n, ast.AsyncFunctionDef) for n in body):
        raise GeneratedCodeError(
            "teste assíncrono (async def) não é aceito; pytest e pytest-playwright usam testes síncronos"
        )
    functions = [n for n in body if isinstance(n, ast.FunctionDef)]
    if len(functions) != 1 or len(body) != 1:
        raise GeneratedCodeError("o código deve conter exatamente uma função de teste e nada mais")
    function = functions[0]
    if framework == "playwright":
        if "playwright" not in [a.arg for a in function.args.args]:
            raise GeneratedCodeError("teste Playwright precisa receber a fixture 'playwright'")
        names = {n.id for n in ast.walk(function) if isinstance(n, ast.Name)}
        if "BASE_URL" not in names:
            raise GeneratedCodeError("teste Playwright deve usar a constante BASE_URL, não um endereço fixo")

    has_assertion = False
    for node in ast.walk(function):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imports.append(check_import(ast.unparse(node), project_packages))
        if isinstance(node, ast.Assert):
            has_assertion = True
        if isinstance(node, ast.Call):
            name = _call_name(node)
            if name in FORBIDDEN_CALLS or name.split(".")[0] in FORBIDDEN_MODULES:
                raise GeneratedCodeError(f"chamada proibida: {name}")
            if name in ASSERTION_CALLS or name.endswith(".raises"):
                has_assertion = True
    if not has_assertion:
        raise GeneratedCodeError("o teste não tem nenhuma verificação (assert / pytest.raises)")

    slug = re.sub(r"[^a-z0-9]+", "_", case["id"].lower()).strip("_")
    function.name = f"test_{slug}"
    docstring = f"{case['id']} ({case['type']}): {case['title']}\n\nEsperado: {case['expected_result']}"
    if ast.get_docstring(function) is not None:
        function.body = function.body[1:] or [ast.Pass()]
    function.body.insert(0, ast.Expr(ast.Constant(docstring)))
    ast.fix_missing_locations(function)

    warnings = []
    if function.args.args and framework == "pytest":
        names = [a.arg for a in function.args.args]
        unknown = [n for n in names if n not in {"tmp_path", "monkeypatch", "capsys", "caplog"}]
        if unknown:
            warnings.append(f"usa fixtures não padrão: {', '.join(unknown)}")
    return ValidatedTest(
        case_id=case["id"],
        function_name=function.name,
        imports=imports,
        code=ast.unparse(function),
        warnings=warnings,
    )


def assemble_file(
    proposal_id: str, design_id: str, framework: str, tests: list[ValidatedTest], base_url: str | None
) -> str:
    imports = sorted(set(i for t in tests for i in t.imports), key=lambda line: (not line.startswith("import "), line))
    if framework == "playwright" and not any("pytest" in i for i in imports):
        imports.insert(0, "import pytest")
    header = (
        f'"""Testes gerados pelo Automation Engineer ({proposal_id}) a partir de {design_id}.\n\n'
        f"Casos: {', '.join(t.case_id for t in tests)}. Framework: {framework}.\n"
        "Código gerado por modelo de linguagem e NÃO executado: revise antes de aplicar.\n"
    )
    if framework == "playwright":
        header += "Requer: pip install pytest-playwright && playwright install\n"
    parts = [header + '"""', "\n".join(imports)]
    if framework == "playwright":
        parts.append(f"BASE_URL = {base_url!r}")
    parts += [t.code for t in tests]
    source = "\n\n\n".join(p for p in parts if p) + "\n"
    ast.parse(source)  # o arquivo final também precisa ser Python válido
    return source


def new_file_diff(relative_path: str, content: str) -> str:
    """Diff unificado de criação de arquivo, aplicável com `git apply`."""
    lines = difflib.unified_diff(
        [], content.splitlines(keepends=True), fromfile="/dev/null", tofile=f"b/{relative_path}"
    )
    return "".join(lines)


def project_packages(root: Path) -> set[str]:
    """Pacotes de primeiro nível do projeto (diretórios com __init__.py e módulos soltos)."""
    packages = {p.name for p in root.iterdir() if p.is_dir() and (p / "__init__.py").exists()}
    packages |= {p.stem for p in root.glob("*.py")}
    return packages - {"tests"}


def module_import_for(unit: dict[str, Any]) -> str:
    module = unit["file"].removesuffix(".py").replace("/", ".")
    symbol = unit["symbol"].split(".")[0]
    return f"from {module} import {symbol}"


def find_fastapi_app(root: Path, candidates: list[str]) -> str | None:
    """Procura `<nome> = FastAPI(...)` nos arquivos indicados; retorna o import."""
    for relative in candidates:
        try:
            tree = ast.parse((root / relative).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and _call_name(node.value).split(".")[-1] == "FastAPI"
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                module = relative.removesuffix(".py").replace("/", ".")
                return f"from {module} import {node.targets[0].id}"
    return None


MAX_CLASS_CONTEXT_BYTES = 800


def class_context(root: Path, unit: dict[str, Any]) -> str | None:
    """Para métodos: como a classe é construída (assinatura e corpo do __init__).

    Sem isso, o modelo vê só o método e inventa argumentos de construtor.
    """
    if unit["kind"] != "method":
        return None
    class_name = unit["symbol"].split(".")[0]
    try:
        source = (root / unit["file"]).read_text(encoding="utf-8")
        tree = ast.parse(source)
    except (OSError, UnicodeDecodeError, SyntaxError):
        return None
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            init = next(
                (n for n in node.body if isinstance(n, ast.FunctionDef) and n.name == "__init__"), None
            )
            if init is None:
                bases = ", ".join(ast.unparse(b) for b in node.bases)
                return f"class {class_name}({bases}): sem __init__ próprio."
            text = RepositoryInspector.redact_secrets(ast.get_source_segment(source, init) or "")
            encoded = text.encode("utf-8")
            if len(encoded) > MAX_CLASS_CONTEXT_BYTES:
                text = encoded[:MAX_CLASS_CONTEXT_BYTES].decode("utf-8", errors="ignore") + "\n# [...]"
            return f"class {class_name}:\n    {text}"
    return None
