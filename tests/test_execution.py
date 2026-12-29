import os
import sqlite3
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.execution.executor import CommandExecutor, ExecutionLimits
from app.execution.policy import (
    CommandExecutionPolicy,
    CommandNotAllowedError,
    CommandSpec,
    ToolUnavailableError,
    ValidatedCommand,
)
from app.main import app, repository_inspector
from app.storage.audit_store import AuditStore

TOKEN = {"X-Approval-Token": "test-approval-token"}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_sample.py").write_text(
        "def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8"
    )
    (root / ".env").write_text("TOKEN=x", encoding="utf-8")
    repository_inspector.allowed_roots = [root]
    return root


def python_command(code: str, cwd: Path) -> ValidatedCommand:
    return ValidatedCommand(
        command="python-test",
        arguments=(),
        argv=(sys.executable, "-c", code),
        cwd=cwd,
    )


# Política -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [
        ["-p", "evil_plugin"],
        ["--basetemp=/tmp/x"],
        ["../outside"],
        ["/etc/passwd"],
        [".env"],
        ["missing_dir"],
        ["-k", "$(rm -rf /)"],
        ["-k"],
        ["tests/test_sample.py::test;ok"],
    ],
)
def test_policy_rejects_arguments_outside_allowlist(repo: Path, arguments: list[str]) -> None:
    with pytest.raises(CommandNotAllowedError):
        CommandExecutionPolicy().validate("pytest", arguments, repo)


def test_policy_rejects_unknown_command(repo: Path) -> None:
    with pytest.raises(CommandNotAllowedError):
        CommandExecutionPolicy().validate("bash", ["-c", "ls"], repo)


