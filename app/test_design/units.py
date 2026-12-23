"""Extração determinística de unidades testáveis a partir do código Python.

Uma unidade é um endpoint da API, uma função pública ou um método público. Os
comportamentos são inferidos do código e não equivalem a requisitos confirmados.
"""

import ast
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.repositories.inspector import RepositoryInspector
from app.core.llm import current_profile

HTTP_METHODS = {"get", "post", "put", "patch", "delete"}
MAX_SNIPPET_BYTES = 1_500
MAX_SOURCE_FILE_BYTES = 200_000


@dataclass
class CodeUnit:
    id: str
    kind: str  # "route" | "function" | "method"
    file: str
    symbol: str
    line_start: int
    line_end: int
    signature: str
    route: str | None = None
    docstring: str | None = None
    snippet: str = ""
    snippet_truncated: bool = False
    redacted: bool = False
    existing_test_references: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def covered_by_existing_tests(self) -> bool:
        return bool(self.existing_test_references)


@dataclass
class ExtractionResult:
    units: list[CodeUnit]
    total_units_found: int
    files_analyzed: list[str]
    files_skipped: dict[str, str]
    unsupported_files: int


def _route_decorator(decorators: list[ast.expr]) -> tuple[str | None, str, str] | None:
    """(variável do router, MÉTODO, caminho) do decorador de rota, se houver."""
    for decorator in decorators:
        if (
            isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Attribute)
            and decorator.func.attr in HTTP_METHODS
            and decorator.args
            and isinstance(decorator.args[0], ast.Constant)
            and isinstance(decorator.args[0].value, str)
        ):
            owner = decorator.func.value
            variable = owner.id if isinstance(owner, ast.Name) else None
            return variable, decorator.func.attr.upper(), decorator.args[0].value
    return None


def _route(decorators: list[ast.expr], prefixes: dict[tuple[str, str], str] | None = None, file: str = "") -> str | None:
    found = _route_decorator(decorators)
    if not found:
        return None
    variable, method, path = found
    prefix = (prefixes or {}).get((file, variable or ""), "")
    return f"{method} {prefix}{path}"


def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{prefix} {node.name}({ast.unparse(node.args)}){returns}"


def _snippet(source: str, node: ast.AST) -> tuple[str, bool, bool]:
    """Retorna (trecho redigido e limitado, truncado?, houve redação?)."""
    segment = ast.get_source_segment(source, node) or ""
    text = RepositoryInspector.redact_secrets(segment)
    redacted = text != segment
    encoded = text.encode("utf-8")
    limit = current_profile().input(MAX_SNIPPET_BYTES)
    truncated = len(encoded) > limit
    if truncated:
        text = encoded[:limit].decode("utf-8", errors="ignore") + "\n# [...trecho truncado...]"
    return text, truncated, redacted


def _is_public(name: str) -> bool:
    return not name.startswith("_")


def _collect(
    tree: ast.Module,
    source: str,
    file: str,
    include_private: bool,
    prefixes: dict[tuple[str, str], str] | None = None,
) -> list[CodeUnit]:
    units: list[CodeUnit] = []

    def add(node: ast.FunctionDef | ast.AsyncFunctionDef, owner: str | None) -> None:
        route = _route(node.decorator_list, prefixes, file)
        if not route and not include_private and not _is_public(node.name):
            return
        snippet, truncated, redacted = _snippet(source, node)
        docstring = ast.get_docstring(node)
        units.append(
            CodeUnit(
                id="",
                kind="route" if route else ("method" if owner else "function"),
                file=file,
                symbol=f"{owner}.{node.name}" if owner else node.name,
                line_start=node.lineno,
                line_end=node.end_lineno or node.lineno,
                signature=_signature(node),
                route=route,
                docstring=docstring.splitlines()[0] if docstring else None,
                snippet=snippet,
                snippet_truncated=truncated,
                redacted=redacted,
            )
        )

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            add(node, None)
        elif isinstance(node, ast.ClassDef) and (include_private or _is_public(node.name)):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    add(item, node.name)
    return units


def _module_file(root: Path, module: str) -> str | None:
    base = module.replace(".", "/")
    for candidate in (f"{base}.py", f"{base}/__init__.py"):
        if (root / candidate).is_file():
            return candidate
    return None


