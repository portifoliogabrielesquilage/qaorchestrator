"""Regras determinísticas do Security Tester (Fase 7b).

Análise estática por AST e leitura de arquivos de dependência: nada do
repositório é executado nem importado. Cada achado aponta arquivo:linha e traz
a evidência já redigida (segredos nunca aparecem no achado).

Limitações conhecidas:
- SQL montado em variável antes do execute() não é rastreado (só o argumento direto);
- rotas e autenticação: só FastAPI (decoradores router.get/post/...), com
  Depends/Security nos parâmetros, no decorador, no APIRouter, no FastAPI ou
  no include_router de um módulo resolvível;
- dependências: só versão sem pin; não há consulta a bases de CVE.
"""

import ast
import re
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.repositories.inspector import RepositoryInspector
from app.test_design.units import (
    HTTP_METHODS,
    MAX_SOURCE_FILE_BYTES,
    _absolute_module,
    _module_file,
    _route,
    router_prefixes,
)

SEVERITIES = ["critica", "alta", "media", "baixa"]
SEVERITY_ORDER = {name: index for index, name in enumerate(SEVERITIES)}
MAX_FINDINGS = 200
MAX_EVIDENCE_CHARS = 240

RULES: dict[str, dict[str, str]] = {
    "code-injection": {
        "category": "codigo",
        "title": "eval/exec com conteúdo dinâmico",
        "description": "Código montado em tempo de execução é avaliado; entrada controlada por terceiros vira execução de código.",
        "recommendation": "Remova eval/exec. Para dados use json.loads ou ast.literal_eval; para lógica, um mapa de funções permitidas.",
        "cwe": "CWE-95",
    },
    "command-injection": {
        "category": "codigo",
        "title": "Comando de sistema montado com shell",
        "description": "O comando passa por um shell; caracteres como ; | $() na entrada executam outros comandos.",
        "recommendation": "Use subprocess com lista de argumentos e shell=False; nunca concatene entrada no comando.",
        "cwe": "CWE-78",
    },
    "sql-injection": {
        "category": "codigo",
        "title": "SQL montado com interpolação de texto",
        "description": "A consulta é montada com f-string, % ou concatenação; entrada pode alterar o SQL.",
        "recommendation": "Use parâmetros do driver (?, :nome, %s com tupla) ou o query builder do ORM.",
        "cwe": "CWE-89",
    },
    "unsafe-deserialization": {
        "category": "codigo",
        "title": "Desserialização insegura",
        "description": "pickle, marshal e yaml.load sem SafeLoader executam código ao carregar dados maliciosos.",
        "recommendation": "Use JSON ou yaml.safe_load; só desserialize pickle de fonte totalmente confiável.",
        "cwe": "CWE-502",
    },
    "tls-verification-disabled": {
        "category": "codigo",
        "title": "Verificação de certificado TLS desligada",
        "description": "verify=False aceita qualquer certificado e permite interceptação (man-in-the-middle).",
        "recommendation": "Remova verify=False; para CA interna, aponte verify para o arquivo da CA.",
        "cwe": "CWE-295",
    },
    "jwt-verification-disabled": {
        "category": "codigo",
        "title": "JWT decodificado sem verificar a assinatura",
        "description": "Sem verificar a assinatura, qualquer pessoa forja o token.",
        "recommendation": "Verifique a assinatura e fixe a lista de algoritmos aceitos (sem 'none').",
        "cwe": "CWE-347",
    },
    "hardcoded-secret": {
        "category": "codigo",
        "title": "Segredo escrito no código",
        "description": "Senha, token ou chave com valor fixo no código-fonte fica exposto a quem lê o repositório.",
        "recommendation": "Leia de variável de ambiente ou cofre de segredos, sem valor padrão real, e troque o segredo exposto.",
        "cwe": "CWE-798",
    },
    "weak-hash": {
        "category": "codigo",
        "title": "Hash fraco (MD5/SHA-1)",
        "description": "MD5 e SHA-1 têm colisões conhecidas; inadequados para senha, assinatura ou integridade.",
        "recommendation": "Para senhas use bcrypt/argon2; para integridade, SHA-256. Se não for uso de segurança, passe usedforsecurity=False.",
        "cwe": "CWE-327",
    },
    "insecure-temp-file": {
        "category": "codigo",
        "title": "tempfile.mktemp",
        "description": "mktemp devolve um nome sem criar o arquivo; outro processo pode criá-lo antes (corrida).",
        "recommendation": "Use tempfile.NamedTemporaryFile ou mkstemp.",
        "cwe": "CWE-377",
    },
    "path-traversal": {
        "category": "rotas",
        "title": "Caminho de arquivo montado com parâmetro da rota",
        "description": "Um parâmetro da requisição chega ao caminho do arquivo; '../' pode ler ou gravar fora da pasta prevista.",
        "recommendation": "Resolva o caminho e confirme que está dentro da pasta base (Path.resolve().is_relative_to); prefira IDs a nomes de arquivo.",
        "cwe": "CWE-22",
    },
    "route-without-auth": {
        "category": "rotas",
        "title": "Rota sem dependência de autenticação",
        "description": "O projeto autentica outras rotas, mas esta não declara dependência de autenticação.",
        "recommendation": "Adicione a dependência de autenticação na rota ou no router; se for pública por design, documente.",
        "cwe": "CWE-306",
    },
    "no-authentication": {
        "category": "rotas",
        "title": "Nenhuma rota exige autenticação",
        "description": "Nenhuma dependência de autenticação foi encontrada; qualquer cliente que alcance a API usa todas as rotas.",
        "recommendation": "Se a API for exposta além da máquina local, adicione autenticação (por exemplo OAuth2/JWT ou chave de API).",
        "cwe": "CWE-306",
    },
    "cors-wildcard": {
        "category": "rotas",
        "title": "CORS liberado para qualquer origem",
        "description": "allow_origins com '*' deixa qualquer site chamar a API pelo navegador do usuário.",
        "recommendation": "Liste as origens permitidas explicitamente; nunca combine '*' com allow_credentials=True.",
        "cwe": "CWE-942",
    },
    "upload-without-size-limit": {
        "category": "rotas",
        "title": "Upload sem limite de tamanho visível",
        "description": "A rota recebe arquivo e não há verificação de tamanho no código; arquivos enormes esgotam memória ou disco.",
        "recommendation": "Limite o tamanho (verifique o tamanho lido ou Content-Length) e responda 413 acima do limite.",
        "cwe": "CWE-400",
    },
    "unpinned-dependency": {
        "category": "dependencias",
        "title": "Dependências sem versão fixa",
        "description": "Sem versão fixa (==) nem lockfile, cada instalação pode trazer uma versão nova, inclusive comprometida ou vulnerável.",
        "recommendation": "Fixe versões (==) ou use lockfile (poetry.lock, uv.lock); atualize de forma controlada.",
        "cwe": "CWE-1104",
    },
}

