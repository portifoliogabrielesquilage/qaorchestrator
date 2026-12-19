"""Consulta somente leitura ao Git: quais arquivos fazem parte do projeto.

A configuração do próprio repositório pode mandar o git executar programas
(fsmonitor, pager, assinaturas): o ambiente e as opções abaixo desligam isso,
sem shell e com timeout. Usado pelo inventário (respeitar o ``.gitignore``) e
pelo ``git log`` do Bug Investigator.
"""

import os
import shutil
import subprocess
from pathlib import Path

GIT_TIMEOUT_SECONDS = 10


def safe_git_env() -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_PAGER": "cat",
        "LC_ALL": "C.UTF-8",
    }


def git_project_files(root: Path) -> list[str] | None:
    """Arquivos rastreados e novos não ignorados, em ordem; None se não der para saber.

    Respeita ``.gitignore`` (inclusive os de subpastas) e deixa de fora outros
    repositórios Git dentro da pasta, que o git lista só como ``pasta/``.
    """
    git = shutil.which("git")
    if git is None or not (root / ".git").exists():
        return None
    command = [
        git, "--no-pager",
        "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
        "ls-files", "--cached", "--others", "--exclude-standard", "-z",
    ]
    try:
        result = subprocess.run(
            command, cwd=root, env=safe_git_env(), capture_output=True,
            timeout=GIT_TIMEOUT_SECONDS, check=False, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    try:
        entries = result.stdout.decode("utf-8").split("\0")
    except UnicodeDecodeError:
        return None
    return sorted({entry for entry in entries if entry and not entry.endswith("/")})