def _current_package(file: str) -> list[str]:
    parts = file.removesuffix(".py").split("/")
    return parts[:-1]


def _absolute_module(file: str, node: ast.ImportFrom) -> str:
    if not node.level:
        return node.module or ""
    package = _current_package(file)
    package = package[: len(package) - (node.level - 1)] if node.level > 1 else package
    return ".".join([*package, *([node.module] if node.module else [])])


def _string_constants(trees: dict[str, ast.Module]) -> dict[str, set[str]]:
    """Nome -> valores de texto atribuídos (ex.: `api_prefix: str = "/api"` em Settings)."""
    values: dict[str, set[str]] = {}
    for tree in trees.values():
        for node in ast.walk(tree):
            target, value = None, None
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                target, value = node.target.id, node.value
            elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                target, value = node.targets[0].id, node.value
            if target and isinstance(value, ast.Constant) and isinstance(value.value, str):
                values.setdefault(target, set()).add(value.value)
    return values


def _prefix_value(node: ast.expr | None, constants: dict[str, set[str]]) -> str:
    if node is None:
        return ""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    name = node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else None
    candidates = constants.get(name or "", set())
    # Só usa o valor quando ele é único no projeto; senão o prefixo fica desconhecido.
    return next(iter(candidates)) if len(candidates) == 1 else ""


def router_prefixes(root: Path, python_files: list[str]) -> dict[tuple[str, str], str]:
    """Prefixo completo de cada router FastAPI: (arquivo, variável) -> "/api/dictionaries".

    Soma `APIRouter(prefix=...)` e os `include_router(..., prefix=...)` da cadeia,
    resolvendo imports entre arquivos do projeto. Análise estática e aproximada:
    prefixos que não dá para determinar ficam vazios.
    """
    trees: dict[str, ast.Module] = {}
    for file in python_files:
        try:
            if (root / file).stat().st_size <= MAX_SOURCE_FILE_BYTES:
                trees[file] = ast.parse((root / file).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue
    constants = _string_constants(trees)

    own: dict[tuple[str, str], str] = {}
    parent: dict[tuple[str, str], tuple[tuple[str, str], str]] = {}
    for file, tree in trees.items():
        imported: dict[str, tuple[str, str | None]] = {}  # nome local -> (arquivo, símbolo ou None p/ módulo)
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                module = _absolute_module(file, node)
                for alias in node.names:
                    local = alias.asname or alias.name
                    submodule = _module_file(root, f"{module}.{alias.name}") if module else None
                    if submodule:
                        imported[local] = (submodule, None)
                    elif (target := _module_file(root, module)):
                        imported[local] = (target, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname and (target := _module_file(root, alias.name)):
                        imported[alias.asname] = (target, None)
        for node in tree.body:
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Call)
            ):
                func = node.value.func
                name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
                if name in {"APIRouter", "FastAPI"}:
                    prefix = next((k.value for k in node.value.keywords if k.arg == "prefix"), None)
                    own[(file, node.targets[0].id)] = _prefix_value(prefix, constants)
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "include_router"
                and isinstance(node.func.value, ast.Name)
                and node.args
            ):
                continue
            child_expr = node.args[0]
            child: tuple[str, str] | None = None
            if isinstance(child_expr, ast.Attribute) and isinstance(child_expr.value, ast.Name):
                source = imported.get(child_expr.value.id)
                if source and source[1] is None:
                    child = (source[0], child_expr.attr)
            elif isinstance(child_expr, ast.Name):
                source = imported.get(child_expr.id)
                child = (source[0], source[1] or child_expr.id) if source else (file, child_expr.id)
            if child:
                prefix = next((k.value for k in node.keywords if k.arg == "prefix"), None)
                parent[child] = ((file, node.func.value.id), _prefix_value(prefix, constants))

    resolved: dict[tuple[str, str], str] = {}

    def full(router: tuple[str, str], seen: frozenset = frozenset()) -> str:
        if router in resolved:
            return resolved[router]
        prefix = own.get(router, "")
        if router in parent and router not in seen:
            up, include_prefix = parent[router]
            prefix = full(up, seen | {router}) + include_prefix + prefix
        resolved[router] = prefix
        return prefix

    for router in set(own) | set(parent):
        full(router)
    return resolved


