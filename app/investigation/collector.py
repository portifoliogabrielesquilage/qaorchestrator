"""Coleta determinística de contexto para o Bug Investigator.

A partir do relato da falha (descrição, saída de teste, log), encontra os
arquivos e linhas do repositório citados, extrai trechos de código numerados e
consulta o histórico Git dos arquivos envolvidos. Nada aqui chama o modelo nem
executa código do repositório.
"""

import ast
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.repositories.git_files import safe_git_env
from app.repositories.inspector import RepositoryInspector
from app.test_design.units import extract_units
from app.core.llm import current_profile

MAX_DESCRIPTION_BYTES = 1_500
MAX_TEST_OUTPUT_BYTES = 2_000
MAX_LOGS_BYTES = 2_000
MAX_CODE_BYTES = 4_500
MAX_EXCERPT_BYTES = 1_500
MAX_EXCERPTS = 5
MAX_EXCERPT_LINES = 60
CONTEXT_LINES = 12
MAX_COMMITS_PER_FILE = 5
GIT_TIMEOUT_SECONDS = 10

ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# Python: File "app/x.py", line 42, in func
TRACEBACK_FRAME = re.compile(r'File "(?P<path>[^"\n]+)", line (?P<line>\d+)(?:, in (?P<func>[\w<>.]+))?')
# pytest, linters, outras linguagens: caminho/arquivo.py:42
PATH_LINE = re.compile(
    r"(?<![\w/.-])(?P<path>(?:[\w.-]+/)*[\w.-]+\.(?:py|js|ts|tsx|jsx|java|go|rb|php|cs|rs|kt)):(?P<line>\d+)"
)
IDENTIFIER = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b")
ROUTE_IN_TEXT = re.compile(r"(?<![\w])/[A-Za-z0-9_{}./-]+")


@dataclass
class Location:
    file: str
    line: int
    source: str  # "traceback", "caminho:linha" ou "símbolo citado"
    function: str | None = None


@dataclass
class Excerpt:
    id: str
    file: str
    start: int
    end: int
    reason: str
    text: str = field(repr=False)

    def summary(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("text")
        return data


@dataclass
class InvestigationContext:
    failure_text: str
    input_summary: dict[str, Any]
    locations: list[Location]
    unresolved_paths: list[str]
    excerpts: list[Excerpt]
    commits: list[dict[str, str]]
    git_available: bool
    code_budget_exhausted: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "input_summary": self.input_summary,
            "locations": [asdict(location) for location in self.locations],
            "unresolved_paths": self.unresolved_paths,
            "excerpts": [excerpt.summary() for excerpt in self.excerpts],
            "commits": self.commits,
            "git_available": self.git_available,
            "code_budget_exhausted": self.code_budget_exhausted,
        }


_WARNING_NOISE_LINE = re.compile(
    r"(?:DeprecationWarning|PendingDeprecationWarning|UserWarning|FutureWarning|"
    r"-- Docs: https://docs\.pytest\.org|^\s*warnings\.warn\(|^=+ warnings summary =+$)"
)
_FAILURE_ANCHOR = re.compile(
    r"(?:^=+\s*(?:FAILURES|ERRORS)\s*=+$|^FAILED\s+|Traceback \(most recent call last\)|"
    r"\b(?:AssertionError|Exception|Error)\b:|^\s*E\s{2,})",
    re.MULTILINE,
)


def _prioritize_failure_output(text: str, limit: int) -> str:
    """Remove ruído repetitivo de warnings e preserva blocos de falha antes de truncar."""
    lines = text.splitlines()
    filtered: list[str] = []
    omitted_warnings = 0
    for idx, line in enumerate(lines):
        if _WARNING_NOISE_LINE.search(line):
            omitted_warnings += 1
            continue
        # Pula a linha de código logo após um DeprecationWarning quando a anterior foi omitida.
        if omitted_warnings and idx > 0 and _WARNING_NOISE_LINE.search(lines[idx - 1]) and not _FAILURE_ANCHOR.search(line):
            continue
        filtered.append(line)

    compact = "\n".join(filtered).strip()
    if omitted_warnings and compact:
        compact += f"\n[...{omitted_warnings} linha(s) de warning omitida(s)...]"
    if len(compact.encode("utf-8")) <= limit:
        return compact

    # Se ainda exceder o limite, ancora no primeiro bloco de falha/traceback encontrado.
    anchor = _FAILURE_ANCHOR.search(compact)
    if anchor:
        from_anchor = compact[anchor.start():].encode("utf-8")
        if len(from_anchor) <= limit:
            return "[...início omitido...]\n" + from_anchor.decode("utf-8", errors="ignore")
        return "[...início omitido...]\n" + from_anchor[:limit].decode("utf-8", errors="ignore") + "\n[...restante omitido...]"

    return "[...início omitido...]\n" + compact.encode("utf-8")[-limit:].decode("utf-8", errors="ignore")


