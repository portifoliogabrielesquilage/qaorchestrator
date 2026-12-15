"""Executor de comandos validados, com limites de recursos e captura de evidências."""

import asyncio
import hashlib
import os
import resource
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
_SNAPSHOT_MAX_FILES = 20_000
_READER_GRACE_SECONDS = 5.0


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
    def __init__(self, limits: ExecutionLimits | None = None) -> None:
        self.limits = limits or ExecutionLimits()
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

    def _environment(self, sandbox_home: str) -> dict[str, str]:
        # Ambiente mínimo: nenhuma variável do processo da API (tokens, .env) é herdada.
        python_bin = str(Path(sys.executable).parent)
        return {
            "PATH": f"{python_bin}:/usr/local/bin:/usr/bin:/bin",
            "HOME": sandbox_home,
            "TMPDIR": sandbox_home,
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
            "NO_COLOR": "1",
            "CI": "1",
        }

    def _apply_resource_limits(self) -> None:  # executado no processo filho
        memory = self.limits.max_memory_mb * 1024 * 1024
        cpu = self.limits.max_cpu_seconds
        file_size = self.limits.max_file_size_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
        resource.setrlimit(resource.RLIMIT_FSIZE, (file_size, file_size))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    async def run(self, command: ValidatedCommand, request_id: str) -> dict[str, Any]:
        """Executa o comando já validado. O chamador deve ter chamado `reserve()`."""
        limits = self.limits
        before = _snapshot(command.cwd)
        started_at = datetime.now(UTC)
        started = perf_counter()
        timed_out = False

        with tempfile.TemporaryDirectory(prefix="qa-exec-") as sandbox_home:
            process = await asyncio.create_subprocess_exec(
                *command.argv,
                cwd=command.cwd,
                env=self._environment(sandbox_home),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
                preexec_fn=self._apply_resource_limits,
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

        duration = perf_counter() - started
        finished_at = datetime.now(UTC)
        changes = _diff(before, _snapshot(command.cwd))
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

    @staticmethod
    def _kill_group(pid: int) -> None:
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
