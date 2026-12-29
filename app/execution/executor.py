"""Executor de comandos validados, com limites de recursos e captura de evidências."""

import asyncio
import hashlib
import os
import resource
import shutil
import signal
import sys
import tempfile
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any

from app.execution.policy import ValidatedCommand
from app.execution.runtime import build_podman_argv, detect_runtime, podman_available
from app.repositories.inspector import RepositoryInspector


class ExecutorBusyError(RuntimeError):
    """O limite de execuções simultâneas foi atingido."""


@dataclass(frozen=True)
class ExecutionLimits:
    timeout_seconds: float = 300.0
    max_output_bytes: int = 64_000
    max_memory_mb: int = 1024
    max_cpu_seconds: int = 300
    max_file_size_mb: int = 50
    max_concurrency: int = 1


# Diretórios grandes que não fazem parte do código analisado; mudanças neles não
# são verificadas. Caches (__pycache__, .pytest_cache etc.) são verificados.
_SNAPSHOT_SKIP_DIRS = {".git", ".venv", "venv", "node_modules"}
_SANDBOX_SYMLINK_DIRS = (".venv", "venv", "node_modules")
_SANDBOX_SKIP_COPY_DIRS = {".git", ".venv", "venv", "node_modules", "target", "__pycache__", ".pytest_cache"}
_SANDBOX_LANGUAGE_MARKERS = {
    "Python": ("pyproject.toml", "requirements.txt", "pytest.ini", "setup.py"),
    "Java": ("pom.xml", "build.gradle", "build.gradle.kts"),
    "Node": ("package.json",),
    "Go": ("go.mod",),
    "Ruby": ("Gemfile",),
    "Elixir": ("mix.exs",),
}
_SNAPSHOT_MAX_FILES = 20_000
_READER_GRACE_SECONDS = 5.0


def _detect_sandbox_languages(root: Path) -> set[str]:
    detected: set[str] = set()
    for lang, markers in _SANDBOX_LANGUAGE_MARKERS.items():
        if any((root / marker).exists() for marker in markers):
            detected.add(lang)
    try:
        for entry in root.iterdir():
            if entry.suffix.lower() in {".csproj", ".sln"}:
                detected.add("C#")
            elif entry.suffix.lower() == ".py":
                detected.add("Python")
            elif entry.suffix.lower() == ".java":
                detected.add("Java")
    except OSError:
        pass
    return detected


def _prepare_sandbox_workspace(source_root: Path, sandbox_work: Path) -> None:
    """Espelha o repositório no sandbox mantendo ambientes pesados em symlink somente leitura."""
    shutil.copytree(
        source_root,
        sandbox_work,
        ignore=shutil.ignore_patterns(*_SANDBOX_SKIP_COPY_DIRS),
        symlinks=True,
        dirs_exist_ok=True,
    )
    for link_dir in _SANDBOX_SYMLINK_DIRS:
        src = source_root / link_dir
        dst = sandbox_work / link_dir
        if src.exists() and not dst.exists():
            dst.symlink_to(src, target_is_directory=True)


def _snapshot(root: Path) -> dict[str, tuple[int, int]]:
    state: dict[str, tuple[int, int]] = {}
    for current, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SNAPSHOT_SKIP_DIRS]
        for name in files:
            path = Path(current) / name
            try:
                stat = path.lstat()
            except OSError:
                continue
            state[path.relative_to(root).as_posix()] = (stat.st_size, stat.st_mtime_ns)
            if len(state) >= _SNAPSHOT_MAX_FILES:
                return state
    return state


def _diff(before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]) -> list[str]:
    changes = [f"added: {p}" for p in sorted(after.keys() - before.keys())]
    changes += [f"removed: {p}" for p in sorted(before.keys() - after.keys())]
    changes += [
        f"modified: {p}" for p in sorted(before.keys() & after.keys()) if before[p] != after[p]
    ]
    return changes


