"""Regras determinísticas do QA Reviewer para relatórios (investigações BI- e análises SS-).

Investigações, por linha do relatório:
  citation-invalid        [código: arquivo:linha] que não existe no repositório;
  citation-out-of-context citação fora dos trechos entregues ao modelo (ele não viu a linha);
  citation-mismatch       os nomes citados na frase não estão nas linhas citadas, mas estão no arquivo;
  fact-without-evidence   fato sobre o código sem citação (ou com nomes que não aparecem no código lido);
  hypothesis-without-evidence hipótese sem citação sobre nomes que não aparecem nos trechos lidos;
  invented-name           nome de código que não existe no projeto.
Análises de segurança, por achado:
  secret-leak             valor de segredo no relatório (só <REDACTED_SECRET> é aceito);
  invented-fix            correção da triagem com função, parâmetro ou versão que não existe.
"""

import ast
import builtins
import importlib
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.investigation.service import CODE_CITATION
from app.repositories.inspector import RepositoryInspector
from app.review.generated_tests import issue

BI_CHECKED_SECTIONS = ("Fatos observados", "Hipóteses de causa raiz", "Caso de teste de regressão sugerido")
HEADING = re.compile(r"^##\s+(.+?)\s*:?\s*$")
BACKTICK = re.compile(r"`([^`\n]+)`")
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
CODE_LIKE = re.compile(r"^[A-Za-z_][\w.]*(\(.*\))?$")
# "o código" como código-fonte, não "código de resposta/status/erro/HTTP".
MENTIONS_CODE = re.compile(
    r"(?i)(\blinhas?\s+\d+|\bo código\b(?!\s+(de|HTTP|\d))|\bfunção\b|\bmétodo\b|\bvariável\b)"
)
QUOTED = re.compile(r"[\"“']([^\"”'\n]{6,})[\"”']")
BUILTIN_NAMES = set(dir(builtins))
# Palavras comuns em português/inglês que aparecem entre crases sem ser código.
NOT_CODE = {"true", "false", "none", "null", "utf", "json", "csv", "txt", "http", "https"}
KWARG = re.compile(r"\b([a-z_][a-z0-9_]*)\s*=(?!=)")
CALL = re.compile(r"\b([A-Za-z_][\w.]*)\s*\(")
VERSION = re.compile(r"\b([A-Za-z][\w.-]*)\s*(?:==|>=|<=|~=|\s+vers[aã]o\s+)\s*v?(\d+(?:\.\d+)+)")
# Parâmetros de driver (%s, ?, :nome, $1) só substituem VALORES; nome de banco, tabela ou
# coluna nunca. Ex.: cursor.execute("CREATE DATABASE %s", (nome,)) quebra no Postgres.
PLACEHOLDER = r"[\"'`]?(%s|%\(\w+\)s|\?|:\w+|\$\d+)[\"'`]?"
IDENTIFIER_PARAM = re.compile(
    r"(?i)\b(CREATE|DROP|ALTER|TRUNCATE)\s+(DATABASE|TABLE|SCHEMA|INDEX|VIEW|USER|ROLE)\s+(IF\s+(NOT\s+)?EXISTS\s+)?"
    + PLACEHOLDER
    + r"|\b(FROM|INTO|UPDATE|JOIN)\s+" + PLACEHOLDER + r"(\s|[\"')]|$)"
    + r"|\bORDER\s+BY\s+" + PLACEHOLDER
)
TEXT_FIELDS = ("evidence", "description", "recommendation")
TRIAGE_FIELDS = ("explanation", "impact", "fix")


# Nomes conhecidos --------------------------------------------------------------------------

def identifiers_in(text: str) -> set[str]:
    return set(IDENTIFIER.findall(text))


