"""Síntese final do Project Analyst: entrada compacta, dois níveis e conferência de citações.

Os limites ficam em ``SynthesisLimits`` ao lado de ``ChunkLimits`` para que a
etapa 3 (perfis por modelo) possa ajustá-los sem mexer no agente.
"""

from dataclasses import dataclass
from pathlib import PurePosixPath
import re
from time import perf_counter
from typing import Any

from app.agents.project_analyst import SYNTHESIS_GROUPS, SYNTHESIS_SECTIONS, project_analyst
from app.core.llm import describe_llm, get_llm_provider
from app.core.llm.profiles import ModelProfile

SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
MIN_SENTENCE_CHARS = 30
TEST_KINDS = {"teste"}
REQUIRED_CITATION_SECTIONS = (
    "Linguagens, frameworks e dependências",
    "Arquitetura e componentes",
    "Riscos priorizados",
)
HEADING = re.compile(r"^##\s+(?:\d+[.)]\s*)?(.+?)\s*$", re.MULTILINE)
FINDING_CITATION = re.compile(r"\bF-\d{3,}\b")
CODE_SPAN = re.compile(r"`([^`\n]{2,80})`")
FILE_NAME = re.compile(
    r"(?<![/\w.-])(?:[\w.-]+/)*[\w.-]+\.(?:py|js|jsx|ts|tsx|java|kt|go|rs|rb|php|cs|swift|"
    r"scala|c|h|cpp|hpp|sql|sh|md|rst|txt|adoc|yml|yaml|toml|ini|cfg|conf|json)\b"
)
EXACT_CONFIG_FILES = re.compile(r"\b(?:Dockerfile|Makefile|Procfile)\b")
ROUTE_TOKEN = re.compile(r"(?:^|[\s`('\"])(/[a-zA-Z0-9_][a-zA-Z0-9_./{}-]*)(?=$|[\s`)'\",:;?!])")
# Termos de qualificação que o modelo costuma colocar entre crases e não são bibliotecas.
GENERIC_TERMS = {
    "alta", "media", "média", "baixa", "sim", "nao", "não", "ok", "true", "false", "none",
    "null", "todo", "fixme", "get", "post", "put", "patch", "delete", "head", "options",
    "a confirmar", "recomendado", "verificada", "verificado",
}


@dataclass(frozen=True)
class SynthesisLimits:
    # Valores calibrados para qwen3:4b-instruct em CPU (contexto de 4.096 tokens).
    max_input_chars: int = 3_500
    max_summary_chars: int = 160
    max_output_tokens: int = 1_400
    group_max_output_tokens: int = 900
    # True: o modelo devolve itens (frase + citações) num JSON Schema e o sistema
    # monta o texto; citar fora dos IDs verificados fica impossível. False: texto
    # livre com títulos fixos, para perfis/provedores que escrevem bem sem schema.
    structured: bool = True


DEFAULT_SYNTHESIS_LIMITS = SynthesisLimits()


def synthesis_limits_for(profile: ModelProfile) -> SynthesisLimits:
    """Entrada maior para modelos com mais contexto; a saída é escalada na guarda do provedor."""
    base = DEFAULT_SYNTHESIS_LIMITS
    return SynthesisLimits(
        max_input_chars=profile.input(base.max_input_chars),
        max_summary_chars=profile.input(base.max_summary_chars),
    )


def format_finding(finding: dict[str, Any]) -> str:
    """Linha compacta de uma constatação verificada (sem trecho literal, para caber)."""
    location = f"{finding['file']}:{finding['line']}" if finding.get("file") else "arquivo desconhecido"
    return f"{finding['id']} [{finding['kind']}] {finding['statement']} — {location}"


