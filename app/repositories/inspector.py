from pathlib import Path
import re

from pydantic import BaseModel, Field

from app.core import redaction
from app.core.config import settings
from app.repositories.git_files import git_project_files


class RepositoryAccessError(ValueError):
    """Raised when a repository path is not explicitly authorized."""


class RepositoryFile(BaseModel):
    path: str
    size_bytes: int
    extension: str = ""


class RepositoryInventory(BaseModel):
    root: str
    languages: list[str] = Field(default_factory=list)
    frameworks: list[str] = Field(default_factory=list)
    files: list[RepositoryFile] = Field(default_factory=list)
    test_files: list[str] = Field(default_factory=list)
    git_metadata: dict[str, str | bool | None]
    skipped_files: int = 0
    # Quantidade de arquivos ignorados por motivo, ex.: {"diretório ignorado: .venv": 3301}.
    skipped_breakdown: dict[str, int] = Field(default_factory=dict)
    truncated: bool = False
    # "git": lista do próprio Git (respeita .gitignore; pastas ignoradas nem são
    # percorridas e não entram em skipped_breakdown). "filesystem": varredura
    # das pastas, quando não é um repositório Git ou o git falhou.
    file_listing: str = "filesystem"


class RepositoryContentItem(BaseModel):
    path: str
    content: str
    size_bytes: int
    redacted: bool = False


