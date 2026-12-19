"""Padrões de segredos compartilhados pela leitura de repositórios e pelo envio ao modelo.

Há duas camadas de redação:

* Completa (``RepositoryInspector.redact_secrets``): além dos formatos abaixo,
  redige atribuições com nome sensível (``password = "x"``). Aplicada ao que é
  lido do repositório, a logs e relatos e ao texto livre do QA Analyst.
* No envio ao modelo (``redact_unambiguous_secrets``): só formatos que ninguém
  inventa como dado de exemplo (chave PEM, ``sk-…``, tokens GitHub, AWS e
  Slack). Ficam de fora atribuições (``password=senha123``), credencial em URL
  (``socks5://user:pass@host``, ``postgresql://user:pass@localhost/test``),
  JWT e ``Bearer``: aparecem como dados de teste legítimos, e trocá-los pelo
  marcador estragaria os casos e os testes gerados. Esses continuam redigidos
  na leitura do repositório, de logs e relatos.
"""

import re

REDACTED = "<REDACTED_SECRET>"

# Credenciais embutidas em URLs: scheme://usuario:senha@host.
URL_CREDENTIAL_PATTERN = re.compile(
    r"(?i)(?P<prefix>\b[a-z][a-z0-9+.-]*://[^/\s:@]+:)(?P<secret>[^/\s@]+)(?P<suffix>@)"
)

_BEARER_PATTERN = re.compile(r"(?i)(?<=bearer )[A-Za-z0-9._~+/=-]{16,}")

# Formatos conhecidos de tokens e chaves, mesmo sem nome de variável.
KNOWN_TOKEN_PATTERNS = (
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
    ),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}"),
    _BEARER_PATTERN,
)

_JWT_PATTERN = KNOWN_TOKEN_PATTERNS[6]
_SEND_GUARD_PATTERNS = tuple(
    p for p in KNOWN_TOKEN_PATTERNS if p is not _BEARER_PATTERN and p is not _JWT_PATTERN
)


def redact_unambiguous_secrets(text: str) -> tuple[str, int]:
    """Redige formatos inequívocos de segredo. Devolve o texto e quantos foram trocados."""
    count = 0
    for pattern in _SEND_GUARD_PATTERNS:
        text, replaced = pattern.subn(REDACTED, text)
        count += replaced
    return text, count