def clean_input(text: str | None, limit: int, keep: str) -> tuple[str, bool]:
    """Remove cores de terminal, redige segredos e limita o tamanho.

    `keep="tail"` prioriza falhas/tracebacks antes de truncar o início; `"head"` preserva o início.
    """
    if not text:
        return "", False
    text = RepositoryInspector.redact_secrets(ANSI_ESCAPE.sub("", text)).strip()
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text, False
    if keep == "tail":
        return _prioritize_failure_output(text, limit), True
    return encoded[:limit].decode("utf-8", errors="ignore") + "\n[...restante omitido...]", True


def _resolve_path(raw: str, root: Path, files: set[str]) -> str | None:
    """Mapeia um caminho citado na falha para um arquivo do inventário.

    Caminhos absolutos de outra máquina ou de container (ex.: /app/app/x.py)
    são resolvidos pelo sufixo mais longo que identifica um único arquivo.
    Arquivos fora do inventário (bibliotecas, segredos, ignorados) não entram.
    """
    raw = raw.replace("\\", "/").strip()
    candidate = Path(raw)
    if candidate.is_absolute():
        try:
            relative = candidate.resolve().relative_to(root).as_posix()
            if relative in files:
                return relative
        except (ValueError, OSError):
            pass
    elif raw in files:
        return raw
    parts = [p for p in raw.split("/") if p not in {"", "."}]
    if ".." in parts or "site-packages" in parts or "dist-packages" in parts:
        return None
    for size in range(len(parts), 0, -1):
        suffix = "/".join(parts[-size:])
        matches = [f for f in files if f == suffix or f.endswith("/" + suffix)]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            return None
    return None


def find_locations(text: str, root: Path, files: set[str]) -> tuple[list[Location], list[str]]:
    locations: list[Location] = []
    unresolved: list[str] = []
    seen: set[tuple[str, int]] = set()
    frames = list(TRACEBACK_FRAME.finditer(text))
    # No traceback do Python o último quadro é o mais próximo do erro.
    for match in reversed(frames):
        resolved = _resolve_path(match["path"], root, files)
        if resolved is None:
            unresolved.append(match["path"])
            continue
        key = (resolved, int(match["line"]))
        if key not in seen:
            seen.add(key)
            locations.append(Location(resolved, int(match["line"]), "traceback", match["func"]))
    for match in PATH_LINE.finditer(text):
        resolved = _resolve_path(match["path"], root, files)
        if resolved is None:
            unresolved.append(match["path"])
            continue
        key = (resolved, int(match["line"]))
        if key not in seen:
            seen.add(key)
            locations.append(Location(resolved, int(match["line"]), "caminho:linha"))
    return locations, sorted(set(unresolved))


def find_mentioned_symbols(
    text: str, inspector: RepositoryInspector, repository_path: str, limit: int = 4
) -> list[Location]:
    """Sem traceback: funções, classes e rotas do projeto citadas no relato."""
    extraction = extract_units(inspector, repository_path, max_units=500, include_private=True)
    words = set(IDENTIFIER.findall(text))
    routes_in_text = {r.rstrip("/.") for r in ROUTE_IN_TEXT.findall(text)}
    exact: list[Location] = []
    parametrized: list[tuple[str, Location]] = []
    by_name: list[Location] = []
    for unit in extraction.units:
        name = unit.symbol.split(".")[-1]
        location = Location(unit.file, unit.line_start, "símbolo citado", unit.symbol)
        route_path = unit.route.split(" ", 1)[1] if unit.route else None
        if route_path and route_path not in {"", "/"}:
            if route_path in routes_in_text:
                exact.append(location)
                continue
            # /api/items/{item_id} casa com /api/items/42 citado no relato.
            pattern = re.compile(
                "^" + re.sub(r"\\\{[^/]+?\\\}", "[^/]+", re.escape(route_path)) + "$"
            )
            matched = next((r for r in routes_in_text if pattern.match(r)), None)
            if matched:
                parametrized.append((matched, location))
                continue
        # Nomes curtos ou genéricos geram falso positivo; exige nome composto.
        if name in words and ("_" in name or any(c.isupper() for c in name[1:])):
            by_name.append(location)
    # Rota exata vence a parametrizada: /api/x/import é a rota "import",
    # não /api/x/{id} com id="import".
    exact_paths = routes_in_text & {
        u.route.split(" ", 1)[1] for u in extraction.units if u.route
    }
    parametrized = [loc for path, loc in parametrized if path not in exact_paths]
    found: list[Location] = []
    for location in [*exact, *parametrized, *by_name]:
        if location not in found:
            found.append(location)
    return found[:limit]


def _enclosing_range(source: str, line: int) -> tuple[int, int] | None:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    best: tuple[int, int] | None = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            end = node.end_lineno or node.lineno
            if start <= line <= end and (best is None or end - start < best[1] - best[0]):
                best = (start, end)
    return best


