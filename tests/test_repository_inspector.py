from pathlib import Path

import pytest

from app.repositories.inspector import RepositoryAccessError, RepositoryInspector


def test_inspector_lists_safe_metadata_and_skips_secrets(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("print('ok')", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text("def test_ok(): pass", encoding="utf-8")
    (tmp_path / ".env").write_text("TOKEN=secret", encoding="utf-8")
    (tmp_path / "id_rsa").write_text("private", encoding="utf-8")

    inventory = RepositoryInspector([tmp_path]).inspect(str(tmp_path))

    assert inventory.languages == ["Python"]
    assert "app.py" in [item.path for item in inventory.files]
    assert inventory.test_files == ["tests/test_app.py"]
    assert inventory.skipped_files == 2
    assert ".env" not in [item.path for item in inventory.files]


def test_inspector_rejects_path_outside_allowlist(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()

    with pytest.raises(RepositoryAccessError):
        RepositoryInspector([allowed]).inspect(str(outside))


def test_inspector_reads_controlled_content_and_redacts_secrets(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text(
        "Projeto\nTOKEN=do-not-send-this\n", encoding="utf-8"
    )

    content = RepositoryInspector([tmp_path]).read_controlled_content(str(tmp_path))

    assert len(content) == 1
    assert content[0].path == "README.md"
    assert "do-not-send-this" not in content[0].content
    assert "<REDACTED_SECRET>" in content[0].content
    assert content[0].redacted is True


def test_inspector_chunks_content_by_byte_limit(tmp_path: Path) -> None:
    (tmp_path / "one.md").write_text("a" * 10, encoding="utf-8")
    (tmp_path / "two.md").write_text("b" * 10, encoding="utf-8")
    content = RepositoryInspector([tmp_path]).read_controlled_content(str(tmp_path))

    batches = RepositoryInspector.chunk_content(content, max_batch_bytes=12)

    assert len(batches) == 2
    assert [item.path for item in batches[0]] == ["one.md"]


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        ("OPENAI_API_KEY=sk-123", "sk-123"),
        ("AWS_SECRET_ACCESS_KEY=abc123", "abc123"),
        ('{"api_key": "json-secret"}', "json-secret"),
        ("DATABASE_URL=postgres://user:db-pass@host/db", "db-pass"),
        ('client(password="with space")', "with space"),
        ("Authorization: Bearer abcdefghijklmnopqrstuvwxyz", "abcdefghijklmnopqrstuvwxyz"),
        ("value = ghp_abcdefghijklmnopqrstuvwxyz123", "ghp_abcdefghijklmnopqrstuvwxyz123"),
        ("aws = AKIAABCDEFGHIJKLMNOP", "AKIAABCDEFGHIJKLMNOP"),
        (
            "-----BEGIN RSA PRIVATE KEY-----\nMIIEabc\n-----END RSA PRIVATE KEY-----",
            "MIIEabc",
        ),
    ],
)
def test_redact_secrets_covers_common_formats(raw: str, secret: str) -> None:
    redacted = RepositoryInspector.redact_secrets(raw)

    assert secret not in redacted
    assert RepositoryInspector.REDACTED in redacted


@pytest.mark.parametrize(
    "raw",
    ["OLLAMA_MAX_OUTPUT_TOKENS=1200", "max_output_tokens=300,", "OLLAMA_THINK=false"],
)
def test_redact_secrets_keeps_non_secret_values(raw: str) -> None:
    assert RepositoryInspector.redact_secrets(raw) == raw


def test_inspector_skips_env_variants_but_keeps_templates(tmp_path: Path) -> None:
    (tmp_path / ".env.staging").write_text("TOKEN=x", encoding="utf-8")
    (tmp_path / ".envrc").write_text("export TOKEN=x", encoding="utf-8")
    (tmp_path / ".env.example").write_text("TOKEN=", encoding="utf-8")

    inventory = RepositoryInspector([tmp_path]).inspect(str(tmp_path))

    assert [item.path for item in inventory.files] == [".env.example"]
    assert inventory.skipped_files == 2


def test_inspector_explains_skipped_files(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("print('ok')", encoding="utf-8")
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / ".venv" / "lib" / "a.py").write_text("", encoding="utf-8")
    (tmp_path / ".venv" / "lib" / "b.py").write_text("", encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "app.pyc").write_bytes(b"")
    (tmp_path / ".env").write_text("TOKEN=x", encoding="utf-8")
    (tmp_path / "id_rsa").write_text("private", encoding="utf-8")

    inventory = RepositoryInspector([tmp_path]).inspect(str(tmp_path))

    assert inventory.skipped_files == 5
    assert inventory.skipped_breakdown == {
        "diretório ignorado: .venv": 2,
        "arquivo sensível (segredos, chaves ou credenciais)": 2,
        "diretório ignorado: __pycache__": 1,
    }
    assert sum(inventory.skipped_breakdown.values()) == inventory.skipped_files
    assert ".env" not in str(inventory.skipped_breakdown)
