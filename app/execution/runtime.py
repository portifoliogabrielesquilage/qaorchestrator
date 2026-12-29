"""Detecção determinística de runtime e montagem de execução em Podman."""

import json
import re
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.execution.policy import ValidatedCommand


@dataclass(frozen=True)
class RuntimeSpec:
    language: str
    version: str | None
    image: str
    reason: str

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
_GO_VERSION = re.compile(r"^\s*go\s+(\d+\.\d+)", re.MULTILINE)
_NODE_ENGINE = re.compile(r"(\d+)")
_CS_TFM = re.compile(r"<TargetFramework>net(\d+\.\d+)</TargetFramework>")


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
        )

    pkg = root / "package.json"
    if pkg.is_file():
        version = _detect_node_version(pkg) or "20"
        return RuntimeSpec(
            language="Node",
            version=version,
            image=f"node:{version}-slim",
            reason=f"package.json detectado (Node {version}).",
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
        )

    if (root / "Gemfile").is_file():
        return RuntimeSpec(
            language="Ruby",
            version="3.3",
            image="ruby:3.3-slim",
            reason="Gemfile detectado (Ruby 3.3).",
        )

    if (root / "mix.exs").is_file():
        return RuntimeSpec(
            language="Elixir",
            version="1.17",
            image="elixir:1.17-alpine",
            reason="mix.exs detectado (Elixir 1.17).",
        )

    for csproj in root.glob("*.csproj"):
        match = _CS_TFM.search(_safe_read(csproj))
        version = match.group(1) if match else "8.0"
        return RuntimeSpec(
            language="C#",
            version=version,
            image=f"mcr.microsoft.com/dotnet/sdk:{version}",
            reason=f"{csproj.name} detectado (.NET {version}).",
        )

    return None


def build_podman_argv(
    spec: RuntimeSpec,
    command: ValidatedCommand,
    sandbox_work: Path,
    sandbox_home: str,
    *,
    max_memory_mb: int,
    env: dict[str, str],
) -> tuple[str, ...]:
    """Monta `podman run --rm` isolado para executar `command` em `/workspace`."""
    inner_argv = list(command.argv)
    if spec.language == "Python" and inner_argv and Path(inner_argv[0]).name.startswith("python"):
        inner_argv[0] = "python"

    args = [
        "podman",
        "run",
        "--rm",
        "--network=none",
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