def build_metadata_block(analysis: dict[str, Any], limits: SynthesisLimits) -> str:
    """Inventário determinístico, cobertura e resumos por pedaço (cortados)."""
    inventory = analysis.get("inventory", {})
    coverage = analysis.get("coverage", {})
    summary = analysis.get("summary", {})
    lines = [
        "## Inventário determinístico",
        (
            f"Linguagens: {', '.join(inventory.get('languages') or []) or 'nenhuma'} · "
            f"frameworks por nome de arquivo: {', '.join(inventory.get('frameworks') or []) or 'nenhum'} · "
            f"arquivos no inventário: {inventory.get('files', 0)} · "
            f"arquivos de teste: {inventory.get('test_files', 0)} · "
            f"listagem: {inventory.get('file_listing', 'desconhecida')}"
        ),
        (
            f"Arquivos de teste lidos nesta análise: "
            f"{(coverage.get('by_category') or {}).get('testes', {}).get('analisados', 0)} "
            f"(de {inventory.get('test_files', 0)} no inventário)"
        ),
        *(
            [f"Auditoria da suíte de testes (regras, sem modelo): {analysis['test_audit']['overview']}"]
            if analysis.get("test_audit")
            else []
        ),
        "",
        "## Cobertura da leitura",
        (
            f"Pedaços lidos: {coverage.get('chunks_analyzed', 0)} de {coverage.get('chunks_total', 0)} · "
            f"arquivos lidos por inteiro: {coverage.get('files_analyzed', 0)} de {coverage.get('files_analyzable', 0)} "
            f"analisáveis ({coverage.get('files_in_scope', 0)} no escopo) · "
            f"constatações verificadas: {summary.get('verified', 0)} · "
            f"não verificadas: {summary.get('unverified', 0)}"
        ),
    ]
    not_analyzed = coverage.get("files_not_analyzed") or []
    if not_analyzed:
        shown = ", ".join(not_analyzed[:10])
        rest = len(not_analyzed) - 10
        lines.append(f"Arquivos não lidos: {shown}" + (f" e mais {rest}" if rest > 0 else ""))
    partial = coverage.get("files_partial") or []
    if partial:
        shown = ", ".join(partial[:10])
        rest = len(partial) - 10
        lines.append(f"Arquivos lidos parcialmente: {shown}" + (f" e mais {rest}" if rest > 0 else ""))

    chunk_summaries = [s for s in analysis.get("chunk_summaries") or [] if s.get("summary")]
    if chunk_summaries:
        lines += ["", "## Resumos por pedaço"]
        for item in chunk_summaries:
            text = " ".join(str(item["summary"]).split())
            if len(text) > limits.max_summary_chars:
                text = text[: limits.max_summary_chars].rstrip() + "…"
            files = ", ".join(item.get("files") or [])
            lines.append(f"- {files}: {text}")
    return "\n".join(lines)


def build_single_input(
    analysis: dict[str, Any],
    verified: list[dict[str, Any]],
    limits: SynthesisLimits,
) -> str:
    metadata = build_metadata_block(analysis, limits)
    findings_block = "\n".join(format_finding(f) for f in verified) or "(nenhuma constatação verificada)"
    return f"{metadata}\n\n## Constatações verificadas\n{findings_block}"


def _chunk_lines(lines: list[str], budget: int) -> list[str]:
    batches: list[list[str]] = []
    current: list[str] = []
    size = 0
    for line in lines:
        cost = len(line) + (1 if current else 0)
        if current and size + cost > budget:
            batches.append(current)
            current = [line]
            size = len(line)
        else:
            current.append(line)
            size += cost
    if current:
        batches.append(current)
    return ["\n".join(batch) for batch in batches]


def split_sections(report: str) -> dict[str, str]:
    matches = list(HEADING.finditer(report))
    sections: dict[str, str] = {}
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(report)
        title = match.group(1).strip().rstrip(":")
        canonical = next((s for s in SYNTHESIS_SECTIONS if s.lower() == title.lower()), title)
        sections[canonical] = report[match.end():end].strip()
    return sections