SQL_METHODS = {"execute", "executemany", "executescript", "raw", "exec_driver_sql"}
SUBPROCESS_CALLS = {
    "subprocess.run", "subprocess.call", "subprocess.check_call",
    "subprocess.check_output", "subprocess.Popen", "subprocess.getoutput",
    "subprocess.getstatusoutput",
}
DESERIALIZATION_CALLS = {
    "pickle.load", "pickle.loads", "cPickle.load", "cPickle.loads", "dill.load", "dill.loads",
    "marshal.load", "marshal.loads", "shelve.open", "yaml.unsafe_load", "yaml.full_load",
    "jsonpickle.decode",
}
FILE_CALLS = {"open", "FileResponse", "send_file", "send_from_directory", "os.remove", "os.unlink", "shutil.rmtree"}
SECRET_NAME = re.compile(
    r"(?i)(passw(or)?d|passwd|pwd|secret|token|api_?key|apikey|private_?key|access_?key|credential)"
)
AUTH_NAME = re.compile(
    r"(?i)(auth|current_?user|get_?user|token|login|permission|role|admin|verify|security"
    r"|api_?key|jwt|credential|oauth|bearer|guard|require)"
)
# Último segmento do caminho que indica rota pública por natureza (ou a raiz).
PUBLIC_SEGMENT = re.compile(r"(?i)^(|health\w*|docs|redoc|openapi\.json|login|logout|token|register|signup|status|ping|version)$")
UPLOAD_LIMIT_HINT = re.compile(r"(?i)(size|len\(|content[-_]length|max|limit)")
LOCKFILES = ("poetry.lock", "uv.lock", "pdm.lock", "Pipfile.lock")


