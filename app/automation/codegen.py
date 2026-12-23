"""Validação estática do código de teste gerado, montagem do arquivo e diff.

Nada aqui executa o código gerado: tudo é análise sintática (AST).
"""

import ast
import builtins
import difflib
import json
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.repositories.inspector import RepositoryInspector
from app.core.llm import current_profile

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
    raw: str,
    case: dict[str, Any],
    project_packages: set[str],
    framework: str,
    root: Path | None = None,
    local_packages: set[str] | None = None,
    unit_import: str | None = None,
) -> ValidatedTest:
    """Valida o teste gerado.

    `root` e `local_packages` (pacotes do próprio repositório) ativam a checagem
    de imports do projeto: módulo e nome importado precisam existir.
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as error:
        raise GeneratedCodeError(f"resposta não é JSON válido ({error.msg})") from error
    if not isinstance(data, dict) or not isinstance(data.get("test_code"), str):
        raise GeneratedCodeError("resposta sem 'test_code'")
    imports_raw = data.get("imports") or []
    if not isinstance(imports_raw, list) or not all(isinstance(i, str) for i in imports_raw):
        raise GeneratedCodeError("'imports' deve ser uma lista de textos")

    imports = [check_import(_as_import_line(line), project_packages) for line in imports_raw if line.strip()]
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

    imports = add_missing_imports(function, imports, framework, unit_import)
    imports = prune_imports(function, imports, root, local_packages or set())
    undefined = undefined_names(function, imports, framework)
    if undefined:
        raise GeneratedCodeError(f"nomes não definidos nem importados: {', '.join(undefined)}")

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
    with_clients = {
        id(item.context_expr)
        for node in ast.walk(function)
        if isinstance(node, (ast.With, ast.AsyncWith))
        for item in node.items
    }
    if any(
        isinstance(node, ast.Call) and _call_name(node) == "TestClient" and id(node) not in with_clients
        for node in ast.walk(function)
    ):
        warnings.append(
            "TestClient sem `with`: o lifespan da aplicação não roda (banco e recursos podem não existir)"
        )
    return ValidatedTest(
        case_id=case["id"],
        function_name=function.name,
        imports=imports,
        code=ast.unparse(function),
        warnings=warnings,
    )


# Módulos que o modelo costuma usar sem importar; o import é acrescentado.
AUTO_IMPORTS = {
    "pytest": "import pytest",
    # unittest.mock: modelos pequenos usam muito sem importar (ex.: TC-001 de
    # AP-dd97cb6e4225, rejeitado por `patch` sem import).
    **{
        name: f"from unittest.mock import {name}"
        for name in ("patch", "Mock", "MagicMock", "AsyncMock", "PropertyMock", "mock_open", "ANY", "call")
    },
}


def _bound_names(import_line: str) -> set[str] | None:
    """Nomes criados por uma linha de import; None para `import *`."""
    node = ast.parse(import_line).body[0]
    names: set[str] = set()
    for alias in node.names:  # type: ignore[attr-defined]
        if alias.name == "*":
            return None
        if alias.asname:
            names.add(alias.asname)
        elif isinstance(node, ast.Import):
            names.add(alias.name.split(".")[0])
        else:
            names.add(alias.name)
    return names


def _loaded_names(function: ast.FunctionDef) -> set[str]:
    return {n.id for n in ast.walk(function) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}


BARE_MODULE = re.compile(r"^[A-Za-z_][\w]*(\.[A-Za-z_][\w]*)*$")


def _as_import_line(line: str) -> str:
    """O modelo às vezes lista só o módulo ("pytest"); vira "import pytest"."""
    stripped = line.strip()
    return f"import {stripped}" if BARE_MODULE.match(stripped) else stripped


def add_missing_imports(
    function: ast.FunctionDef, imports: list[str], framework: str, unit_import: str | None
) -> list[str]:
    """Acrescenta imports óbvios que o modelo esqueceu.

    Só quatro fontes, todas seguras: `pytest`, nomes de `unittest.mock`
    (`patch`, `MagicMock`…), módulos da biblioteca padrão usados pelo nome
    (ex.: `io.BytesIO`) e o próprio símbolo testado (import da unidade).
    """
    unit_names = (_bound_names(unit_import) or set()) if unit_import else set()
    extra: list[str] = []
    for name in undefined_names(function, imports, framework):
        if name in AUTO_IMPORTS:
            extra.append(AUTO_IMPORTS[name])
        elif name in sys.stdlib_module_names and not name.startswith("_"):
            extra.append(f"import {name}")
        elif name in unit_names and unit_import:
            extra.append(unit_import)
    return imports + list(dict.fromkeys(extra))


def _module_path(root: Path, module: str) -> Path | None:
    base = root / module.replace(".", "/")
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def _module_names(path: Path) -> set[str] | None:
    """Nomes definidos no nível do módulo; None quando não dá para saber (import *)."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return None
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name == "*":
                    return None
                names.add(alias.asname or alias.name.split(".")[0])
    return names