def project_names(root: Path, files: list[str]) -> set[str]:
    names: set[str] = set()
    for relative in files:
        try:
            names |= identifiers_in((root / relative).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
    return names


def site_packages(root: Path) -> Path | None:
    for venv in (".venv", "venv", "env"):
        found = sorted((root / venv / "lib").glob("python*/site-packages")) if (root / venv / "lib").is_dir() else []
        if found:
            return found[-1]
    return None


@lru_cache(maxsize=64)
def library_names(site: str, module: str, max_files: int = 400) -> frozenset[str]:
    """Identificadores do código-fonte de uma biblioteca instalada no virtualenv do projeto."""
    base = Path(site)
    target = base / module
    paths = list(target.rglob("*.py"))[:max_files] if target.is_dir() else [base / f"{module}.py"]
    names: set[str] = set()
    for path in paths:
        try:
            names |= identifiers_in(path.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            continue
    return frozenset(names)


def imported_modules(source: str) -> set[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            modules.add(node.module.split(".")[0])
    return modules


def code_tokens(text: str) -> list[str]:
    """Nomes de código citados entre crases (`file.read()`, `raw_terms`), sem palavras comuns."""
    tokens = []
    for span in BACKTICK.findall(text):
        span = span.strip()
        if span.startswith("/") or " /" in span:  # rota ou caminho, não nome de código
            continue
        if not CODE_LIKE.match(span.split("(")[0] + ("()" if "(" in span else "")):
            # trecho com operadores ou espaços: pega os identificadores com cara de código
            tokens += [t for t in IDENTIFIER.findall(span) if "_" in t or t[0].isupper()]
            continue
        tokens += [part for part in span.split("(")[0].split(".") if len(part) >= 3]
    return [t for t in tokens if t.lower() not in NOT_CODE]


# Investigações ----------------------------------------------------------------------------

def report_lines(report: str) -> list[tuple[str, int, str]]:
    """(seção, índice da linha, texto) das linhas com conteúdo, fora dos títulos."""
    section = ""
    out = []
    for index, line in enumerate(report.splitlines()):
        heading = HEADING.match(line.strip())
        if heading:
            section = heading.group(1).strip()
            continue
        if line.strip():
            out.append((section, index, line))
    return out


class FileCache:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._lines: dict[str, list[str] | None] = {}

    def lines(self, relative: str) -> list[str] | None:
        if relative not in self._lines:
            try:
                path = (self.root / relative).resolve()
                path.relative_to(self.root)
                self._lines[relative] = path.read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeDecodeError, ValueError):
                self._lines[relative] = None
        return self._lines[relative]

    def excerpt_text(self, excerpts: list[dict[str, Any]]) -> str:
        parts = []
        for e in excerpts:
            lines = self.lines(e["file"]) or []
            parts.append("\n".join(lines[e["start"] - 1:e["end"]]))
        return "\n".join(parts)


def review_bi_line(
    section: str,
    text: str,
    excerpts: list[dict[str, Any]],
    files: FileCache,
    known_names: set[str],
) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    if section not in BI_CHECKED_SECTIONS:
        return issues
    tokens = code_tokens(text)
    excerpt_names = identifiers_in(files.excerpt_text(excerpts))
    citations = list(CODE_CITATION.finditer(text))

    for match in citations:
        file, start = match.group(1), int(match.group(2))
        end = int(match.group(3) or start)
        lines = files.lines(file)
        if lines is None or start < 1 or end > len(lines) or end < start:
            issues.append(issue("citation-invalid", "rejeitar", f"{match.group(0)} não existe no repositório."))
            continue
        if not any(e["file"] == file and e["start"] <= start and end <= e["end"] for e in excerpts):
            issues.append(issue(
                "citation-out-of-context", "rejeitar",
                f"{match.group(0)} está fora dos trechos lidos na investigação: a afirmação não tem base.",
            ))
            continue
        file_names = identifiers_in("\n".join(lines))
        cited = identifiers_in("\n".join(lines[max(0, start - 3):end + 2]))  # tolerância de 2 linhas
        in_file = [t for t in tokens if t in file_names]
        if in_file and not any(t in cited for t in in_file):
            issues.append(issue(
                "citation-mismatch", "ajustar",
                f"{match.group(0)} não contém {', '.join(sorted(set(in_file))[:3])}, citados na frase.",
            ))

    invented = sorted({t for t in tokens if t not in known_names and t not in BUILTIN_NAMES})
    if invented:
        issues.append(issue(
            "invented-name", "ajustar", f"Nomes que não existem no projeto: {', '.join(invented[:4])}.",
        ))
    if section == "Fatos observados" and not citations and (tokens or MENTIONS_CODE.search(text)):
        unseen = [t for t in tokens if t not in excerpt_names and t not in BUILTIN_NAMES]
        if tokens and len(unseen) == len(tokens):
            issues.append(issue(
                "fact-without-evidence", "rejeitar",
                "Fato sobre o código sem citação, com nomes que não aparecem nos trechos lidos.",
            ))
        else:
            issues.append(issue(
                "fact-without-evidence", "ajustar",
                "Fato sobre o código sem citação: indique [código: arquivo:linha].",
            ))
    if section == "Hipóteses de causa raiz" and not citations and tokens:
        # Aqui exceções nativas contam: "não trata UnicodeDecodeError" sem ter lido o trecho.
        if not any(t in excerpt_names for t in tokens):
            issues.append(issue(
                "hypothesis-without-evidence", "ajustar",
                f"Hipótese sobre {', '.join(sorted(set(tokens))[:3])} sem citação, e esses nomes não "
                "aparecem nos trechos lidos na investigação.",
            ))
    return issues


# Análises de segurança --------------------------------------------------------------------

def finding_texts(finding: dict[str, Any]) -> dict[str, str]:
    texts = {f: str(finding.get(f) or "") for f in TEXT_FIELDS}
    triage = finding.get("triage") or {}
    texts |= {f"triage.{f}": str(triage.get(f) or "") for f in TRIAGE_FIELDS}
    return {k: v for k, v in texts.items() if v}


def secret_literals(finding: dict[str, Any], files: FileCache) -> list[str]:
    """Literais da linha do segredo no código (a regra hardcoded-secret só guarda o redigido)."""
    if finding.get("rule") != "hardcoded-secret" or not finding.get("file"):
        return []
    lines = files.lines(finding["file"]) or []
    line = lines[finding["line"] - 1] if 0 < finding.get("line", 0) <= len(lines) else ""
    literals = re.findall(r"[\"']([^\"'\s]{6,})[\"']", line)
    literals += re.findall(r"://[^:/\s]+:([^@\s]{4,})@", line)  # senha embutida em URL
    return [lit for lit in literals if "REDACTED" not in lit]


def leaked(finding: dict[str, Any], files: FileCache) -> list[str]:
    literals = secret_literals(finding, files)
    fields = []
    for field, text in finding_texts(finding).items():
        if RepositoryInspector.redact_secrets(text) != text or any(lit in text for lit in literals):
            fields.append(field)
    return fields


def redact_finding(finding: dict[str, Any], files: FileCache) -> dict[str, Any]:
    literals = secret_literals(finding, files)

    def clean(text: str) -> str:
        for lit in literals:
            text = text.replace(lit, "<REDACTED_SECRET>")
        return RepositoryInspector.redact_secrets(text)

    new = {**finding, **{f: clean(finding[f]) for f in TEXT_FIELDS if finding.get(f)}}
    if finding.get("triage"):
        new["triage"] = {**finding["triage"], **{
            f: clean(finding["triage"][f]) for f in TRIAGE_FIELDS if finding["triage"].get(f)
        }}
    return new


def pinned_versions(root: Path) -> dict[str, str]:
    pins: dict[str, str] = {}
    for name in ("requirements.txt", "requirements-dev.txt"):
        try:
            text = (root / name).read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            m = re.match(r"\s*([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?\s*==\s*([\w.]+)", line)
            if m:
                pins[m.group(1).lower().replace("_", "-")] = m.group(2)
    return pins


# Só módulos sem efeito colateral ao importar (o texto vem do modelo: nada de antigravity/this).
SAFE_STDLIB = {
    "os", "sys", "re", "json", "hashlib", "hmac", "secrets", "subprocess", "shlex", "pathlib", "tempfile",
    "ssl", "urllib", "html", "base64", "uuid", "datetime", "time", "logging", "sqlite3", "shutil",
    "pickle", "yaml", "string", "ipaddress", "mimetypes", "zipfile", "tarfile",
} & set(sys.stdlib_module_names)


def stdlib_names(code: str) -> set[str]:
    """Partes de chamadas `modulo.funcao(` da biblioteca padrão que existem de verdade."""
    valid: set[str] = set()
    for call in CALL.findall(code):
        parts = call.split(".")
        if len(parts) < 2 or parts[0] not in SAFE_STDLIB:
            continue
        try:
            target: Any = importlib.import_module(parts[0])
            for part in parts[1:]:
                target = getattr(target, part)
        except (ImportError, AttributeError):
            continue  # os.funcao_inventada continua desconhecida
        valid |= set(parts)
    return valid


def invented_in_fix(
    fix: str, finding: dict[str, Any], files: FileCache, known_names: set[str], pins: dict[str, str]
) -> list[str]:
    """Nomes e versões da correção que não existem no projeto nem nas bibliotecas instaladas."""
    problems = []
    # Código entre crases e chamadas com ponto fora delas (os.getenv(...)).
    code = " ".join(BACKTICK.findall(fix)) + " " + " ".join(re.findall(r"\b[a-z_]\w*\.[\w.]+\([^)]*\)", fix))
    names = set(KWARG.findall(code)) | {
        part for call in CALL.findall(code) for part in call.split(".") if len(part) >= 3
    }
    names -= stdlib_names(code)
    unknown = {n for n in names if n not in known_names and n not in BUILTIN_NAMES and n.lower() not in NOT_CODE}
    site = site_packages(files.root)
    if unknown and site is not None:
        source = "\n".join(files.lines(finding.get("file") or "") or [])
        library: set[str] = set()
        for module in imported_modules(source):
            library |= library_names(str(site), module)
        unknown -= library
        if unknown:
            problems.append(f"nomes que não existem no projeto nem nas bibliotecas importadas: {', '.join(sorted(unknown)[:4])}")
    if IDENTIFIER_PARAM.search(fix):
        problems.append(
            "parâmetro de driver no lugar de nome de banco, tabela ou coluna (o SQL só aceita parâmetro "
            "em valores; use uma lista permitida e quoting de identificador, como psycopg2.sql.Identifier)"
        )
    for package, version in VERSION.findall(fix):
        pinned = pins.get(package.lower().replace("_", "-"))
        if pinned and pinned != version:
            problems.append(f"versão {package} {version} citada, mas o projeto fixa {pinned}")
    return problems


def review_finding(
    finding: dict[str, Any], files: FileCache, known_names: set[str], pins: dict[str, str]
) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    fields = leaked(finding, files)
    if fields:
        issues.append(issue(
            "secret-leak", "rejeitar", f"Valor de segredo no relatório (campos: {', '.join(fields)}).",
        ))
    fix = (finding.get("triage") or {}).get("fix") or ""
    for problem in invented_in_fix(fix, finding, files, known_names, pins):
        issues.append(issue("invented-fix", "ajustar", f"Correção sugerida com {problem}."))
    return issues
