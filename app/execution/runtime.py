"""Detecção determinística de runtime, cache de dependências e montagem Podman."""

import hashlib
import json
import re
import shutil
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.execution.policy import ValidatedCommand


@dataclass(frozen=True)
class RuntimeSpec:
    language: str
    version: str | None
    image: str
    reason: str
    cache_subdir: str = "generic"
    manifest_files: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


_JAVA_XML_VERSION = re.compile(
    r"<(?:java\.version|maven\.compiler\.(?:source|target|release))>\s*(\d+(?:\.\d+)?)\s*</"
)
_GRADLE_JAVA_VERSION = re.compile(
    r"(?:sourceCompatibility|JavaLanguageVersion\.of)\s*(?:=|\()\s*['\"]?(?:VERSION_)?(\d+)"
)
_PY_VERSION = re.compile(r"^\s*(\d+\.\d+)")
_PY_REQUIRES = re.compile(r"requires-python\s*=\s*['\"][><=~^!]*\s*(\d+\.\d+)")
_PY_BUILD_SECTION = re.compile(r"^\s*\[(?:build-system|project|tool\.poetry)\]", re.MULTILINE)
_GO_VERSION = re.compile(r"^\s*go\s+(\d+\.\d+)", re.MULTILINE)
_NODE_ENGINE = re.compile(r"(\d+)")
_CS_TFM = re.compile(r"<TargetFramework>net(\d+\.\d+)</TargetFramework>")

_PYTHON_MANIFESTS = (
    ".python-version",
    "pyproject.toml",
    "requirements.txt",
    "requirements-dev.txt",
    "poetry.lock",
    "uv.lock",
    "setup.py",
)
_NODE_MANIFESTS = ("package-lock.json", "package.json", "yarn.lock", "pnpm-lock.yaml")
_JAVA_MAVEN_MANIFESTS = ("pom.xml",)
_JAVA_GRADLE_MANIFESTS = ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")
_GO_MANIFESTS = ("go.mod", "go.sum")
_RUBY_MANIFESTS = ("Gemfile", "Gemfile.lock")
_ELIXIR_MANIFESTS = ("mix.exs", "mix.lock")


def podman_available() -> bool:
    """Verifica se o binário `podman` está disponível no PATH do host."""
    return shutil.which("podman") is not None


def detect_runtime(root: Path) -> RuntimeSpec | None:
    """Detecta a imagem de container apropriada a partir dos manifestos do repositório."""
    pom = root / "pom.xml"
    if pom.is_file():
        text = _safe_read(pom)
        match = _JAVA_XML_VERSION.search(text)
        version = _normalize_java_major(match.group(1)) if match else "21"
        return RuntimeSpec(
            language="Java",
            version=version,
            image=f"maven:3.9-eclipse-temurin-{version}",
            reason=f"pom.xml detectado (Java {version}).",
            cache_subdir="maven",
            manifest_files=_JAVA_MAVEN_MANIFESTS,
        )

    for gradle_name in ("build.gradle", "build.gradle.kts"):
        gradle = root / gradle_name
        if gradle.is_file():
            text = _safe_read(gradle)
            match = _GRADLE_JAVA_VERSION.search(text)
            version = _normalize_java_major(match.group(1)) if match else "21"
            return RuntimeSpec(
                language="Java",
                version=version,
                image=f"gradle:8-jdk{version}",
                reason=f"{gradle_name} detectado (Java {version}).",
                cache_subdir="gradle",
                manifest_files=_JAVA_GRADLE_MANIFESTS,
            )

    if any((root / name).is_file() for name in ("pyproject.toml", "requirements.txt", "pytest.ini", "setup.py")) or (
        root / ".python-version"
    ).is_file():
        version = _detect_python_version(root) or "3.12"
        return RuntimeSpec(
            language="Python",
            version=version,
            image=f"python:{version}-slim",
            reason=f"Projeto Python detectado (versão {version}).",
            cache_subdir="python",
            manifest_files=_PYTHON_MANIFESTS,
        )

    pkg = root / "package.json"
    if pkg.is_file():
        version = _detect_node_version(pkg) or "20"
        return RuntimeSpec(
            language="Node",
            version=version,
            image=f"node:{version}-slim",
            reason=f"package.json detectado (Node {version}).",
            cache_subdir="node",
            manifest_files=_NODE_MANIFESTS,
        )

    go_mod = root / "go.mod"
    if go_mod.is_file():
        match = _GO_VERSION.search(_safe_read(go_mod))
        version = match.group(1) if match else "1.22"
        return RuntimeSpec(
            language="Go",
            version=version,
            image=f"golang:{version}-alpine",
            reason=f"go.mod detectado (Go {version}).",
            cache_subdir="go",
            manifest_files=_GO_MANIFESTS,
        )

    if (root / "Gemfile").is_file():
        return RuntimeSpec(
            language="Ruby",
            version="3.3",
            image="ruby:3.3-slim",
            reason="Gemfile detectado (Ruby 3.3).",
            cache_subdir="ruby",
            manifest_files=_RUBY_MANIFESTS,
        )

    if (root / "mix.exs").is_file():
        return RuntimeSpec(
            language="Elixir",
            version="1.17",
            image="elixir:1.17-alpine",
            reason="mix.exs detectado (Elixir 1.17).",
            cache_subdir="elixir",
            manifest_files=_ELIXIR_MANIFESTS,
        )

    csproj_files = sorted(root.glob("*.csproj"))
    if csproj_files:
        csproj = csproj_files[0]
        match = _CS_TFM.search(_safe_read(csproj))
        version = match.group(1) if match else "8.0"
        return RuntimeSpec(
            language="C#",
            version=version,
            image=f"mcr.microsoft.com/dotnet/sdk:{version}",
            reason=f"{csproj.name} detectado (.NET {version}).",
            cache_subdir="dotnet",
            manifest_files=tuple(p.name for p in csproj_files),
        )

    return None


