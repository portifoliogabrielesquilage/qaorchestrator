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


def _route(decorators: list[ast.expr]) -> str | None:
    for decorator in decorators:
        if (
            isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Attribute)
            and decorator.func.attr in HTTP_METHODS
            and decorator.args
            and isinstance(decorator.args[0], ast.Constant)
            and isinstance(decorator.args[0].value, str)
        ):
            return f"{decorator.func.attr.upper()} {decorator.args[0].value}"
    return None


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
    truncated = len(encoded) > MAX_SNIPPET_BYTES
    if truncated:
        text = encoded[:MAX_SNIPPET_BYTES].decode("utf-8", errors="ignore") + "\n# [...trecho truncado...]"
    return text, truncated, redacted


def _is_public(name: str) -> bool:
    return not name.startswith("_")


def _collect(tree: ast.Module, source: str, file: str, include_private: bool) -> list[CodeUnit]:
    units: list[CodeUnit] = []

    def add(node: ast.FunctionDef | ast.AsyncFunctionDef, owner: str | None) -> None:
        route = _route(node.decorator_list)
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
        units.extend(_collect(tree, source, relative, include_private))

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