def full_route(root: Path, python_files: list[str], unit: dict[str, Any]) -> str | None:
    """Recalcula a rota completa de uma unidade (desenhos antigos guardam só o caminho do decorador)."""
    if unit.get("kind") != "route":
        return unit.get("route")
    try:
        tree = ast.parse((root / unit["file"]).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return unit.get("route")
    name = unit["symbol"].split(".")[-1]
    prefixes = router_prefixes(root, python_files)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return _route(node.decorator_list, prefixes, unit["file"]) or unit.get("route")
    return unit.get("route")


def _priority(unit: CodeUnit) -> tuple[int, int, str, int]:
    # Endpoints primeiro, depois unidades sem teste existente que as mencione.
    kind_rank = {"route": 0, "function": 1, "method": 2}[unit.kind]
    return (kind_rank, int(unit.covered_by_existing_tests), unit.file, unit.line_start)


def extract_units(
    inspector: RepositoryInspector,
    repository_path: str,
    paths: list[str] | None = None,
    max_units: int = 8,
    include_private: bool = False,
    max_files: int = 500,
) -> ExtractionResult:
    """Lista unidades testáveis de arquivos permitidos pela política da Fase 2."""
    root = inspector.validate_path(repository_path)
    inventory = inspector.inspect(str(root), max_files=max_files)

    selected_prefixes = [p.strip("/").rstrip("/") for p in (paths or [])]
    for prefix in selected_prefixes:
        candidate = (root / prefix).resolve()
        if ".." in Path(prefix).parts or (candidate != root and root not in candidate.parents):
            raise ValueError(f"Caminho fora do repositório: '{prefix}'.")

    test_sources: dict[str, str] = {}
    for test_file in inventory.test_files:
        try:
            test_sources[test_file] = (root / test_file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

    prefixes = router_prefixes(
        root, [f.path for f in inventory.files if f.extension == ".py" and f.path not in inventory.test_files]
    )
    units: list[CodeUnit] = []
    analyzed: list[str] = []
    skipped: dict[str, str] = {}
    unsupported = 0
    for item in inventory.files:
        relative = item.path
        if selected_prefixes and not any(
            relative == prefix or relative.startswith(prefix + "/") for prefix in selected_prefixes
        ):
            continue
        if relative in inventory.test_files:
            continue
        if item.extension != ".py":
            if item.extension in RepositoryInspector.LANGUAGE_BY_SUFFIX:
                unsupported += 1
            continue
        path = root / relative
        if path.is_symlink() or item.size_bytes > MAX_SOURCE_FILE_BYTES:
            skipped[relative] = "link simbólico ou arquivo grande demais"
            continue
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=relative)
        except (OSError, UnicodeDecodeError, SyntaxError) as error:
            skipped[relative] = f"não foi possível analisar ({type(error).__name__})"
            continue
        analyzed.append(relative)
        units.extend(_collect(tree, source, relative, include_private, prefixes))

    for unit in units:
        name = unit.symbol.split(".")[-1]
        pattern = re.compile(rf"\b{re.escape(name)}\b")
        route_path = unit.route.split(" ", 1)[1] if unit.route else None
        unit.existing_test_references = sorted(
            test_file
            for test_file, text in test_sources.items()
            if pattern.search(text) or (route_path and route_path.split("{")[0] in text)
        )

    total = len(units)
    units.sort(key=_priority)
    units = units[:max_units]
    for index, unit in enumerate(units, start=1):
        unit.id = f"U-{index:03d}"
    return ExtractionResult(
        units=units,
        total_units_found=total,
        files_analyzed=analyzed,
        files_skipped=skipped,
        unsupported_files=unsupported,
    )


def batch_units(units: list[CodeUnit], max_batch_bytes: int = 3_000, max_per_batch: int = 3) -> list[list[CodeUnit]]:
    """Agrupa unidades para caber no contexto pequeno do modelo local."""
    batches: list[list[CodeUnit]] = []
    current: list[CodeUnit] = []
    size = 0
    for unit in units:
        unit_size = len(unit.snippet.encode("utf-8")) + len(unit.signature) + 200
        if current and (size + unit_size > max_batch_bytes or len(current) >= max_per_batch):
            batches.append(current)
            current, size = [], 0
        current.append(unit)
        size += unit_size
    if current:
        batches.append(current)
    return batches