class RepositoryInspector:
    SENSITIVE_NAMES = {
        ".env",
        ".envrc",
        ".netrc",
        ".pgpass",
        ".npmrc",
        ".pypirc",
        ".htpasswd",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "credentials.json",
        "secrets.json",
    }
    # Variações de .env são sensíveis, exceto modelos sem valores reais.
    ENV_TEMPLATE_NAMES = {".env.example", ".env.sample", ".env.template", ".env.dist"}
    SENSITIVE_SUFFIXES = (
        ".pem", ".key", ".p12", ".pfx", ".crt", ".jks", ".keystore", ".kdbx",
    )
    LANGUAGE_BY_SUFFIX = {
        ".py": "Python",
        ".js": "JavaScript",
        ".jsx": "JavaScript",
        ".ts": "TypeScript",
        ".tsx": "TypeScript",
        ".java": "Java",
        ".go": "Go",
        ".rs": "Rust",
        ".rb": "Ruby",
        ".php": "PHP",
        ".cs": "C#",
        ".ex": "Elixir",
        ".exs": "Elixir",
    }
    FRAMEWORK_MARKERS = {
        "fastapi": "FastAPI",
        "django": "Django",
        "flask": "Flask",
        "package.json": "Node.js",
        "playwright.config.ts": "Playwright",
        "pytest.ini": "Pytest",
        "pyproject.toml": "Python project configuration",
        "pom.xml": "Maven",
        "build.gradle": "Gradle",
        "build.gradle.kts": "Gradle",
        "go.mod": "Go",
        "Cargo.toml": "Cargo",
        "mix.exs": "Elixir/Mix",
        "Gemfile": "Ruby/Bundler",
    }
    READABLE_SUFFIXES = {
        ".md", ".rst", ".txt", ".toml", ".yaml", ".yml", ".json", ".xml", ".ini",
        ".cfg", ".conf", ".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".go", ".rs",
        ".rb", ".php", ".cs", ".ex", ".exs", ".csproj", ".sln", ".lock",
    }
    REDACTED = redaction.REDACTED
    # Atribuições cujo nome de chave contém um termo sensível, em qualquer posição
    # da linha: TOKEN=x, OPENAI_API_KEY=x, "api_key": "x", password="x".
    SECRET_ASSIGNMENT_PATTERN = re.compile(
        r"""(?ix)
        (?P<key>[\w.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|apikey
            |private[_-]?key|access[_-]?key|credential)[\w.-]*)
        (?P<sep>["']?\s*(?::\s*[\w.\[\], |]+?\s*)?[:=](?!=)\s*)
        (?:(?P<quote>["'])(?P<quoted>[^"'\n]*)(?P=quote)
          |(?P<bare>[^\s"',;)}\]]+))
        """
    )
    # Formatos compartilhados com o envio ao modelo (app/core/redaction.py).
    URL_CREDENTIAL_PATTERN = redaction.URL_CREDENTIAL_PATTERN
    KNOWN_TOKEN_PATTERNS = redaction.KNOWN_TOKEN_PATTERNS
    # Valores que não são segredos (limites, flags), evitando redação excessiva.
    NON_SECRET_VALUE = re.compile(r"(?i)^(?:-?\d+(?:\.\d+)?|true|false|none|null)?$")

    def __init__(self, allowed_roots: list[Path] | None = None) -> None:
        self.allowed_roots = [
            root.expanduser().resolve()
            for root in (allowed_roots or self._configured_roots())
        ]

    @staticmethod
    def _configured_roots() -> list[Path]:
        return [
            Path(value)
            for value in settings.REPOSITORY_ALLOWED_ROOTS.split(":")
            if value.strip()
        ]

    def inspect(self, repository_path: str, max_files: int | None = None) -> RepositoryInventory:
        root = self._validate_path(repository_path)
        languages: set[str] = set()
        frameworks: set[str] = set()
        files: list[RepositoryFile] = []
        test_files: list[str] = []
        skipped_files = 0
        skipped_breakdown: dict[str, int] = {}
        truncated = False
        nested_cache: dict[Path, bool] = {}
        candidates, file_listing = self._candidate_paths(root)

        for path in candidates:
            if path.is_symlink() or not path.is_file():
                continue
            reason = self._skip_reason(path, root)
            if reason is None and (nested := self._nested_repository(path, root, nested_cache)):
                reason = f"repositório Git aninhado: {nested}"
            if reason:
                skipped_files += 1
                skipped_breakdown[reason] = skipped_breakdown.get(reason, 0) + 1
                continue
            if max_files is not None and len(files) >= max_files:
                truncated = True
                break

            relative = path.relative_to(root).as_posix()
            extension = path.suffix.lower()
            if extension in self.LANGUAGE_BY_SUFFIX:
                languages.add(self.LANGUAGE_BY_SUFFIX[extension])
            if path.name in self.FRAMEWORK_MARKERS:
                frameworks.add(self.FRAMEWORK_MARKERS[path.name])
            if self._looks_like_test(path):
                test_files.append(relative)
            files.append(
                RepositoryFile(
                    path=relative,
                    size_bytes=path.stat().st_size,
                    extension=extension,
                )
            )

        return RepositoryInventory(
            root=str(root),
            languages=sorted(languages),
            frameworks=sorted(frameworks),
            files=files,
            test_files=sorted(test_files),
            git_metadata=self._git_metadata(root),
            skipped_files=skipped_files,
            skipped_breakdown=dict(sorted(skipped_breakdown.items(), key=lambda item: -item[1])),
            truncated=truncated,
            file_listing=file_listing,
        )

    def read_controlled_content(
        self,
        repository_path: str,
        max_total_bytes: int = 12_000,
        max_file_bytes: int = 4_000,
    ) -> list[RepositoryContentItem]:
        root = self._validate_path(repository_path)
        content_items: list[RepositoryContentItem] = []
        total_bytes = 0
        nested_cache: dict[Path, bool] = {}
        candidates, _ = self._candidate_paths(root)

        for path in candidates:
            if (
                path.is_symlink()
                or not path.is_file()
                or self._is_sensitive(path)
                or self._is_ignored_directory(path, root)
                or self._nested_repository(path, root, nested_cache)
                or not self._is_controlled_content_candidate(path, root)
            ):
                continue
            size = path.stat().st_size
            if size > max_file_bytes or total_bytes + size > max_total_bytes:
                continue
            try:
                raw = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            sanitized = self.redact_secrets(raw)
            content_items.append(
                RepositoryContentItem(
                    path=path.relative_to(root).as_posix(),
                    content=sanitized,
                    size_bytes=size,
                    redacted=sanitized != raw,
                )
            )
            total_bytes += size
        return content_items

    @classmethod
    def redact_secrets(cls, text: str) -> str:
        def replace_assignment(match: re.Match[str]) -> str:
            quote = match.group("quote") or ""
            value = match.group("quoted") if quote else match.group("bare")
            if cls.NON_SECRET_VALUE.match(value.strip()):
                return match.group(0)
            return f"{match.group('key')}{match.group('sep')}{quote}{cls.REDACTED}{quote}"

        redacted = cls.URL_CREDENTIAL_PATTERN.sub(
            lambda m: f"{m.group('prefix')}{cls.REDACTED}{m.group('suffix')}", text
        )
        for pattern in cls.KNOWN_TOKEN_PATTERNS:
            redacted = pattern.sub(cls.REDACTED, redacted)
        return cls.SECRET_ASSIGNMENT_PATTERN.sub(replace_assignment, redacted)

    @staticmethod
    def chunk_content(
        content_items: list[RepositoryContentItem], max_batch_bytes: int = 6_000
    ) -> list[list[RepositoryContentItem]]:
        batches: list[list[RepositoryContentItem]] = []
        current: list[RepositoryContentItem] = []
        current_size = 0
        for item in content_items:
            item_size = len(item.content.encode("utf-8"))
            if current and current_size + item_size > max_batch_bytes:
                batches.append(current)
                current = []
                current_size = 0
            current.append(item)
            current_size += item_size
        if current:
            batches.append(current)
        return batches

    @classmethod
    def _is_controlled_content_candidate(cls, path: Path, root: Path) -> bool:
        if path.suffix.lower() not in cls.READABLE_SUFFIXES:
            return False
        source_suffixes = {".py", ".js", ".ts", ".java", ".go", ".rs", ".rb", ".php", ".cs"}
        if path.suffix.lower() not in source_suffixes:
            return True
        return cls._looks_like_test(path) or "tests" in path.relative_to(root).parts

    @staticmethod
    def _git_metadata(root: Path) -> dict[str, str | bool | None]:
        git_path = root / ".git"
        if not git_path.exists():
            return {
                "is_git_repository": False,
                "head_ref": None,
                "head_commit": None,
            }

        head_path = git_path / "HEAD" if git_path.is_dir() else None
        if head_path is None or not head_path.is_file():
            return {
                "is_git_repository": True,
                "head_ref": None,
                "head_commit": None,
            }
        try:
            head = head_path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return {
                "is_git_repository": True,
                "head_ref": None,
                "head_commit": None,
            }
        if head.startswith("ref: "):
            ref = head[5:]
            commit_path = git_path / ref
            commit = None
            if commit_path.is_file():
                try:
                    commit = commit_path.read_text(encoding="utf-8").strip()
                except (OSError, UnicodeDecodeError):
                    commit = None
            return {
                "is_git_repository": True,
                "head_ref": ref,
                "head_commit": commit,
            }
        return {
            "is_git_repository": True,
            "head_ref": None,
            "head_commit": head or None,
        }

    def validate_path(self, repository_path: str) -> Path:
        """Valida o caminho contra a allowlist e retorna a raiz resolvida."""
        return self._validate_path(repository_path)

    def _validate_path(self, repository_path: str) -> Path:
        candidate = Path(repository_path).expanduser()
        if not candidate.exists() or not candidate.is_dir():
            raise RepositoryAccessError("O caminho deve ser um diretório existente.")
        resolved = candidate.resolve()
        if not any(resolved == root or root in resolved.parents for root in self.allowed_roots):
            raise RepositoryAccessError("O diretório não está na allowlist autorizada.")
        return resolved

    @classmethod
    def _is_sensitive(cls, path: Path) -> bool:
        name = path.name.lower()
        if name in cls.ENV_TEMPLATE_NAMES:
            return False
        return (
            name in cls.SENSITIVE_NAMES
            or name.startswith(".env.")
            or name.endswith(cls.SENSITIVE_SUFFIXES)
            or any(token in name for token in ("secret", "credential", "private_key"))
        )

    IGNORED_DIRECTORIES = {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".tox",
        "dist",
        "build",
    }

    @classmethod
    def _ignored_directory_name(cls, path: Path, root: Path) -> str | None:
        for part in path.relative_to(root).parts[:-1]:
            if part in cls.IGNORED_DIRECTORIES:
                return part
        return None

    @classmethod
    def _is_ignored_directory(cls, path: Path, root: Path) -> bool:
        return any(part in cls.IGNORED_DIRECTORIES for part in path.relative_to(root).parts)

    @staticmethod
    def _candidate_paths(root: Path) -> tuple[list[Path], str]:
        """Arquivos a considerar: a lista do Git quando houver, senão a varredura das pastas."""
        tracked = git_project_files(root)
        if tracked is not None:
            return [root / relative for relative in tracked], "git"
        return sorted(root.rglob("*")), "filesystem"

    @staticmethod
    def _nested_repository(path: Path, root: Path, cache: dict[Path, bool]) -> str | None:
        """Subpasta com o próprio ``.git`` (outro projeto dentro deste), ou None.

        Ex.: uma cópia de outro repositório largada dentro do projeto. Não faz
        parte dele e só polui inventário, análise, varredura e desenho de testes.
        ``.git`` como arquivo (submódulo, worktree) também conta.
        """
        current = root
        for part in path.relative_to(root).parts[:-1]:
            current = current / part
            if current not in cache:
                cache[current] = (current / ".git").exists()
            if cache[current]:
                return current.relative_to(root).as_posix()
        return None

    @classmethod
    def _skip_reason(cls, path: Path, root: Path) -> str | None:
        """Motivo pelo qual o arquivo é ignorado, ou None. Nomes sensíveis não são expostos."""
        directory = cls._ignored_directory_name(path, root)
        if directory:
            return f"diretório ignorado: {directory}"
        if cls._is_ignored_directory(path, root):
            return "diretório ignorado"
        if cls._is_sensitive(path):
            return "arquivo sensível (segredos, chaves ou credenciais)"
        return None

    @staticmethod
    def _looks_like_test(path: Path) -> bool:
        name = path.name.lower()
        posix = path.as_posix().lower()
        return (
            name.startswith("test_")
            or name.endswith(("_test.py", "_test.go", "_test.exs", "_test.rb", "_spec.rb", "test.java", "tests.java", "test.cs", "tests.cs"))
            or path.name.endswith("IT.java")
            or ".test." in name
            or ".spec." in name
            or "/tests/" in posix
            or "/test/" in posix
            or "/spec/" in posix
            or "/__tests__/" in posix
        )
