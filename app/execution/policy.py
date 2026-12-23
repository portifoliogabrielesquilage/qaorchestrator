"""Política de comandos permitidos: allowlist de ferramentas e argumentos."""

import importlib.util
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from app.repositories.inspector import RepositoryInspector


class CommandNotAllowedError(ValueError):
    """Comando ou argumento fora da allowlist."""


class ToolUnavailableError(RuntimeError):
    """Ferramenta permitida, mas não instalada no ambiente da API."""


@dataclass(frozen=True)
class CommandSpec:
    name: str
    module: str
    description: str
    # Argumentos fixos, sempre aplicados; garantem que a ferramenta não escreva
    # no repositório (cache desativado, sem correções automáticas).
    base_args: tuple[str, ...] = ()
    allowed_flags: frozenset[str] = frozenset()
    allowed_flag_patterns: tuple[re.Pattern[str], ...] = ()
    # Flags que recebem um valor no argumento seguinte, com padrão do valor.
    value_flags: dict[str, re.Pattern[str]] = field(default_factory=dict)
    accepts_paths: bool = True
    # Sufixo permitido após um caminho (ex.: IDs de teste do pytest, "::test_x").
    path_suffix_pattern: re.Pattern[str] | None = None


DEFAULT_COMMANDS: dict[str, CommandSpec] = {
    "pytest": CommandSpec(
        name="pytest",
        module="pytest",
        description="Executa a suíte de testes com Pytest, sem cache.",
        base_args=("-p", "no:cacheprovider", "--color=no"),
        allowed_flags=frozenset({"-q", "-v", "-x", "-rA", "-rf", "--no-header", "--collect-only"}),
        allowed_flag_patterns=(
            re.compile(r"--tb=(?:short|line|no|long)"),
            re.compile(r"--maxfail=\d{1,3}"),
        ),
        value_flags={"-k": re.compile(r"[\w \-.\[\]]{1,200}")},
        path_suffix_pattern=re.compile(r"(?:::[\w\[\]\-.]+){1,3}"),
    ),
    "ruff": CommandSpec(
        name="ruff",
        module="ruff",
        description="Linter Ruff somente leitura (sem correções e sem cache).",
        base_args=("check", "--no-fix", "--no-cache", "--output-format=concise"),
        allowed_flags=frozenset({"--statistics"}),
    ),
    "mypy": CommandSpec(
        name="mypy",
        module="mypy",
        description="Checagem de tipos com mypy, sem cache em disco.",
        base_args=("--cache-dir=/dev/null", "--no-color-output"),
        allowed_flags=frozenset({"--ignore-missing-imports", "--strict"}),
    ),
}


@dataclass(frozen=True)
class ValidatedCommand:
    command: str
    arguments: tuple[str, ...]
    argv: tuple[str, ...]
    cwd: Path

    @property
    def display(self) -> str:
        return " ".join((self.command, *self.arguments))


