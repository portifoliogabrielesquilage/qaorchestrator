"""Seleção, leitura e divisão dos arquivos do projeto em pedaços para o modelo.

Tudo aqui é determinístico. Os limites ficam em ``ChunkLimits`` para que os
perfis por modelo (etapa 3) possam ajustá-los sem mexer no agente.
"""

from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from app.repositories.inspector import RepositoryInspector
from app.core.llm.profiles import ModelProfile


@dataclass(frozen=True)
class ChunkLimits:
    # Valores calibrados para qwen3:4b-instruct em CPU (contexto de 4.096 tokens).
    max_chunk_chars: int = 3_500
    max_line_chars: int = 300
    max_file_bytes: int = 200_000


DEFAULT_LIMITS = ChunkLimits()


def chunk_limits_for(profile: ModelProfile) -> ChunkLimits:
    """Pedaços maiores para modelos com mais contexto (perfil pequeno = valores acima)."""
    return ChunkLimits(max_chunk_chars=profile.input(DEFAULT_LIMITS.max_chunk_chars))

SOURCE_SUFFIXES = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".kt", ".go", ".rs", ".rb", ".php",
    ".cs", ".swift", ".scala", ".c", ".h", ".cpp", ".hpp", ".sql", ".sh",
}
DOC_SUFFIXES = {".md", ".rst", ".txt", ".adoc"}
CONFIG_SUFFIXES = {".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".json"}
DEPENDENCY_NAMES = {
    "pyproject.toml", "setup.py", "setup.cfg", "pipfile", "package.json", "go.mod",
    "cargo.toml", "pom.xml", "build.gradle", "build.gradle.kts", "gemfile", "composer.json",
}
CONFIG_NAMES = {"dockerfile", "makefile", "procfile", ".env.example", ".env.sample", ".dockerignore"}
# Arquivos gerados: grandes e sem valor para a análise.
SKIPPED_NAMES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "pipfile.lock",
    "cargo.lock", "composer.lock", "uv.lock", ".coverage",
}

# Ordem em que as categorias entram quando o limite de pedaços corta a análise:
# o que diz mais sobre o projeto por byte vem primeiro.
CATEGORY_ORDER = ("dependencias", "configuracao", "readme", "codigo", "testes", "documentacao")


def categorize(relative: str) -> str | None:
    """Categoria do arquivo, ou None para ignorar (binário, gerado, desconhecido)."""
    path = PurePosixPath(relative)
    name = path.name.lower()
    suffix = path.suffix.lower()
    if name in SKIPPED_NAMES:
        return None
    if name in DEPENDENCY_NAMES or (name.startswith("requirements") and suffix == ".txt"):
        return "dependencias"
    if RepositoryInspector._looks_like_test(Path(relative)) or "tests" in path.parts[:-1]:
        return "testes" if suffix in SOURCE_SUFFIXES else None
    if suffix in SOURCE_SUFFIXES:
        return "codigo"
    if name.startswith("readme"):
        return "readme"
    if suffix in DOC_SUFFIXES:
        return "documentacao"
    if name in CONFIG_NAMES or name.startswith("docker-compose") or suffix in CONFIG_SUFFIXES:
        return "configuracao"
    return None


@dataclass
class Segment:
    file: str
    category: str
    start: int
    end: int
    lines: list[str]  # texto mostrado ao modelo, já redigido e sem o número da linha

    def render(self) -> str:
        numbered = "\n".join(f"{self.start + i}: {line}" for i, line in enumerate(self.lines))
        return f"### {self.file} (linhas {self.start}-{self.end}; {self.category})\n{numbered}"

    def line_text(self, line: int) -> str | None:
        if self.start <= line <= self.end:
            return self.lines[line - self.start]
        return None


@dataclass
class Chunk:
    index: int
    segments: list[Segment] = field(default_factory=list)

    @property
    def files(self) -> list[str]:
        return list(dict.fromkeys(s.file for s in self.segments))

    def render(self) -> str:
        return "\n\n".join(segment.render() for segment in self.segments)

    def size(self) -> int:
        return len(self.render())


@dataclass
class ProjectFile:
    path: str
    category: str
    lines: list[str]


def read_project_files(
    root: Path,
    relative_paths: list[str],
    limits: ChunkLimits = DEFAULT_LIMITS,
) -> tuple[list[ProjectFile], dict[str, str]]:
    """Lê os arquivos analisáveis, já redigidos. Devolve também os pulados e o motivo."""
    files: list[ProjectFile] = []
    skipped: dict[str, str] = {}
    for relative in relative_paths:
        category = categorize(relative)
        if category is None:
            continue
        path = root / relative
        try:
            if path.is_symlink() or not path.is_file():
                continue
            if path.stat().st_size > limits.max_file_bytes:
                skipped[relative] = "arquivo grande demais"
                continue
            raw = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            skipped[relative] = "não é texto UTF-8"
            continue
        except OSError:
            skipped[relative] = "não foi possível ler"
            continue
        if not raw.strip():
            continue
        text = RepositoryInspector.redact_secrets(raw)
        lines = [
            line if len(line) <= limits.max_line_chars else line[: limits.max_line_chars] + " …"
            for line in text.splitlines()
        ]
        files.append(ProjectFile(path=relative, category=category, lines=lines))
    files.sort(key=lambda f: (CATEGORY_ORDER.index(f.category), f.path))
    return files, skipped


def build_chunks(files: list[ProjectFile], limits: ChunkLimits = DEFAULT_LIMITS) -> list[Chunk]:
    """Divide em pedaços de até ``max_chunk_chars``, sem quebrar linhas.

    Arquivos pequenos dividem o mesmo pedaço; arquivos grandes viram vários.
    """
    chunks: list[Chunk] = []
    current = Chunk(index=1)
    budget = limits.max_chunk_chars

    def flush() -> None:
        nonlocal current
        if current.segments:
            chunks.append(current)
            current = Chunk(index=len(chunks) + 1)

    for project_file in files:
        start = 1
        while start <= len(project_file.lines):
            header = len(f"### {project_file.path} (linhas 0000-0000; {project_file.category})\n")
            used = current.size() + (2 if current.segments else 0) + header
            if used >= budget * 0.8 and current.segments:
                flush()
                used = header
            end = start - 1
            for line in project_file.lines[start - 1:]:
                cost = len(f"{end + 1}: {line}\n")
                if used + cost > budget and end >= start:
                    break
                used += cost
                end += 1
            current.segments.append(
                Segment(
                    file=project_file.path,
                    category=project_file.category,
                    start=start,
                    end=end,
                    lines=project_file.lines[start - 1:end],
                )
            )
            start = end + 1
            if start <= len(project_file.lines):
                flush()
    flush()
    return chunks