def build_excerpts(root: Path, locations: list[Location]) -> tuple[list[Excerpt], bool]:
    excerpts: list[Excerpt] = []
    profile = current_profile()
    budget = profile.input(MAX_CODE_BYTES)
    max_lines = profile.input(MAX_EXCERPT_LINES)
    exhausted = False
    for location in locations:
        if len(excerpts) >= profile.batch(MAX_EXCERPTS):
            exhausted = True
            break
        if any(e.file == location.file and e.start <= location.line <= e.end for e in excerpts):
            continue
        try:
            source = (root / location.file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        lines = source.splitlines()
        if not 1 <= location.line <= max(len(lines), 1):
            continue
        span = _enclosing_range(source, location.line) if location.file.endswith(".py") else None
        start, end = span or (location.line - CONTEXT_LINES, location.line + CONTEXT_LINES)
        if end - start + 1 > max_lines:
            if location.source == "símbolo citado":
                # A linha é a da definição: o corpo vem depois dela.
                start, end = location.line, location.line + max_lines - 1
            else:
                half = max_lines // 2
                start, end = location.line - half, location.line + half
        start, end = max(start, 1), min(end, len(lines))
        numbered = "\n".join(f"{n:>5} | {lines[n - 1]}" for n in range(start, end + 1))
        text = RepositoryInspector.redact_secrets(numbered)
        encoded = text.encode("utf-8")
        limit = min(profile.input(MAX_EXCERPT_BYTES), budget)
        if limit < 200:
            exhausted = True
            break
        if len(encoded) > limit:
            text = encoded[:limit].decode("utf-8", errors="ignore").rsplit("\n", 1)[0]
            end = start + text.count("\n")
        budget -= len(text.encode("utf-8"))
        reason = f"{location.source}, linha {location.line}"
        excerpts.append(Excerpt(f"C{len(excerpts) + 1}", location.file, start, end, reason, text))
    return excerpts, exhausted


def git_history(root: Path, files: list[str]) -> tuple[list[dict[str, str]], bool]:
    """Commits recentes que tocaram os arquivos (somente leitura).

    A configuração do próprio repositório pode mandar o git executar programas
    (ex.: gpg ao mostrar assinaturas, pager): tudo isso é desligado. Autor não é
    coletado (dado pessoal desnecessário para a investigação).
    """
    git = shutil.which("git")
    if git is None or not (root / ".git").exists() or not files:
        return [], False
    env = safe_git_env()
    commits: dict[str, dict[str, Any]] = {}
    for file in files:
        command = [
            git, "--no-pager",
            "-c", "log.showSignature=false", "-c", "core.fsmonitor=false", "-c", "core.pager=cat",
            "log", "--no-show-signature", "--no-ext-diff", "--no-textconv",
            f"-n{MAX_COMMITS_PER_FILE}", "--date=short", "--format=%h%x1f%ad%x1f%s", "--", file,
        ]
        try:
            result = subprocess.run(
                command, cwd=root, env=env, capture_output=True, text=True,
                timeout=GIT_TIMEOUT_SECONDS, check=False, stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode != 0:
            continue
        for line in result.stdout.splitlines():
            parts = line.split("\x1f")
            if len(parts) != 3:
                continue
            short_hash, date, subject = parts
            entry = commits.setdefault(
                short_hash,
                {"hash": short_hash, "date": date, "subject": RepositoryInspector.redact_secrets(subject)[:200], "files": []},
            )
            entry["files"].append(file)
    ordered = sorted(commits.values(), key=lambda c: c["date"], reverse=True)
    return [{**c, "files": ", ".join(c["files"])} for c in ordered], True


def collect_context(
    inspector: RepositoryInspector,
    repository_path: str,
    description: str | None,
    test_output: str | None,
    logs: str | None,
) -> InvestigationContext:
    root = inspector.validate_path(repository_path)
    inventory = inspector.inspect(str(root), max_files=1000)
    files = {item.path for item in inventory.files}

    profile = current_profile()
    description_text, description_cut = clean_input(description, profile.input(MAX_DESCRIPTION_BYTES), "head")
    output_text, output_cut = clean_input(test_output, profile.input(MAX_TEST_OUTPUT_BYTES), "tail")
    logs_text, logs_cut = clean_input(logs, profile.input(MAX_LOGS_BYTES), "tail")
    if not (description_text or output_text or logs_text):
        raise ValueError("Informe ao menos um dos campos: description, test_output ou logs.")

    parts = []
    if description_text:
        parts.append(f"### Descrição\n{description_text}")
    if output_text:
        parts.append(f"### Saída do teste\n{output_text}")
    if logs_text:
        parts.append(f"### Log\n{logs_text}")
    failure_text = "\n\n".join(parts)

    locations, unresolved = find_locations(f"{output_text}\n{logs_text}\n{description_text}", root, files)
    if not locations:
        locations = find_mentioned_symbols(failure_text, inspector, str(root))
    excerpts, exhausted = build_excerpts(root, locations)
    commits, git_available = git_history(root, list(dict.fromkeys(e.file for e in excerpts)))
    return InvestigationContext(
        failure_text=failure_text,
        input_summary={
            "description_truncated": description_cut,
            "test_output_truncated": output_cut,
            "logs_truncated": logs_cut,
        },
        locations=locations,
        unresolved_paths=unresolved[:20],
        excerpts=excerpts,
        commits=commits[:10],
        git_available=git_available,
        code_budget_exhausted=exhausted,
    )