async def _read_capped(stream: asyncio.StreamReader, limit: int) -> tuple[bytes, int]:
    buffer = bytearray()
    total = 0
    while chunk := await stream.read(65_536):
        total += len(chunk)
        if len(buffer) < limit:
            buffer.extend(chunk[: limit - len(buffer)])
    return bytes(buffer), total


class CommandExecutor:
    def __init__(
        self,
        limits: ExecutionLimits | None = None,
        sandbox_mode: str = "local",
    ) -> None:
        self.limits = limits or ExecutionLimits()
        self.sandbox_mode = (sandbox_mode or "local").strip().lower()
        self._running = 0

    @property
    def busy(self) -> bool:
        return self._running >= self.limits.max_concurrency

    def reserve(self) -> None:
        """Reserva uma vaga de execução; chame `release()` ao terminar."""
        if self.busy:
            raise ExecutorBusyError("Limite de execuções simultâneas atingido.")
        self._running += 1

    def release(self) -> None:
        self._running = max(0, self._running - 1)

    def _environment(
        self, sandbox_home: str, command: ValidatedCommand | None = None
    ) -> dict[str, str]:
        # Ambiente mínimo: nenhuma variável do processo da API (tokens, .env) é herdada.
        bin_dirs = [str(Path(sys.executable).parent)]
        env: dict[str, str] = {
            "HOME": sandbox_home,
            "TMPDIR": sandbox_home,
            "XDG_CACHE_HOME": f"{sandbox_home}/.cache",
            "XDG_CONFIG_HOME": f"{sandbox_home}/.config",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
            "PYTHONPYCACHEPREFIX": f"{sandbox_home}/pycache",
            "NO_COLOR": "1",
            "CI": "1",
        }
        if command is not None:
            cmd_bin = str(Path(command.argv[0]).parent)
            if cmd_bin not in bin_dirs:
                bin_dirs.insert(0, cmd_bin)
            if Path(command.argv[0]).parent.name == "bin":
                venv_root = Path(command.argv[0]).parent.parent
                if (venv_root / "pyvenv.cfg").exists():
                    env["VIRTUAL_ENV"] = str(venv_root)
            languages = _detect_sandbox_languages(command.cwd)
            if "Java" in languages:
                env["MAVEN_USER_HOME"] = f"{sandbox_home}/.m2"
                env["GRADLE_USER_HOME"] = f"{sandbox_home}/.gradle"
                env["JAVA_TOOL_OPTIONS"] = f"-Djava.io.tmpdir={sandbox_home}"
            if "Node" in languages:
                env["npm_config_cache"] = f"{sandbox_home}/.npm"
                env["NPM_CONFIG_UPDATE_NOTIFIER"] = "false"
                env["NODE_ENV"] = "test"
            if "Go" in languages:
                env["GOPATH"] = f"{sandbox_home}/go"
                env["GOCACHE"] = f"{sandbox_home}/gocache"
                env["GOMODCACHE"] = f"{sandbox_home}/gomodcache"
            if "Ruby" in languages:
                env["BUNDLE_USER_HOME"] = f"{sandbox_home}/.bundle"
            if "Elixir" in languages:
                env["MIX_HOME"] = f"{sandbox_home}/.mix"
                env["HEX_HOME"] = f"{sandbox_home}/.hex"
            if "C#" in languages:
                env["DOTNET_CLI_HOME"] = f"{sandbox_home}/.dotnet"
                env["DOTNET_SKIP_FIRST_TIME_EXPERIENCE"] = "1"
        env["PATH"] = ":".join((*bin_dirs, "/usr/local/bin", "/usr/bin", "/bin"))
        return env

    def _apply_resource_limits(self) -> None:  # executado no processo filho
        memory = self.limits.max_memory_mb * 1024 * 1024
        cpu = self.limits.max_cpu_seconds
        file_size = self.limits.max_file_size_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
        resource.setrlimit(resource.RLIMIT_FSIZE, (file_size, file_size))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    async def run(self, command: ValidatedCommand, request_id: str) -> dict[str, Any]:
        """Executa o comando já validado em sandbox isolado por linguagem."""
        limits = self.limits
        started_at = datetime.now(UTC)
        started = perf_counter()
        timed_out = False

        with tempfile.TemporaryDirectory(prefix="qa-exec-") as sandbox_root:
            sandbox_home = str(Path(sandbox_root) / "home")
            sandbox_work = Path(sandbox_root) / "work"
            Path(sandbox_home).mkdir(parents=True, exist_ok=True)
            _prepare_sandbox_workspace(command.cwd, sandbox_work)
            before = _snapshot(sandbox_work)
            env = self._environment(sandbox_home, command)
            argv, sandbox_backend, runtime_spec = self._resolve_execution_backend(
                command, sandbox_work, sandbox_home, env
            )
            process = await asyncio.create_subprocess_exec(
                *argv,
                cwd=sandbox_work,
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
                preexec_fn=self._apply_resource_limits if sandbox_backend == "local" else None,
            )
            assert process.stdout is not None and process.stderr is not None
            readers = asyncio.gather(
                _read_capped(process.stdout, limits.max_output_bytes),
                _read_capped(process.stderr, limits.max_output_bytes),
            )
            try:
                await asyncio.wait_for(process.wait(), timeout=limits.timeout_seconds)
            except TimeoutError:
                timed_out = True
                self._kill_group(process.pid)
                await process.wait()
            try:
                (stdout, stdout_total), (stderr, stderr_total) = await asyncio.wait_for(
                    readers, timeout=_READER_GRACE_SECONDS
                )
            except TimeoutError:
                # Um processo neto manteve a saída aberta; encerra o grupo e descarta.
                self._kill_group(process.pid)
                readers.cancel()
                stdout, stdout_total, stderr, stderr_total = b"", 0, b"", 0

            changes = _diff(before, _snapshot(sandbox_work))

        duration = perf_counter() - started
        finished_at = datetime.now(UTC)
        stdout_text = RepositoryInspector.redact_secrets(stdout.decode("utf-8", errors="replace"))
        stderr_text = RepositoryInspector.redact_secrets(stderr.decode("utf-8", errors="replace"))
        digest = hashlib.sha256(f"{stdout_text}\0{stderr_text}".encode()).hexdigest()

        return {
            "id": f"EV-{uuid.uuid4().hex[:12]}",
            "request_id": request_id,
            "created_at": finished_at.isoformat(),
            "command": command.display,
            "argv": list(command.argv),
            "cwd": str(command.cwd),
            "sandbox_isolated": True,
            "sandbox_backend": sandbox_backend,
            "sandbox_runtime": runtime_spec.as_dict() if runtime_spec else None,
            "exit_code": None if timed_out else process.returncode,
            "timed_out": timed_out,
            "duration_seconds": round(duration, 3),
            "started_at": started_at.isoformat(),
            "finished_at": finished_at.isoformat(),
            "stdout": stdout_text,
            "stderr": stderr_text,
            "stdout_truncated": stdout_total > limits.max_output_bytes,
            "stderr_truncated": stderr_total > limits.max_output_bytes,
            "stdout_bytes": stdout_total,
            "stderr_bytes": stderr_total,
            "output_sha256": digest,
            "repository_modified": bool(changes),
            "repository_changes": changes[:50],
            "limits": asdict(limits),
        }

    def _resolve_execution_backend(
        self,
        command: ValidatedCommand,
        sandbox_work: Path,
        sandbox_home: str,
        env: dict[str, str],
    ) -> tuple[tuple[str, ...], str, Any]:
        if self.sandbox_mode in {"podman", "auto"} and podman_available():
            spec = detect_runtime(command.cwd)
            if spec is not None and (
                self.sandbox_mode == "podman" or "VIRTUAL_ENV" not in env
            ):
                podman_argv = build_podman_argv(
                    spec,
                    command,
                    sandbox_work,
                    sandbox_home,
                    max_memory_mb=self.limits.max_memory_mb,
                    env=env,
                )
                return podman_argv, "podman", spec
        return command.argv, "local", None

    @staticmethod
    def _kill_group(pid: int) -> None:
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