class CommandExecutionPolicy:
    MAX_ARGUMENTS = 20
    MAX_ARGUMENT_LENGTH = 300

    def __init__(
        self,
        commands: dict[str, CommandSpec] | None = None,
        python_executable: str = sys.executable,
    ) -> None:
        self.commands = commands if commands is not None else DEFAULT_COMMANDS
        self.python_executable = python_executable

    def is_available(self, name: str) -> bool:
        spec = self.commands.get(name)
        return bool(spec) and importlib.util.find_spec(spec.module) is not None

    def describe(self) -> list[dict[str, object]]:
        return [
            {
                "command": spec.name,
                "description": spec.description,
                "available": self.is_available(spec.name),
                "fixed_arguments": list(spec.base_args),
                "allowed_flags": sorted(spec.allowed_flags),
                "allowed_flag_patterns": [p.pattern for p in spec.allowed_flag_patterns],
                "value_flags": {k: v.pattern for k, v in spec.value_flags.items()},
                "accepts_paths": spec.accepts_paths,
            }
            for spec in self.commands.values()
        ]

    def validate(self, command: str, arguments: list[str], repository_root: Path) -> ValidatedCommand:
        spec = self.commands.get(command)
        if spec is None:
            raise CommandNotAllowedError(
                f"Comando '{command}' não está na allowlist. Permitidos: {sorted(self.commands)}."
            )
        if len(arguments) > self.MAX_ARGUMENTS:
            raise CommandNotAllowedError(f"Máximo de {self.MAX_ARGUMENTS} argumentos.")

        root = repository_root.resolve()
        python_executable = self._resolve_python(root, spec.module)
        if python_executable is None:
            raise ToolUnavailableError(f"A ferramenta '{command}' não está instalada no ambiente da API.")
        accepted: list[str] = []
        index = 0
        while index < len(arguments):
            argument = arguments[index]
            self._check_raw(argument)
            if argument in spec.value_flags:
                if index + 1 >= len(arguments):
                    raise CommandNotAllowedError(f"A flag '{argument}' exige um valor.")
                value = arguments[index + 1]
                self._check_raw(value)
                if not spec.value_flags[argument].fullmatch(value):
                    raise CommandNotAllowedError(f"Valor não permitido para '{argument}'.")
                accepted.extend((argument, value))
                index += 2
                continue
            if argument.startswith("-"):
                if argument not in spec.allowed_flags and not any(
                    pattern.fullmatch(argument) for pattern in spec.allowed_flag_patterns
                ):
                    raise CommandNotAllowedError(f"Argumento '{argument}' não é permitido para '{command}'.")
                accepted.append(argument)
            else:
                if not spec.accepts_paths:
                    raise CommandNotAllowedError(f"'{command}' não aceita caminhos.")
                accepted.append(self._validate_path_argument(argument, spec, root))
            index += 1

        argv = (python_executable, "-m", spec.module, *spec.base_args, *accepted)
        return ValidatedCommand(command=command, arguments=tuple(accepted), argv=argv, cwd=root)

    def _resolve_python(self, root: Path, module: str) -> str | None:
        """Prefere o .venv/venv do repositório alvo quando possui o módulo; senão usa o da API."""
        for venv_name in (".venv", "venv"):
            candidate = root / venv_name / "bin" / "python"
            if candidate.is_file() and os.access(candidate, os.X_OK) and self._venv_has_module(candidate, module):
                return str(candidate)
        if importlib.util.find_spec(module) is not None:
            return self.python_executable
        return None

    @staticmethod
    def _venv_has_module(python_bin: Path, module: str) -> bool:
        try:
            proc = subprocess.run(
                [str(python_bin), "-c", "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec(sys.argv[1]) else 1)", module],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
            return proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _check_raw(self, argument: str) -> None:
        if not argument or len(argument) > self.MAX_ARGUMENT_LENGTH:
            raise CommandNotAllowedError("Argumento vazio ou longo demais.")
        if any(ord(char) < 32 for char in argument):
            raise CommandNotAllowedError("Argumento contém caracteres de controle.")

    @staticmethod
    def _validate_path_argument(argument: str, spec: CommandSpec, root: Path) -> str:
        path_part, suffix = argument, ""
        if spec.path_suffix_pattern and "::" in argument:
            path_part, _, rest = argument.partition("::")
            suffix = "::" + rest
            if not spec.path_suffix_pattern.fullmatch(suffix):
                raise CommandNotAllowedError(f"Identificador de teste inválido: '{argument}'.")
        relative = Path(path_part)
        if relative.is_absolute() or ".." in relative.parts:
            raise CommandNotAllowedError("Use caminhos relativos à raiz do repositório, sem '..'.")
        resolved = (root / relative).resolve()
        if resolved != root and root not in resolved.parents:
            raise CommandNotAllowedError("O caminho sai do repositório autorizado.")
        if not resolved.exists():
            raise CommandNotAllowedError(f"Caminho inexistente no repositório: '{path_part}'.")
        if resolved != root and (
            RepositoryInspector._is_sensitive(resolved)
            or RepositoryInspector._is_ignored_directory(resolved, root)
        ):
            raise CommandNotAllowedError(f"Caminho sensível ou ignorado: '{path_part}'.")
        return resolved.relative_to(root).as_posix() + suffix if resolved != root else "." + suffix