def compute_manifest_hash(root: Path, spec: RuntimeSpec) -> str:
    """Calcula chave determinística (SHA-256 curto) para o cache de dependências."""
    hasher = hashlib.sha256()
    hasher.update(spec.image.encode("utf-8"))
    hasher.update(b"\0")
    hasher.update(spec.cache_subdir.encode("utf-8"))
    for name in spec.manifest_files:
        path = root / name
        if path.is_file():
            hasher.update(b"\0")
            hasher.update(name.encode("utf-8"))
            hasher.update(b"\0")
            try:
                hasher.update(path.read_bytes())
            except OSError:
                continue
    return hasher.hexdigest()[:16]


def podman_cache_marker(cache_dir: Path, spec: RuntimeSpec, deps_key: str) -> Path:
    """Arquivo marcador que indica dependências preparadas com sucesso para `deps_key`."""
    return cache_dir / spec.cache_subdir / f".ready-{deps_key}"


def write_cache_marker(cache_dir: Path, spec: RuntimeSpec, deps_key: str) -> Path:
    marker = podman_cache_marker(cache_dir, spec, deps_key)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(
        json.dumps(
            {
                "deps_key": deps_key,
                "language": spec.language,
                "image": spec.image,
                "cache_subdir": spec.cache_subdir,
                "prepared_at": datetime.now(UTC).isoformat(),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return marker


def _cache_layout(
    spec: RuntimeSpec, cache_dir: Path, deps_key: str
) -> tuple[list[tuple[Path, str]], dict[str, str]]:
    """Retorna (montagens host->container, variáveis de ambiente) do cache persistente."""
    base = cache_dir.resolve() / spec.cache_subdir
    if spec.cache_subdir == "maven":
        m2_dir = base / "m2"
        return (
            [(m2_dir, "/cache/m2")],
            {
                "MAVEN_USER_HOME": "/cache/m2",
                "MAVEN_CONFIG": "/cache/m2",
                "MAVEN_OPTS": "-Dmaven.repo.local=/cache/m2/repository",
                "JAVA_TOOL_OPTIONS": "-Djava.io.tmpdir=/sandbox-home",
            },
        )
    if spec.cache_subdir == "gradle":
        gradle_dir = base / "gradle"
        return (
            [(gradle_dir, "/cache/gradle")],
            {
                "GRADLE_USER_HOME": "/cache/gradle",
                "JAVA_TOOL_OPTIONS": "-Djava.io.tmpdir=/sandbox-home",
            },
        )
    if spec.cache_subdir == "python":
        pip_dir = base / "pip"
        venv_dir = base / "venvs" / deps_key
        return (
            [(pip_dir, "/cache/pip"), (venv_dir, "/cache/venv")],
            {
                "PIP_CACHE_DIR": "/cache/pip",
                "VIRTUAL_ENV": "/cache/venv",
                "PATH": "/cache/venv/bin:/usr/local/bin:/usr/bin:/bin",
            },
        )
    if spec.cache_subdir == "node":
        npm_dir = base / "npm"
        modules_dir = base / "modules" / deps_key
        return (
            [(npm_dir, "/cache/npm"), (modules_dir, "/cache/node_modules")],
            {
                "npm_config_cache": "/cache/npm",
                "NPM_CONFIG_UPDATE_NOTIFIER": "false",
                "NODE_ENV": "test",
                "NODE_PATH": "/cache/node_modules/node_modules",
                "PATH": "/cache/node_modules/node_modules/.bin:/usr/local/bin:/usr/bin:/bin",
            },
        )
    if spec.cache_subdir == "go":
        mod_dir = base / "mod"
        build_dir = base / "build"
        return (
            [(mod_dir, "/cache/gomod"), (build_dir, "/cache/gocache")],
            {
                "GOPATH": "/cache/go",
                "GOMODCACHE": "/cache/gomod",
                "GOCACHE": "/cache/gocache",
            },
        )
    if spec.cache_subdir == "ruby":
        bundle_dir = base / "bundle"
        return (
            [(bundle_dir, "/cache/bundle")],
            {
                "BUNDLE_PATH": "/cache/bundle",
                "BUNDLE_USER_HOME": "/cache/bundle",
            },
        )
    if spec.cache_subdir == "elixir":
        mix_dir = base / "mix"
        hex_dir = base / "hex"
        deps_dir = base / "deps" / deps_key
        return (
            [(mix_dir, "/cache/mix"), (hex_dir, "/cache/hex"), (deps_dir, "/cache/deps")],
            {
                "MIX_HOME": "/cache/mix",
                "HEX_HOME": "/cache/hex",
                "MIX_DEPS_PATH": "/cache/deps",
            },
        )
    if spec.cache_subdir == "dotnet":
        nuget_dir = base / "nuget"
        dotnet_dir = base / "home"
        return (
            [(nuget_dir, "/cache/nuget"), (dotnet_dir, "/cache/dotnet")],
            {
                "NUGET_PACKAGES": "/cache/nuget",
                "DOTNET_CLI_HOME": "/cache/dotnet",
                "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1",
            },
        )
    return ([], {})


def prepare_cache_dirs(cache_dir: Path, spec: RuntimeSpec, deps_key: str) -> None:
    """Cria no host os diretórios de cache necessários antes de montar no Podman."""
    mounts, _ = _cache_layout(spec, cache_dir, deps_key)
    for host_path, _ in mounts:
        host_path.mkdir(parents=True, exist_ok=True)


def build_dep_prep_command(spec: RuntimeSpec, root: Path) -> tuple[str, ...] | None:
    """Retorna o comando (dentro do container) para baixar/instalar dependências em cache."""
    if spec.cache_subdir == "maven":
        return ("mvn", "-B", "-Dmaven.repo.local=/cache/m2/repository", "test-compile", "-DskipTests")
    if spec.cache_subdir == "gradle":
        return ("gradle", "--no-daemon", "testClasses")
    if spec.cache_subdir == "python":
        return _python_prep_command(root)
    if spec.cache_subdir == "node":
        return (
            "sh",
            "-c",
            "cp package.json /cache/node_modules/ && "
            "if [ -f package-lock.json ]; then "
            "cp package-lock.json /cache/node_modules/ && cd /cache/node_modules && npm ci --no-audit --no-fund; "
            "else cd /cache/node_modules && npm install --no-audit --no-fund; fi",
        )
    if spec.cache_subdir == "go":
        return ("go", "mod", "download")
    if spec.cache_subdir == "ruby":
        return ("bundle", "install")
    if spec.cache_subdir == "elixir":
        return ("sh", "-c", "mix local.hex --force && mix local.rebar --force && mix deps.get")
    if spec.cache_subdir == "dotnet":
        return ("dotnet", "restore")
    return None


def _python_prep_command(root: Path) -> tuple[str, ...]:
    pip = "/cache/venv/bin/python -m pip install --no-input --cache-dir /cache/pip"
    steps = ["python -m venv /cache/venv"]
    if (root / "requirements.txt").is_file():
        steps.append(f"{pip} -r requirements.txt")
    if (root / "requirements-dev.txt").is_file():
        steps.append(f"{pip} -r requirements-dev.txt")
    pyproject = root / "pyproject.toml"
    if pyproject.is_file() and _PY_BUILD_SECTION.search(_safe_read(pyproject)):
        steps.append(f"{pip} .")
    steps.append(f"{pip} pytest")
    return ("sh", "-c", " && ".join(steps))


def _base_podman_args(
    spec: RuntimeSpec,
    sandbox_work: Path,
    sandbox_home: str,
    *,
    max_memory_mb: int,
    env: dict[str, str],
    allow_network: bool,
    cache_dir: Path | None,
    deps_key: str | None,
) -> list[str]:
    args = [
        "podman",
        "run",
        "--rm",
        *([] if allow_network else ["--network=none"]),
        f"--memory={max_memory_mb}m",
        "--pids-limit=256",
        "-v",
        f"{sandbox_work}:/workspace:Z",
        "-v",
        f"{sandbox_home}:/sandbox-home:Z",
        "-w",
        "/workspace",
        "-e",
        "HOME=/sandbox-home",
        "-e",
        "TMPDIR=/sandbox-home",
    ]
    for key in ("PYTHONDONTWRITEBYTECODE", "PYTHONUNBUFFERED", "NO_COLOR", "CI", "LANG", "LC_ALL"):
        if key in env:
            args.extend(["-e", f"{key}={env[key]}"])
    if cache_dir is not None and deps_key is not None:
        mounts, cache_env = _cache_layout(spec, cache_dir, deps_key)
        for host_path, container_path in mounts:
            args.extend(["-v", f"{host_path}:{container_path}:Z"])
        for key, value in cache_env.items():
            args.extend(["-e", f"{key}={value}"])
    return args


def build_podman_prep_argv(
    spec: RuntimeSpec,
    prep_command: tuple[str, ...],
    sandbox_work: Path,
    sandbox_home: str,
    *,
    max_memory_mb: int,
    env: dict[str, str],
    cache_dir: Path,
    deps_key: str,
    allow_network: bool = True,
) -> tuple[str, ...]:
    """Monta `podman run --rm` para preparar dependências em cache antes da execução offline."""
    args = _base_podman_args(
        spec,
        sandbox_work,
        sandbox_home,
        max_memory_mb=max_memory_mb,
        env=env,
        allow_network=allow_network,
        cache_dir=cache_dir,
        deps_key=deps_key,
    )
    args.append(spec.image)
    args.extend(prep_command)
    return tuple(args)


def build_podman_argv(
    spec: RuntimeSpec,
    command: ValidatedCommand,
    sandbox_work: Path,
    sandbox_home: str,
    *,
    max_memory_mb: int,
    env: dict[str, str],
    cache_dir: Path | None = None,
    deps_key: str | None = None,
    use_cached_venv: bool = False,
) -> tuple[str, ...]:
    """Monta `podman run --rm --network=none` isolado para executar `command` em `/workspace`."""
    inner_argv = list(command.argv)
    if spec.language == "Python" and inner_argv and Path(inner_argv[0]).name.startswith("python"):
        inner_argv[0] = "/cache/venv/bin/python" if use_cached_venv else "python"

    args = _base_podman_args(
        spec,
        sandbox_work,
        sandbox_home,
        max_memory_mb=max_memory_mb,
        env=env,
        allow_network=False,
        cache_dir=cache_dir,
        deps_key=deps_key,
    )
    args.append(spec.image)
    args.extend(inner_argv)
    return tuple(args)


def _safe_read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:32_768]
    except OSError:
        return ""


def _normalize_java_major(raw: str) -> str:
    if raw.startswith("1."):
        return raw.split(".", 1)[1]
    return raw.split(".", 1)[0]


def _detect_python_version(root: Path) -> str | None:
    pv = root / ".python-version"
    if pv.is_file():
        match = _PY_VERSION.match(_safe_read(pv))
        if match:
            return match.group(1)
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        match = _PY_REQUIRES.search(_safe_read(pyproject))
        if match:
            return match.group(1)
    return None


def _detect_node_version(pkg: Path) -> str | None:
    try:
        data = json.loads(_safe_read(pkg))
    except ValueError:
        return None
    engines = data.get("engines")
    if isinstance(engines, dict) and isinstance(engines.get("node"), str):
        match = _NODE_ENGINE.search(engines["node"])
        if match:
            return match.group(1)
    return None