def test_policy_builds_argv_without_shell(repo: Path) -> None:
    validated = CommandExecutionPolicy().validate(
        "pytest", ["-q", "--tb=short", "-k", "ok and not slow", "tests/test_sample.py::test_ok"], repo
    )

    assert validated.argv[:6] == (sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--color=no")
    assert validated.argv[-1] == "tests/test_sample.py::test_ok"
    assert validated.cwd == repo.resolve()


def test_policy_reports_unavailable_tool(repo: Path) -> None:
    policy = CommandExecutionPolicy(
        {"ghost": CommandSpec(name="ghost", module="module_que_nao_existe_xyz", description="x")}
    )
    with pytest.raises(ToolUnavailableError):
        policy.validate("ghost", [], repo)


def test_policy_prefers_target_repo_venv_when_module_is_available(repo: Path) -> None:
    venv_python = repo / ".venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.symlink_to(sys.executable)

    validated = CommandExecutionPolicy().validate("pytest", ["-q"], repo)
    assert validated.argv[0] == str(venv_python)


def test_policy_falls_back_to_api_python_when_target_venv_lacks_module(repo: Path) -> None:
    venv_python = repo / "venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    venv_python.chmod(0o755)

    validated = CommandExecutionPolicy().validate("pytest", ["-q"], repo)
    assert validated.argv[0] == sys.executable


# Persistência ---------------------------------------------------------------------


def test_audit_store_persists_and_transitions_atomically(tmp_path: Path) -> None:
    db = tmp_path / "audit.db"
    store = AuditStore(db)
    request = store.create_request(
        requested_by="ana",
        justification="validar",
        repository_path="/repo",
        command="pytest",
        arguments=["-q"],
        argv=["python", "-m", "pytest", "-q"],
    )
    store.record_event({"request_id": request["id"], "status": "pending", "operation": "x"})

    assert store.transition_request(request["id"], ("pending",), "approved", decided_by="bia")
    assert not store.transition_request(request["id"], ("pending",), "approved")

    reopened = AuditStore(db)
    assert reopened.get_request(request["id"])["status"] == "approved"
    assert reopened.get_request(request["id"])["arguments"] == ["-q"]
    assert reopened.list_events(request["id"])[0]["status"] == "pending"


# Executor -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_executor_captures_evidence(tmp_path: Path) -> None:
    evidence = await CommandExecutor().run(
        python_command("import sys; print('ok'); print('erro', file=sys.stderr); sys.exit(3)", tmp_path),
        "EXR-test",
    )

    assert evidence["id"].startswith("EV-")
    assert evidence["exit_code"] == 3
    assert evidence["timed_out"] is False
    assert evidence["stdout"].strip() == "ok"
    assert evidence["stderr"].strip() == "erro"
    assert evidence["argv"][0] == sys.executable
    assert len(evidence["output_sha256"]) == 64
    assert evidence["repository_modified"] is False


@pytest.mark.asyncio
async def test_executor_enforces_timeout(tmp_path: Path) -> None:
    executor = CommandExecutor(ExecutionLimits(timeout_seconds=1))
    evidence = await executor.run(python_command("import time; time.sleep(30)", tmp_path), "EXR-t")

    assert evidence["timed_out"] is True
    assert evidence["exit_code"] is None
    assert evidence["duration_seconds"] < 10


@pytest.mark.asyncio
async def test_executor_caps_output_size(tmp_path: Path) -> None:
    executor = CommandExecutor(ExecutionLimits(max_output_bytes=1000))
    evidence = await executor.run(python_command("print('x' * 50000)", tmp_path), "EXR-o")

    assert len(evidence["stdout"]) == 1000
    assert evidence["stdout_truncated"] is True
    assert evidence["stdout_bytes"] > 50000


@pytest.mark.asyncio
async def test_executor_does_not_leak_environment_and_redacts_output(tmp_path: Path) -> None:
    os.environ["QA_TEST_LEAK_CHECK"] = "valor-que-nao-pode-vazar"
    try:
        evidence = await CommandExecutor().run(
            python_command(
                "import os; print(sorted(os.environ)); print('QA_TEST_LEAK_CHECK' in os.environ);"
                "print('API_KEY=abc123secret')",
                tmp_path,
            ),
            "EXR-e",
        )
    finally:
        del os.environ["QA_TEST_LEAK_CHECK"]

    assert "valor-que-nao-pode-vazar" not in evidence["stdout"]
    assert "False" in evidence["stdout"]
    assert "abc123secret" not in evidence["stdout"]


@pytest.mark.asyncio
async def test_executor_detects_repository_modification(tmp_path: Path) -> None:
    evidence = await CommandExecutor().run(
        python_command("open('novo.txt', 'w').write('x')", tmp_path), "EXR-m"
    )

    assert evidence["sandbox_isolated"] is True
    assert evidence["repository_modified"] is True
    assert "added: novo.txt" in evidence["repository_changes"]
    assert not (tmp_path / "novo.txt").exists()


@pytest.mark.asyncio
async def test_executor_sets_language_sandbox_env(tmp_path: Path) -> None:
    (tmp_path / "pom.xml").write_text("<project/>", encoding="utf-8")
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    evidence = await CommandExecutor().run(
        python_command(
            "import os; print(os.environ.get('MAVEN_USER_HOME', ''), os.environ.get('npm_config_cache', ''))",
            tmp_path,
        ),
        "EXR-lang",
    )

    assert ".m2" in evidence["stdout"]
    assert ".npm" in evidence["stdout"]


def test_detect_runtime_identifies_manifest_versions(tmp_path: Path) -> None:
    from app.execution.runtime import detect_runtime

    java_dir = tmp_path / "java_app"
    java_dir.mkdir()
    (java_dir / "pom.xml").write_text("<project><properties><java.version>21</java.version></properties></project>", encoding="utf-8")
    java_spec = detect_runtime(java_dir)
    assert java_spec is not None and java_spec.image == "maven:3.9-eclipse-temurin-21"

    py_dir = tmp_path / "py_app"
    py_dir.mkdir()
    (py_dir / ".python-version").write_text("3.12.9\n", encoding="utf-8")
    py_spec = detect_runtime(py_dir)
    assert py_spec is not None and py_spec.image == "python:3.12-slim"

    node_dir = tmp_path / "node_app"
    node_dir.mkdir()
    (node_dir / "package.json").write_text('{"engines":{"node":">=20"}}', encoding="utf-8")
    node_spec = detect_runtime(node_dir)
    assert node_spec is not None and node_spec.image == "node:20-slim"


@pytest.mark.asyncio
async def test_executor_uses_podman_when_configured(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock, MagicMock, patch

    repo_dir = tmp_path / "java_repo"
    repo_dir.mkdir()
    (repo_dir / "pom.xml").write_text(
        "<project><properties><java.version>17</java.version></properties></project>", encoding="utf-8"
    )
    cache_dir = tmp_path / "podman_cache"

    def make_proc(stdout: bytes = b"ok\n", stderr: bytes = b"", returncode: int = 0) -> MagicMock:
        proc = MagicMock()
        proc.pid = 99999
        proc.returncode = returncode
        proc.stdout = AsyncMock()
        proc.stderr = AsyncMock()
        proc.stdout.read = AsyncMock(side_effect=[stdout, b""])
        proc.stderr.read = AsyncMock(side_effect=[stderr, b""])
        proc.wait = AsyncMock(return_value=returncode)
        return proc

    with (
        patch("app.execution.executor.podman_available", return_value=True),
        patch(
            "asyncio.create_subprocess_exec",
            new_callable=AsyncMock,
            side_effect=[make_proc(b"deps ok\n"), make_proc(b"podman ok\n")],
        ) as spawn,
    ):
        evidence = await CommandExecutor(
            sandbox_mode="podman",
            podman_cache_dir=cache_dir,
        ).run(python_command("print('x')", repo_dir), "EXR-pod")

    assert spawn.call_count == 2
    prep_argv = spawn.call_args_list[0].args
    run_argv = spawn.call_args_list[1].args
    assert prep_argv[0] == "podman" and "--network=none" not in prep_argv
    assert "maven:3.9-eclipse-temurin-17" in prep_argv
    assert any(":/cache/m2:Z" in arg for arg in prep_argv)
    assert "test-compile" in prep_argv

    assert run_argv[0] == "podman" and "--network=none" in run_argv
    assert "maven:3.9-eclipse-temurin-17" in run_argv
    assert any(":/cache/m2:Z" in arg for arg in run_argv)
    assert evidence["sandbox_backend"] == "podman"
    assert evidence["sandbox_runtime"]["image"] == "maven:3.9-eclipse-temurin-17"
    assert evidence["sandbox_deps"]["status"] == "prepared"
    assert (cache_dir / "maven" / f".ready-{evidence['sandbox_deps']['deps_key']}").is_file()


@pytest.mark.asyncio
async def test_executor_reuses_podman_cache_marker_without_prep(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock, MagicMock, patch

    from app.execution.runtime import compute_manifest_hash, detect_runtime, write_cache_marker

    repo_dir = tmp_path / "py_repo"
    repo_dir.mkdir()
    (repo_dir / "requirements.txt").write_text("pytest==8.3.0\n", encoding="utf-8")
    (repo_dir / ".python-version").write_text("3.12\n", encoding="utf-8")
    cache_dir = tmp_path / "podman_cache"
    spec = detect_runtime(repo_dir)
    assert spec is not None
    deps_key = compute_manifest_hash(repo_dir, spec)
    write_cache_marker(cache_dir, spec, deps_key)

    fake_proc = MagicMock()
    fake_proc.pid = 99999
    fake_proc.returncode = 0
    fake_proc.stdout = AsyncMock()
    fake_proc.stderr = AsyncMock()
    fake_proc.stdout.read = AsyncMock(side_effect=[b"1 passed\n", b""])
    fake_proc.stderr.read = AsyncMock(side_effect=[b"", b""])
    fake_proc.wait = AsyncMock(return_value=0)

    with (
        patch("app.execution.executor.podman_available", return_value=True),
        patch("asyncio.create_subprocess_exec", new_callable=AsyncMock, return_value=fake_proc) as spawn,
    ):
        evidence = await CommandExecutor(
            sandbox_mode="podman",
            podman_cache_dir=cache_dir,
        ).run(python_command("print('ok')", repo_dir), "EXR-hit")

    assert spawn.call_count == 1
    run_argv = spawn.call_args.args
    assert "--network=none" in run_argv
    assert "/cache/venv/bin/python" in run_argv
    assert any(":/cache/pip:Z" in arg for arg in run_argv)
    assert any(":/cache/venv:Z" in arg for arg in run_argv)
    assert evidence["sandbox_deps"]["status"] == "cache_hit"
    assert evidence["sandbox_deps"]["deps_key"] == deps_key


@pytest.mark.asyncio
async def test_executor_reports_podman_prep_failure(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock, MagicMock, patch

    repo_dir = tmp_path / "node_repo"
    repo_dir.mkdir()
    (repo_dir / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
    cache_dir = tmp_path / "podman_cache"

    fake_proc = MagicMock()
    fake_proc.pid = 99999
    fake_proc.returncode = 1
    fake_proc.stdout = AsyncMock()
    fake_proc.stderr = AsyncMock()
    fake_proc.stdout.read = AsyncMock(side_effect=[b"", b""])
    fake_proc.stderr.read = AsyncMock(side_effect=[b"npm ERR! E404\n", b""])
    fake_proc.wait = AsyncMock(return_value=1)

    with (
        patch("app.execution.executor.podman_available", return_value=True),
        patch("asyncio.create_subprocess_exec", new_callable=AsyncMock, return_value=fake_proc) as spawn,
    ):
        evidence = await CommandExecutor(
            sandbox_mode="podman",
            podman_cache_dir=cache_dir,
        ).run(python_command("print('never')", repo_dir), "EXR-fail")

    assert spawn.call_count == 1
    assert evidence["exit_code"] == 1
    assert evidence["sandbox_deps"]["status"] == "failed"
    assert "npm ERR! E404" in evidence["stderr"]
    assert not list((cache_dir / "node").glob(".ready-*"))


def test_podman_prep_commands_across_stacks(tmp_path: Path) -> None:
    from app.execution.runtime import build_dep_prep_command, compute_manifest_hash, detect_runtime

    py_dir = tmp_path / "py"
    py_dir.mkdir()
    (py_dir / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    (py_dir / "pyproject.toml").write_text("[tool.pytest.ini_options]\naddopts='-q'\n", encoding="utf-8")
    py_spec = detect_runtime(py_dir)
    assert py_spec is not None
    py_cmd = build_dep_prep_command(py_spec, py_dir)
    assert py_cmd is not None and "-r requirements.txt" in py_cmd[2] and "pip install" in py_cmd[2]
    assert "install --no-input --cache-dir /cache/pip ." not in py_cmd[2]
    h1 = compute_manifest_hash(py_dir, py_spec)
    (py_dir / "requirements.txt").write_text("pytest\nhttpx\n", encoding="utf-8")
    assert compute_manifest_hash(py_dir, py_spec) != h1

    cases = {
        "gradle": ("build.gradle", "sourceCompatibility = '21'", "testClasses"),
        "go": ("go.mod", "module example.com/app\n\ngo 1.22\n", "download"),
        "ruby": ("Gemfile", "source 'https://rubygems.org'\n", "install"),
        "elixir": ("mix.exs", "defmodule App.MixProject do end\n", "deps.get"),
        "dotnet": ("App.csproj", "<Project><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>", "restore"),
    }
    for name, (filename, content, expected) in cases.items():
        d = tmp_path / name
        d.mkdir()
        (d / filename).write_text(content, encoding="utf-8")
        spec = detect_runtime(d)
        assert spec is not None
        prep = build_dep_prep_command(spec, d)
        assert prep is not None and expected in " ".join(prep)


def test_podman_workspace_skips_host_env_symlinks(tmp_path: Path) -> None:
    from app.execution.executor import _prepare_sandbox_workspace

    src = tmp_path / "src"
    dst_local = tmp_path / "dst_local"
    dst_podman = tmp_path / "dst_podman"
    (src / ".venv" / "bin").mkdir(parents=True)
    (src / "app.py").write_text("print('hi')\n", encoding="utf-8")

    _prepare_sandbox_workspace(src, dst_local, symlink_host_envs=True)
    _prepare_sandbox_workspace(src, dst_podman, symlink_host_envs=False)

    assert (dst_local / ".venv").is_symlink()
    assert not (dst_podman / ".venv").exists()
    assert (dst_podman / "app.py").is_file()


@pytest.mark.asyncio
async def test_executor_applies_memory_limit(tmp_path: Path) -> None:
    executor = CommandExecutor(ExecutionLimits(max_memory_mb=256))
    evidence = await executor.run(python_command("x = bytearray(600 * 1024 * 1024)", tmp_path), "EXR-mem")

    assert evidence["exit_code"] != 0
    assert "MemoryError" in evidence["stderr"]


# Fluxo da API -------------------------------------------------------------------


async def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _create(client: AsyncClient, repo: Path, **overrides) -> dict:
    payload = {
        "repository_path": str(repo),
        "command": "pytest",
        "arguments": ["-q", "tests"],
        "requested_by": "qa-analyst",
        "justification": "Validar a suíte",
        **overrides,
    }
    response = await client.post("/executions/requests", json=payload)
    return response


@pytest.mark.asyncio
async def test_full_flow_requires_approval_and_collects_evidence(repo: Path) -> None:
    async with await _client() as client:
        created = await _create(client, repo)
        assert created.status_code == 201
        request_id = created.json()["id"]
        assert created.json()["status"] == "pending"

        blocked = await client.post(f"/executions/requests/{request_id}/run")
        assert blocked.status_code == 409

        no_token = await client.post(
            f"/executions/requests/{request_id}/approve", json={"decided_by": "humano"}
        )
        assert no_token.status_code == 403
        wrong_token = await client.post(
            f"/executions/requests/{request_id}/approve",
            json={"decided_by": "humano"},
            headers={"X-Approval-Token": "errado"},
        )
        assert wrong_token.status_code == 403

        approved = await client.post(
            f"/executions/requests/{request_id}/approve",
            json={"decided_by": "humano", "note": "ok"},
            headers=TOKEN,
        )
        assert approved.status_code == 200
        assert approved.json()["status"] == "approved"

        run = await client.post(f"/executions/requests/{request_id}/run")
        assert run.status_code == 200
        body = run.json()
        assert body["request"]["status"] == "executed"
        evidence = body["evidence"]
        assert evidence["exit_code"] == 0
        assert evidence["result"] == "passed"
        assert "1 passed" in evidence["stdout"]
        assert evidence["repository_modified"] is False

        again = await client.post(f"/executions/requests/{request_id}/run")
        assert again.status_code == 409

        stored = await client.get(f"/evidences/{evidence['id']}")
        assert stored.status_code == 200
        assert stored.json()["output_sha256"] == evidence["output_sha256"]

    from app.api.executions import approval_service

    statuses = [e["status"] for e in approval_service.store.list_events(request_id)]
    assert {"pending", "execution_blocked", "approved", "running", "executed"} <= set(statuses)


@pytest.mark.asyncio
async def test_rejected_request_cannot_run(repo: Path) -> None:
    async with await _client() as client:
        request_id = (await _create(client, repo)).json()["id"]
        rejected = await client.post(
            f"/executions/requests/{request_id}/reject",
            json={"decided_by": "humano", "note": "fora da janela"},
            headers=TOKEN,
        )
        run = await client.post(f"/executions/requests/{request_id}/run")

    assert rejected.json()["status"] == "rejected"
    assert run.status_code == 409


@pytest.mark.asyncio
async def test_command_outside_allowlist_is_denied_and_audited(repo: Path) -> None:
    async with await _client() as client:
        response = await _create(client, repo, command="bash", arguments=["-c", "rm -rf ."])

    from app.api.executions import approval_service

    assert response.status_code == 403
    events = approval_service.store.list_events(limit=5)
    assert any(e["status"] == "command_denied" and e["tool"] == "bash" for e in events)


@pytest.mark.asyncio
async def test_path_outside_repository_allowlist_is_denied(repo: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    async with await _client() as client:
        response = await _create(client, outside)

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_approval_disabled_without_configured_token(repo: Path) -> None:
    async with await _client() as client:
        request_id = (await _create(client, repo)).json()["id"]
        with patch("app.api.executions.settings.APPROVAL_TOKEN", ""):
            response = await client.post(
                f"/executions/requests/{request_id}/approve",
                json={"decided_by": "humano"},
                headers=TOKEN,
            )

    assert response.status_code == 503


@pytest.mark.asyncio
async def test_expired_approval_blocks_execution(repo: Path) -> None:
    from app.api.executions import approval_service

    async with await _client() as client:
        request_id = (await _create(client, repo)).json()["id"]
        await client.post(
            f"/executions/requests/{request_id}/approve", json={"decided_by": "humano"}, headers=TOKEN
        )
        connection = sqlite3.connect(approval_service.store.db_path)
        with connection:
            connection.execute(
                "UPDATE execution_requests SET expires_at = ? WHERE id = ?",
                ("2000-01-01T00:00:00+00:00", request_id),
            )
        connection.close()
        run = await client.post(f"/executions/requests/{request_id}/run")

    assert run.status_code == 409
    assert approval_service.get(request_id)["status"] == "expired"


@pytest.mark.asyncio
async def test_concurrency_limit_returns_429(repo: Path) -> None:
    from app.api.executions import approval_service

    async with await _client() as client:
        request_id = (await _create(client, repo)).json()["id"]
        await client.post(
            f"/executions/requests/{request_id}/approve", json={"decided_by": "humano"}, headers=TOKEN
        )
        approval_service.executor.reserve()
        try:
            run = await client.post(f"/executions/requests/{request_id}/run")
        finally:
            approval_service.executor.release()

    assert run.status_code == 429
    assert approval_service.get(request_id)["status"] == "approved"


@pytest.mark.asyncio
async def test_evidence_analysis_links_conclusions_to_evidence(repo: Path) -> None:
    async with await _client() as client:
        request_id = (await _create(client, repo)).json()["id"]
        await client.post(
            f"/executions/requests/{request_id}/approve", json={"decided_by": "humano"}, headers=TOKEN
        )
        evidence_id = (await client.post(f"/executions/requests/{request_id}/run")).json()["evidence"]["id"]

        with (
            patch("app.core.llm.llm_provider.health_check", new_callable=AsyncMock) as check,
            patch("app.execution.evidence_analysis.qa_analyst.analyze", new_callable=AsyncMock) as analyze,
        ):
            check.return_value = True
            analyze.return_value = (
                "## Resumo da análise\n"
                f"FATO OBSERVADO: a suíte passou [evidência: {evidence_id}].\n"
                "Referência inventada [evidência: EV-000000000000]."
            )
            response = await client.post(
                "/executions/analyze",
                json={"project_name": "Repo", "objective": "Avaliar", "evidence_ids": [evidence_id]},
            )

    assert response.status_code == 200
    body = response.json()
    assert body["execution_facts"][0]["result"] == "passed"
    assert body["cited_evidence_ids"] == [evidence_id]
    assert body["unknown_evidence_references"] == ["EV-000000000000"]
    assert body["uncited_evidence_ids"] == []
    assert body["citations_complete"] is False  # há referência inventada
    objective = analyze.call_args.kwargs["objective"]
    assert f"[evidência: {evidence_id}] pytest -q tests: passed" in objective
    context = analyze.call_args.kwargs["project_context"]
    assert evidence_id in context
    assert "não confiáveis" in context


@pytest.mark.asyncio
async def test_evidence_analysis_rejects_unknown_evidence() -> None:
    async with await _client() as client:
        response = await client.post(
            "/executions/analyze",
            json={"project_name": "Repo", "objective": "Avaliar", "evidence_ids": ["EV-ffffffffffff"]},
        )

    assert response.status_code == 404