def _missing_project_names(node: ast.Import | ast.ImportFrom, root: Path) -> list[str]:
    """Partes de um import do projeto que não existem no repositório."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names if _module_path(root, alias.name) is None]
    module = node.module or ""
    path = _module_path(root, module)
    if path is None:
        return [f"{module}.{alias.name}" for alias in node.names]
    defined = _module_names(path)
    return [
        f"{module}.{alias.name}"
        for alias in node.names
        if _module_path(root, f"{module}.{alias.name}") is None
        and defined is not None
        and alias.name not in defined
    ]


def prune_imports(
    function: ast.FunctionDef, imports: list[str], root: Path | None, local_packages: set[str]
) -> list[str]:
    """Remove imports não usados e confere imports do próprio projeto.

    Os imports ficam no topo do arquivo: um único import quebrado derruba todos
    os testes dele. Por isso, imports sem uso saem, e um import do projeto que
    não existe (módulo ou nome inventado) rejeita o teste se ele o usa.
    """
    used = _loaded_names(function)
    kept: list[str] = []
    for line in dict.fromkeys(imports):
        bound = _bound_names(line)
        if bound is not None and not bound & used:
            continue
        node = ast.parse(line).body[0]
        if root is not None and isinstance(node, (ast.Import, ast.ImportFrom)) and not getattr(node, "level", 0):
            top = _top_module(node)[0]
            if top in local_packages:
                missing = _missing_project_names(node, root)
                if missing:
                    raise GeneratedCodeError(
                        f"import de algo que não existe no projeto: {', '.join(missing)}"
                    )
        kept.append(line)
    return kept


def undefined_names(function: ast.FunctionDef, imports: list[str], framework: str) -> list[str]:
    """Nomes lidos no teste que não vêm de import, parâmetro, atribuição ou builtins.

    Aproximação conservadora (ignora escopos aninhados): só pega nomes que não
    são definidos em lugar nenhum, como uma classe inventada ou um módulo sem import.
    """
    defined = set(dir(builtins))
    if framework == "playwright":
        defined.add("BASE_URL")
    for line in imports:
        names = _bound_names(line)
        if names is None:
            return []
        defined |= names
    for node in ast.walk(function):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            defined.add(node.id)
        elif isinstance(node, ast.arg):
            defined.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            defined.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            defined |= set(node.names)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            defined.add(node.name)
    return sorted(_loaded_names(function) - defined)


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


# Nome do pacote no PyPI -> nome do módulo importável, quando são diferentes.
DISTRIBUTION_MODULES = {
    "pysocks": "socks",
    "python-multipart": "multipart",
    "psycopg2-binary": "psycopg2",
    "pyyaml": "yaml",
    "beautifulsoup4": "bs4",
    "pillow": "PIL",
    "python-dotenv": "dotenv",
    "scikit-learn": "sklearn",
    "python-dateutil": "dateutil",
}
REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def _module_for(requirement: str) -> str | None:
    match = REQUIREMENT_NAME.match(requirement)
    if not match:
        return None
    name = match.group(1).lower()
    return DISTRIBUTION_MODULES.get(name, name.replace("-", "_").replace(".", "_"))


def declared_dependencies(root: Path) -> set[str]:
    """Módulos das dependências declaradas pelo próprio projeto analisado.

    Lê requirements*.txt e pyproject.toml (PEP 621 e Poetry). Os testes de um
    projeto usam as bibliotecas dele (ex.: um ORM); módulos proibidos continuam
    bloqueados mesmo se declarados.
    """
    requirements: list[str] = []
    for path in sorted(root.glob("requirements*.txt")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        requirements += [line for line in lines if line.strip() and not line.lstrip().startswith(("#", "-"))]
    try:
        pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        pyproject = {}
    project = pyproject.get("project", {})
    requirements += [r for r in project.get("dependencies", []) if isinstance(r, str)]
    for group in project.get("optional-dependencies", {}).values():
        requirements += [r for r in group if isinstance(r, str)]
    poetry = pyproject.get("tool", {}).get("poetry", {})
    for key in ("dependencies", "dev-dependencies"):
        requirements += [name for name in poetry.get(key, {}) if name.lower() != "python"]
    for group in poetry.get("group", {}).values():
        requirements += list(group.get("dependencies", {}))
    modules = {m for r in requirements if (m := _module_for(r))}
    return modules - FORBIDDEN_MODULES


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
            limit = current_profile().input(MAX_CLASS_CONTEXT_BYTES)
            if len(encoded) > limit:
                text = encoded[:limit].decode("utf-8", errors="ignore") + "\n# [...]"
            return f"class {class_name}:\n    {text}"
    return None


MAX_TEST_CONTEXT_BYTES = 1800
API_TEST_MARKERS = ("TestClient", "AsyncClient", "lifespan", "ASGITransport")


def _excerpt(root: Path, relative: str, limit: int) -> str | None:
    try:
        text = (root / relative).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    text = RepositoryInspector.redact_secrets(text)
    encoded = text.encode("utf-8")
    if len(encoded) > limit:
        text = encoded[:limit].decode("utf-8", errors="ignore") + "\n# [...]"
    return f"# arquivo: {relative}\n{text}"


def project_test_context(root: Path, unit: dict[str, Any], test_files: list[str]) -> str | None:
    """Como o próprio projeto escreve testes: conftest.py e um teste existente.

    Sem isso o modelo ignora o padrão da casa (ex.: o banco só é criado no
    lifespan da aplicação, que um TestClient sem `with` não executa).
    """
    candidates = [f for f in test_files if f.endswith(".py") and not f.startswith("tests/generated/")]
    conftests = sorted((f for f in candidates if f.rsplit("/", 1)[-1] == "conftest.py"), key=len)
    module = unit["file"].removesuffix(".py").replace("/", ".")

    def score(relative: str) -> int:
        try:
            text = (root / relative).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return -1
        points = 3 if relative in unit.get("existing_test_references", []) else 0
        points += 2 if module in text else 0
        if unit["kind"] == "route":
            points += 2 if any(marker in text for marker in API_TEST_MARKERS) else 0
        return points

    tests = [f for f in candidates if f not in conftests]
    ranked = sorted(tests, key=lambda f: (-score(f), f))
    parts: list[str] = []
    budget = current_profile().input(MAX_TEST_CONTEXT_BYTES)
    for relative in conftests[:1] + ranked[:1]:
        excerpt = _excerpt(root, relative, budget // (2 if not parts else 1))
        if excerpt:
            parts.append(excerpt)
            budget -= len(excerpt.encode("utf-8"))
        if budget <= 200:
            break
    return "\n\n".join(parts) or None