@dataclass
class Finding:
    id: str
    rule: str
    category: str
    severity: str
    title: str
    file: str
    line: int
    end_line: int
    symbol: str | None
    route: str | None
    evidence: str
    description: str
    recommendation: str
    cwe: str | None
    detail: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ScanResult:
    findings: list[Finding]
    files_scanned: list[str]
    files_skipped: dict[str, str]
    routes_found: int
    routes_with_auth: int
    truncated: bool


# Utilidades de AST ------------------------------------------------------------------


def dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    if isinstance(node, ast.Call):
        return dotted_name(node.func)
    return ""


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    return next((k.value for k in call.keywords if k.arg == name), None)


def _is_true(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _is_false(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is False


def is_dynamic_string(node: ast.expr) -> bool:
    """Texto montado em tempo de execução: f-string com valores, %, + ou .format()."""
    if isinstance(node, ast.JoinedStr):
        return any(isinstance(v, ast.FormattedValue) for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mod, ast.Add)):
        parts = (node.left, node.right)
        has_text = any(
            (isinstance(p, ast.Constant) and isinstance(p.value, str)) or isinstance(p, ast.JoinedStr)
            or is_dynamic_string(p)
            for p in parts
        )
        has_value = any(not isinstance(p, ast.Constant) for p in parts)
        return has_text and has_value
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
        return isinstance(node.func.value, ast.Constant) and bool(node.args or node.keywords)
    return False


def _names_in(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _evidence(lines: list[str], start: int, end: int) -> str:
    text = " ".join(line.strip() for line in lines[start - 1:end]).strip()
    text = RepositoryInspector.redact_secrets(text)
    return text if len(text) <= MAX_EVIDENCE_CHARS else text[:MAX_EVIDENCE_CHARS] + "…"


@dataclass
class _Function:
    node: ast.FunctionDef | ast.AsyncFunctionDef
    symbol: str
    route: str | None
    router: str | None


def _functions(tree: ast.Module, file: str, prefixes: dict[tuple[str, str], str]) -> list[_Function]:
    found: list[_Function] = []

    def add(node: ast.FunctionDef | ast.AsyncFunctionDef, owner: str | None) -> None:
        route = _route(node.decorator_list, prefixes, file)
        router = None
        for decorator in node.decorator_list:
            if (
                isinstance(decorator, ast.Call)
                and isinstance(decorator.func, ast.Attribute)
                and decorator.func.attr in HTTP_METHODS
                and isinstance(decorator.func.value, ast.Name)
            ):
                router = decorator.func.value.id
        found.append(_Function(node, f"{owner}.{node.name}" if owner else node.name, route, router))

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            add(node, None)
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    add(item, node.name)
    return found


def _enclosing(functions: list[_Function], line: int) -> _Function | None:
    candidates = [
        f for f in functions if f.node.lineno <= line <= (f.node.end_lineno or f.node.lineno)
    ]
    return min(candidates, key=lambda f: (f.node.end_lineno or 0) - f.node.lineno, default=None)


# Autenticação --------------------------------------------------------------------------


def _auth_dependency(node: ast.AST) -> bool:
    """Há Depends(x)/Security(x) cujo alvo tem nome de autenticação dentro do nó?"""
    for call in ast.walk(node):
        if isinstance(call, ast.Call) and dotted_name(call.func).split(".")[-1] in {"Depends", "Security"}:
            target = dotted_name(call.args[0]) if call.args else ""
            if dotted_name(call.func).endswith("Security") or (target and AUTH_NAME.search(target)):
                return True
    return False


def _route_has_auth(function: _Function) -> bool:
    node = function.node
    params = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
    defaults = [*node.args.defaults, *node.args.kw_defaults]
    for item in [*(p.annotation for p in params), *defaults]:
        if item is not None and _auth_dependency(item):
            return True
    return any(
        isinstance(d, ast.Call) and (k := _keyword(d, "dependencies")) is not None and _auth_dependency(k)
        for d in node.decorator_list
    )


def _protected_routers(
    root: Path, trees: dict[str, ast.Module]
) -> tuple[set[tuple[str, str]], bool]:
    """Routers protegidos por dependência ((arquivo, variável)) e se o app inteiro é protegido."""
    protected: set[tuple[str, str]] = set()
    whole_app = False
    for file, tree in trees.items():
        imported_modules: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                base = _absolute_module(file, node)
                for alias in node.names:
                    local = alias.asname or alias.name
                    imported_modules[local] = f"{base}.{alias.name}" if base else alias.name
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                name = dotted_name(node.value.func).split(".")[-1]
                deps = _keyword(node.value, "dependencies")
                if deps is None or not _auth_dependency(deps):
                    continue
                if name == "FastAPI":
                    whole_app = True
                elif name == "APIRouter":
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            protected.add((file, target.id))
            if (
                isinstance(node, ast.Call)
                and dotted_name(node.func).endswith("include_router")
                and node.args
                and (deps := _keyword(node, "dependencies")) is not None
                and _auth_dependency(deps)
            ):
                target = node.args[0]
                if isinstance(target, ast.Name):
                    # from pacote.modulo import router
                    qualified = imported_modules.get(target.id, "")
                    module, _, variable = qualified.rpartition(".")
                    module_file = _module_file(root, module) if module else None
                    protected.add((module_file or file, variable or target.id))
                elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
                    # from pacote import modulo; modulo.router
                    module = imported_modules.get(target.value.id, target.value.id)
                    module_file = _module_file(root, module)
                    if module_file:
                        protected.add((module_file, target.attr))
    return protected, whole_app


# Varredura --------------------------------------------------------------------------------


def _code_findings(file: str, tree: ast.Module, source: str, functions: list[_Function]) -> list[dict[str, Any]]:
    lines = source.splitlines()
    raw: list[dict[str, Any]] = []

    def add(rule: str, severity: str, node: ast.AST, **detail: Any) -> None:
        line = getattr(node, "lineno", 1)
        end = getattr(node, "end_lineno", line) or line
        if rule == "hardcoded-secret":
            # Nunca reproduz a linha: só o nome, com o valor substituído.
            evidence = (
                f"{detail['label']}: {RepositoryInspector.REDACTED}" if "label" in detail
                else f"{detail.get('name')} = {RepositoryInspector.REDACTED}"
            )
        else:
            evidence = _evidence(lines, line, min(end, line + 4))
        raw.append({"rule": rule, "severity": severity, "file": file, "line": line,
                    "end_line": min(end, line + 4), "evidence": evidence, "detail": detail or None})

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = dotted_name(node.func)
            last = name.split(".")[-1]
            first = node.args[0] if node.args else None

            if name in {"eval", "exec"} and first is not None and not isinstance(first, ast.Constant):
                add("code-injection", "critica", node)
            elif name in SUBPROCESS_CALLS and _is_true(_keyword(node, "shell")):
                command = first if first is not None else _keyword(node, "args")
                dynamic = command is not None and not isinstance(command, ast.Constant)
                add("command-injection", "critica" if dynamic else "media", node)
            elif name in {"os.system", "os.popen"} and first is not None and not isinstance(first, ast.Constant):
                add("command-injection", "critica", node)
            elif (last in SQL_METHODS or name in {"text", "sqlalchemy.text"}) and first is not None and is_dynamic_string(first):
                add("sql-injection", "alta", node, variables=sorted(_names_in(first)))
            elif name in DESERIALIZATION_CALLS:
                add("unsafe-deserialization", "alta", node)
            elif name == "yaml.load":
                loader = _keyword(node, "Loader") or (node.args[1] if len(node.args) > 1 else None)
                if loader is None or "Safe" not in dotted_name(loader):
                    add("unsafe-deserialization", "alta", node)
            elif name.endswith("jwt.decode"):
                options = _keyword(node, "options")
                disabled = _is_false(_keyword(node, "verify")) or (
                    isinstance(options, ast.Dict)
                    and any(
                        isinstance(k, ast.Constant) and k.value == "verify_signature" and _is_false(v)
                        for k, v in zip(options.keys, options.values)
                    )
                )
                if disabled:
                    add("jwt-verification-disabled", "alta", node)
            elif _is_false(_keyword(node, "verify")):
                add("tls-verification-disabled", "media", node)
            elif name in {"hashlib.md5", "hashlib.sha1"} or (
                name == "hashlib.new" and isinstance(first, ast.Constant)
                and str(first.value).lower() in {"md5", "sha1"}
            ):
                if not _is_false(_keyword(node, "usedforsecurity")):
                    add("weak-hash", "baixa", node)
            elif name == "tempfile.mktemp":
                add("insecure-temp-file", "media", node)

            if name in FILE_CALLS and first is not None:
                function = _enclosing(functions, node.lineno)
                if function and function.route:
                    params = {a.arg for a in [*function.node.args.args, *function.node.args.kwonlyargs]}
                    used = sorted(_names_in(first) & params)
                    if used:
                        add("path-traversal", "alta", node, parameters=used)

        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = node.value
            for target in targets:
                name = dotted_name(target) if not isinstance(target, ast.Tuple) else ""
                if name and _looks_like_secret(name, value):
                    add("hardcoded-secret", "alta", node, name=name.split(".")[-1])
        elif isinstance(node, ast.keyword) and node.arg and _looks_like_secret(node.arg, node.value):
            add("hardcoded-secret", "alta", node.value, name=node.arg)
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and isinstance(key.value, str) and _looks_like_secret(key.value, value):
                    add("hardcoded-secret", "alta", value, name=key.value)

        if isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) >= 16:
            value = node.value
            if RepositoryInspector.URL_CREDENTIAL_PATTERN.search(value):
                add("hardcoded-secret", "alta", node, label="URL com credencial embutida")
            elif any(p.search(value) for p in RepositoryInspector.KNOWN_TOKEN_PATTERNS):
                add("hardcoded-secret", "alta", node, label="texto no formato de token ou chave conhecido")
    return raw


def _looks_like_secret(name: str, value: ast.expr | None) -> bool:
    if not SECRET_NAME.search(name) or not isinstance(value, ast.Constant) or not isinstance(value.value, str):
        return False
    text = value.value.strip()
    if len(text) < 8 or re.fullmatch(r"[A-Z0-9_]+", text):  # vazio, curto ou nome de variável de ambiente
        return False
    if re.fullmatch(r"[a-z_ ]+", text):  # palavra comum: "password", "bearer token"
        return False
    if re.match(r"(?i)^https?://", text) and "@" not in text:
        return False
    if re.search(r"(?i)(url|endpoint|header|field|type|name|prefix|path|file|algorithm)$", name):
        return False
    return True


def _route_findings(
    file: str, source: str, functions: list[_Function], protected: set[tuple[str, str]], whole_app: bool,
    project_has_auth: bool,
) -> tuple[list[dict[str, Any]], int, int]:
    lines = source.splitlines()
    raw: list[dict[str, Any]] = []
    routes = auth_routes = 0
    for function in functions:
        if not function.route:
            continue
        routes += 1
        node = function.node
        has_auth = whole_app or (file, function.router or "") in protected or _route_has_auth(function)
        auth_routes += has_auth
        method, _, path = function.route.partition(" ")
        if project_has_auth and not has_auth and not PUBLIC_SEGMENT.match(path.rstrip("/").rsplit("/", 1)[-1]):
            raw.append({
                "rule": "route-without-auth",
                "severity": "alta" if method in {"POST", "PUT", "PATCH", "DELETE"} else "media",
                "file": file, "line": node.lineno, "end_line": node.lineno,
                "evidence": _evidence(lines, node.lineno, node.lineno), "detail": None,
            })
        uploads = [
            a.arg for a in [*node.args.args, *node.args.kwonlyargs]
            if a.annotation is not None and "UploadFile" in ast.unparse(a.annotation)
        ]
        if uploads and not _has_size_check(node):
            raw.append({
                "rule": "upload-without-size-limit", "severity": "media", "file": file,
                "line": node.lineno, "end_line": node.lineno,
                "evidence": _evidence(lines, node.lineno, node.lineno), "detail": {"parameters": uploads},
            })
    return raw, routes, auth_routes


def _has_size_check(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Uma comparação envolvendo tamanho/limite, ou uma resposta 413, no corpo da rota."""
    for child in ast.walk(node):
        if isinstance(child, ast.Compare) and UPLOAD_LIMIT_HINT.search(ast.unparse(child)):
            return True
        if isinstance(child, ast.Constant) and child.value == 413:
            return True
        if isinstance(child, ast.Attribute) and "413" in child.attr:
            return True
    return False


def _cors_findings(file: str, tree: ast.Module, source: str) -> list[dict[str, Any]]:
    lines = source.splitlines()
    raw = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and dotted_name(node.func).endswith("add_middleware") and node.args):
            continue
        if not dotted_name(node.args[0]).endswith("CORSMiddleware"):
            continue
        origins = _keyword(node, "allow_origins")
        regex = _keyword(node, "allow_origin_regex")
        wildcard = (
            isinstance(origins, (ast.List, ast.Tuple, ast.Set))
            and any(isinstance(e, ast.Constant) and e.value == "*" for e in origins.elts)
        ) or (isinstance(regex, ast.Constant) and str(regex.value) in {".*", "^.*$", ".+"})
        if wildcard:
            credentials = _is_true(_keyword(node, "allow_credentials"))
            end = min(node.end_lineno or node.lineno, node.lineno + 4)
            raw.append({
                "rule": "cors-wildcard", "severity": "alta" if credentials else "media", "file": file,
                "line": node.lineno, "end_line": end, "evidence": _evidence(lines, node.lineno, end),
                "detail": {"allow_credentials": credentials},
            })
    return raw


REQUIREMENT = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?\s*(.*)$")


def _pinned(spec: str) -> bool:
    spec = spec.split(";")[0]
    return "==" in spec or "===" in spec


def dependency_findings(root: Path, files: list[str]) -> list[dict[str, Any]]:
    raw: list[dict[str, Any]] = []
    has_lock = any(Path(f).name in LOCKFILES for f in files)
    for relative in files:
        name = Path(relative).name
        unpinned: list[tuple[int, str]] = []
        if re.fullmatch(r"requirements[\w.-]*\.(txt|in)", name):
            if name.endswith(".in"):
                continue  # entrada do pip-tools; o .txt gerado é que conta
            try:
                lines = (root / relative).read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeDecodeError):
                continue
            for number, line in enumerate(lines, start=1):
                line = line.split(" #")[0].strip()
                if not line or line.startswith(("#", "-", "git+", "http://", "https://", "file:")) or " @ " in line:
                    continue
                match = REQUIREMENT.match(line)
                if match and not _pinned(match.group(3)):
                    unpinned.append((number, match.group(1)))
        elif name == "pyproject.toml" and not has_lock:
            try:
                data = tomllib.loads((root / relative).read_text(encoding="utf-8"))
                text_lines = (root / relative).read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
                continue
            specs = [str(d) for d in data.get("project", {}).get("dependencies", [])]
            for package, version in data.get("tool", {}).get("poetry", {}).get("dependencies", {}).items():
                if package.lower() == "python":
                    continue
                version = version.get("version", "*") if isinstance(version, dict) else str(version)
                specs.append(f"{package}{'==' if version[:1].isdigit() else ''}{version}")
            for spec in specs:
                match = REQUIREMENT.match(spec)
                if match and not _pinned(match.group(3)):
                    number = next(
                        (i for i, t in enumerate(text_lines, start=1) if match.group(1) in t), 1
                    )
                    unpinned.append((number, match.group(1)))
        if unpinned:
            names = [n for _, n in unpinned]
            raw.append({
                "rule": "unpinned-dependency", "severity": "baixa", "file": relative,
                "line": unpinned[0][0], "end_line": unpinned[0][0],
                "evidence": ", ".join(names[:15]) + (f" (+{len(names) - 15})" if len(names) > 15 else ""),
                "detail": {"packages": names, "lockfile": has_lock},
            })
    return raw


def scan_repository(
    inspector: RepositoryInspector, repository_path: str, paths: list[str] | None = None, max_files: int = 500
) -> ScanResult:
    root = inspector.validate_path(repository_path)
    inventory = inspector.inspect(str(root), max_files=max_files)
    selected = [p.strip("/") for p in (paths or []) if p.strip("/")]
    for prefix in selected:
        candidate = (root / prefix).resolve()
        if ".." in Path(prefix).parts or (candidate != root and root not in candidate.parents):
            raise ValueError(f"Caminho fora do repositório: '{prefix}'.")

    def wanted(relative: str) -> bool:
        return not selected or any(relative == p or relative.startswith(p + "/") for p in selected)

    python_files = [
        f.path for f in inventory.files
        if f.extension == ".py" and f.path not in inventory.test_files and not f.path.startswith("tests/generated/")
    ]
    trees: dict[str, ast.Module] = {}
    sources: dict[str, str] = {}
    skipped: dict[str, str] = {}
    for relative in python_files:
        path = root / relative
        if path.is_symlink() or path.stat().st_size > MAX_SOURCE_FILE_BYTES:
            skipped[relative] = "link simbólico ou arquivo grande demais"
            continue
        try:
            sources[relative] = path.read_text(encoding="utf-8")
            trees[relative] = ast.parse(sources[relative], filename=relative)
        except (OSError, UnicodeDecodeError, SyntaxError) as error:
            sources.pop(relative, None)
            skipped[relative] = f"não foi possível analisar ({type(error).__name__})"

    prefixes = router_prefixes(root, list(trees))
    protected, whole_app = _protected_routers(root, trees)
    functions = {file: _functions(tree, file, prefixes) for file, tree in trees.items()}
    project_has_auth = whole_app or bool(protected) or any(
        _route_has_auth(f) for fs in functions.values() for f in fs if f.route
    )

    raw: list[dict[str, Any]] = []
    routes = auth_routes = 0
    first_route_file = None
    for file, tree in trees.items():
        if not wanted(file):
            continue
        raw += _code_findings(file, tree, sources[file], functions[file])
        found, count, with_auth = _route_findings(
            file, sources[file], functions[file], protected, whole_app, project_has_auth
        )
        raw += found
        routes += count
        auth_routes += with_auth
        if count and first_route_file is None:
            first_route_file = file
        raw += _cors_findings(file, tree, sources[file])
    if routes and not project_has_auth:
        raw.append({
            "rule": "no-authentication", "severity": "media", "file": first_route_file or "", "line": 1,
            "end_line": 1, "evidence": f"{routes} rota(s) sem nenhuma dependência de autenticação no projeto",
            "detail": {"routes": routes},
        })
    raw += dependency_findings(root, [f.path for f in inventory.files if wanted(f.path)])

    # Um achado por regra e posição.
    unique: dict[tuple[str, str, int], dict[str, Any]] = {}
    for item in raw:
        unique.setdefault((item["rule"], item["file"], item["line"]), item)
    ordered = sorted(unique.values(), key=lambda i: (SEVERITY_ORDER[i["severity"]], i["file"], i["line"]))
    truncated = len(ordered) > MAX_FINDINGS
    findings = []
    for index, item in enumerate(ordered[:MAX_FINDINGS], start=1):
        meta = RULES[item["rule"]]
        function = _enclosing(functions.get(item["file"], []), item["line"])
        findings.append(Finding(
            id=f"SF-{index:03d}", rule=item["rule"], category=meta["category"], severity=item["severity"],
            title=meta["title"], file=item["file"], line=item["line"], end_line=item["end_line"],
            symbol=function.symbol if function else None, route=function.route if function else None,
            evidence=item["evidence"], description=meta["description"],
            recommendation=meta["recommendation"], cwe=meta["cwe"], detail=item["detail"],
        ))
    return ScanResult(
        findings=findings,
        files_scanned=[f for f in trees if wanted(f)],
        files_skipped=skipped,
        routes_found=routes,
        routes_with_auth=auth_routes,
        truncated=truncated,
    )


def code_excerpt(root: Path, finding: dict[str, Any], context: int = 8, max_bytes: int = 1_400) -> str:
    """Trecho numerado e redigido ao redor do achado, para a triagem do modelo."""
    if finding["category"] == "dependencias" or not finding["file"].endswith(".py"):
        return finding["evidence"]
    try:
        lines = (root / finding["file"]).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return finding["evidence"]
    start = max(1, finding["line"] - context)
    end = min(len(lines), finding["end_line"] + context)
    text = "\n".join(f"{n:>5} | {lines[n - 1]}" for n in range(start, end + 1))
    text = RepositoryInspector.redact_secrets(text)
    encoded = text.encode("utf-8")
    return encoded[:max_bytes].decode("utf-8", errors="ignore") if len(encoded) > max_bytes else text