def _finding_corpus(findings: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for f in findings:
        file = str(f.get("file") or "")
        parts.append(file)
        if file:
            parts.append(PurePosixPath(file).name)
        parts.append(str(f.get("statement") or ""))
        parts.append(str(f.get("evidence") or ""))
    return "\n".join(parts).lower()


def _extract_candidates(line: str) -> list[str]:
    """Extrai possíveis arquivos, rotas e bibliotecas/nomes de código de uma linha."""
    candidates: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        cleaned = value.strip().strip("'\".,;:()[]")
        low = cleaned.lower()
        if not cleaned or low in seen or low in GENERIC_TERMS or FINDING_CITATION.fullmatch(cleaned):
            return
        seen.add(low)
        candidates.append(cleaned)

    for match in FILE_NAME.finditer(line):
        add(match.group(0))
    for match in EXACT_CONFIG_FILES.finditer(line):
        add(match.group(0))
    for match in ROUTE_TOKEN.finditer(line):
        token = match.group(1)
        # Ignora caminhos de arquivo já capturados ou prefixos óbvios de unidade/diretório de sistema.
        if token.startswith(("/home/", "/usr/", "/etc/", "/var/", "/tmp/")):
            continue
        if "/" in token[1:] and "." in PurePosixPath(token).name:
            continue
        if any(token.lower() == c.lower() for c in candidates):
            continue
        add(token)
    for match in CODE_SPAN.finditer(line):
        span = match.group(1).strip()
        if " " in span or "\t" in span:
            continue
        if len(span) < 3 or re.fullmatch(r"[\d._-]+", span):
            continue
        if span.startswith("F-") and FINDING_CITATION.fullmatch(span):
            continue
        add(span)
    return candidates


def find_unsupported_names(
    sections: dict[str, str],
    verified_by_id: dict[str, dict[str, Any]],
    inventory: dict[str, Any],
) -> list[dict[str, str]]:
    """Avisa quando arquivo, rota ou biblioteca não aparece nas constatações citadas."""
    all_verified_corpus = _finding_corpus(list(verified_by_id.values()))
    inventory_terms = [
        str(item).lower()
        for item in [*(inventory.get("languages") or []), *(inventory.get("frameworks") or [])]
        if item
    ]
    unsupported: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for section, body in sections.items():
        if section == "Limites desta análise":
            continue
        for line in body.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            cited = [verified_by_id[cid] for cid in FINDING_CITATION.findall(stripped) if cid in verified_by_id]
            if cited:
                corpus = _finding_corpus(cited)
                reason = "não aparece nas constatações citadas"
            else:
                corpus = all_verified_corpus
                reason = "não aparece nas constatações verificadas"
            for candidate in _extract_candidates(stripped):
                low = candidate.lower()
                base = PurePosixPath(low).name if "/" in low else low
                if low in corpus or (base and base != low and base in corpus):
                    continue
                is_file_or_route = "/" in candidate or bool(FILE_NAME.fullmatch(candidate)) or bool(EXACT_CONFIG_FILES.fullmatch(candidate))
                if not is_file_or_route and any(low == term for term in inventory_terms):
                    continue
                key = (section, low)
                if key in seen:
                    continue
                seen.add(key)
                unsupported.append({"name": candidate, "section": section, "reason": reason})
    return unsupported


def find_uncited_sentences(
    sections: dict[str, str], exempt: frozenset[str] = frozenset()
) -> dict[str, list[str]]:
    """Frases sem nenhuma citação [F-…] nas seções que exigem rastreabilidade."""
    uncited: dict[str, list[str]] = {}
    for title in REQUIRED_CITATION_SECTIONS:
        if title in exempt:
            continue
        for raw in SENTENCE_SPLIT.split(sections.get(title, "")):
            sentence = raw.strip().lstrip("-*• ").strip()
            if len(sentence) >= MIN_SENTENCE_CHARS and not FINDING_CITATION.search(sentence):
                uncited.setdefault(title, []).append(sentence)
    return uncited


def check_synthesis_citations(
    report: str,
    analysis: dict[str, Any],
    exempt_sections: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Confere citações [F-...], seções obrigatórias e nomes sem base na síntese.

    ``exempt_sections``: seções escritas pelo sistema por falta de constatações
    (ex.: projeto sem riscos verificados), que não têm o que citar.
    """
    all_by_id = {f["id"]: f for f in analysis.get("findings") or [] if "id" in f}
    verified_by_id = {fid: f for fid, f in all_by_id.items() if f.get("verified")}

    cited_all = list(dict.fromkeys(FINDING_CITATION.findall(report)))
    valid_citations = [cid for cid in cited_all if cid in verified_by_id]
    unverified_citations = [cid for cid in cited_all if cid in all_by_id and not all_by_id[cid].get("verified")]
    unknown_citations = [cid for cid in cited_all if cid not in all_by_id]
    invalid_citations = unverified_citations + unknown_citations

    sections = split_sections(report)
    missing_sections = [title for title in SYNTHESIS_SECTIONS if title not in sections]
    sections_without_citations = [
        title
        for title in REQUIRED_CITATION_SECTIONS
        if title not in exempt_sections
        and not any(cid in verified_by_id for cid in FINDING_CITATION.findall(sections.get(title, "")))
    ]
    unsupported_names = find_unsupported_names(sections, verified_by_id, analysis.get("inventory") or {})
    uncited_sentences = find_uncited_sentences(sections, exempt_sections)
    tests_citing_other_kinds = [
        cid
        for cid in dict.fromkeys(FINDING_CITATION.findall(sections.get("Testes", "")))
        if cid in verified_by_id and verified_by_id[cid].get("kind") not in TEST_KINDS
    ]

    warnings: list[str] = []
    if unverified_citations:
        warnings.append("Citações a constatações não verificadas: " + ", ".join(unverified_citations))
    if unknown_citations:
        warnings.append("Citações a IDs inexistentes: " + ", ".join(unknown_citations))
    for title in sections_without_citations:
        warnings.append(f"Seção '{title}' sem nenhuma citação [F-…] válida.")
    if missing_sections:
        warnings.append("Seções ausentes na síntese: " + ", ".join(missing_sections))
    for title, items in uncited_sentences.items():
        warnings.append(f"Seção '{title}': {len(items)} frase(s) sem citação [F-…].")
    if tests_citing_other_kinds:
        warnings.append(
            "Seção 'Testes' cita constatações que não são de teste: " + ", ".join(tests_citing_other_kinds)
        )
    if unsupported_names:
        names = ", ".join(dict.fromkeys(item["name"] for item in unsupported_names[:8]))
        warnings.append(f"Nomes sem base nas constatações citadas: {names}")

    # Uma síntese só pode ser considerada válida quando, além de não citar
    # achados inválidos, também respeita a estrutura e a rastreabilidade
    # exigidas pelo prompt.
    citations_valid = not (
        invalid_citations
        or missing_sections
        or sections_without_citations
        or unsupported_names
    )

    return {
        "citations_total": len(cited_all),
        "valid_citations": valid_citations,
        "unverified_citations": unverified_citations,
        "unknown_citations": unknown_citations,
        "invalid_citations": invalid_citations,
        "citations_valid": citations_valid,
        "missing_sections": missing_sections,
        "sections_without_citations": sections_without_citations,
        "unsupported_names": unsupported_names,
        # Avisos de rastreabilidade: não invalidam a síntese, mas apontam o que conferir.
        "uncited_sentences": uncited_sentences,
        "tests_citing_other_kinds": tests_citing_other_kinds,
        "warnings": warnings,
    }


def _fit_final_context(
    analysis: dict[str, Any],
    group_summaries: list[tuple[str, str]],
    limits: SynthesisLimits,
) -> str:
    """Monta a entrada da síntese final respeitando ``max_input_chars``."""
    groups_block = "\n\n".join(f"### {label}\n{text.strip()}" for label, text in group_summaries if text.strip())
    metadata = build_metadata_block(analysis, limits)
    full = f"{metadata}\n\n## Resumos por grupo (já com citações)\n{groups_block}"
    if len(full) <= limits.max_input_chars:
        return full

    # Corta primeiro os resumos por pedaço (os grupos já concentram os achados verificados).
    reduced_analysis = {**analysis, "chunk_summaries": []}
    metadata = build_metadata_block(reduced_analysis, limits)
    combined = f"{metadata}\n\n## Resumos por grupo (já com citações)\n{groups_block}"
    if len(combined) <= limits.max_input_chars:
        return combined

    available = max(400, limits.max_input_chars - len(metadata) - 60)
    return f"{metadata}\n\n## Resumos por grupo (já com citações)\n{groups_block[:available].rstrip()}…"


async def run_synthesis(
    analysis: dict[str, Any],
    limits: SynthesisLimits = DEFAULT_SYNTHESIS_LIMITS,
) -> dict[str, Any]:
    """Gera a síntese final a partir das constatações verificadas já salvas."""
    if limits.structured:
        # Import tardio: o módulo estruturado reaproveita as funções deste.
        from app.project_analysis.structured_synthesis import run_structured_synthesis

        return await run_structured_synthesis(analysis, limits)
    started = perf_counter()
    verified = [f for f in analysis.get("findings") or [] if f.get("verified")]
    single_input = build_single_input(analysis, verified, limits)

    calls = 0
    if len(single_input) <= limits.max_input_chars:
        mode = "single"
        report = await project_analyst.synthesize(
            context_text=single_input,
            max_output_tokens=limits.max_output_tokens,
        )
        calls = 1
    else:
        mode = "two_level"
        group_summaries: list[tuple[str, str]] = []
        for _, label, kinds in SYNTHESIS_GROUPS:
            items = [f for f in verified if f.get("kind") in kinds]
            if not items:
                continue
            lines = [format_finding(f) for f in items]
            batches = _chunk_lines(lines, limits.max_input_chars)
            parts: list[str] = []
            for batch in batches:
                part = await project_analyst.synthesize_group(
                    group_label=label,
                    context_text=batch,
                    max_output_tokens=limits.group_max_output_tokens,
                )
                calls += 1
                parts.append(part.strip())
            group_summaries.append((label, "\n".join(parts)))
        final_context = _fit_final_context(analysis, group_summaries, limits)
        report = await project_analyst.synthesize(
            context_text=final_context,
            max_output_tokens=limits.max_output_tokens,
        )
        calls += 1

    report = report.strip()
    if not report:
        raise ValueError("Síntese vazia devolvida pelo modelo.")
    sections = split_sections(report)
    citation_check = check_synthesis_citations(report, analysis)
    return {
        "report": report,
        "sections": sections,
        "citation_check": citation_check,
        "mode": mode,
        "calls": calls,
        "warnings": citation_check["warnings"],
        "model": get_llm_provider().model,
        "llm": describe_llm(),
        "duration_seconds": round(perf_counter() - started, 3),
    }
