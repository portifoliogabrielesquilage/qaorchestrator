"""Síntese estruturada do Project Analyst: o modelo escreve itens, o sistema monta e confere.

Cada item é uma frase com as citações ``F-…`` que a sustentam, restritas por
JSON Schema aos IDs verificados daquela chamada. O que o sistema já sabe
(cobertura, seções sem constatações) é escrito sem o modelo. Riscos cujas
citações já estão contidas em outro risco mais prioritário são descartados.
"""

import json
from time import perf_counter
from typing import Any

from app.agents.project_analyst import STRUCTURED_PARTS, SYNTHESIS_PRIORITIES, project_analyst
from app.core.llm import describe_llm, get_llm_provider
from app.project_analysis.synthesis import (
    SynthesisLimits,
    _chunk_lines,
    build_metadata_block,
    check_synthesis_citations,
    format_finding,
    split_sections,
)

# Que tipos de constatação alimentam cada parte.
PART_KINDS: dict[str, tuple[str, ...]] = {
    "stack": ("linguagem", "framework", "dependencia"),
    "arquitetura": ("componente", "configuracao"),
    "testes": ("teste",),
    "documentacao": ("documentacao",),
    "riscos": ("risco",),
    "recomendacoes": ("risco",),
}
# Chamadas por grupo quando tudo não cabe numa só (mesmos grupos da síntese em texto).
GROUP_PARTS: tuple[tuple[str, ...], ...] = (
    ("riscos", "recomendacoes"),
    ("arquitetura",),
    ("stack",),
    ("testes", "documentacao"),
)
PRIORITY_LABELS = {"alta": "Alta", "media": "Média", "baixa": "Baixa"}
LIST_PARTS = ("stack", "arquitetura", "testes", "documentacao")


def _cite(ids: list[str]) -> str:
    return f"[{', '.join(ids)}]" if ids else ""


def _sentence(statement: str, citations: list[str]) -> str:
    text = " ".join(str(statement).split()).rstrip(" .;")
    if not text:
        return ""
    cite = _cite(citations)
    return f"{text} {cite}." if cite else f"{text}."


def _clean_items(raw: Any, allowed: set[str]) -> list[dict[str, Any]]:
    """Normaliza itens; citações fora do permitido ficam (a conferência as aponta)."""
    items = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not str(item.get("statement") or "").strip():
            continue
        citations = [str(c) for c in item.get("citations") or [] if isinstance(c, str)]
        items.append({**item, "citations": list(dict.fromkeys(citations))})
    return items


def _dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    unique = []
    for item in items:
        key = " ".join(item["statement"].lower().split())
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def merge_risks(risks: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Ordena por prioridade e descarta riscos já cobertos por outro mais prioritário."""
    order = {p: i for i, p in enumerate(SYNTHESIS_PRIORITIES)}
    ranked = sorted(
        risks,
        key=lambda r: (order.get(r.get("priority"), len(order)), -len(r["citations"])),
    )
    kept: list[dict[str, Any]] = []
    for risk in ranked:
        cited = set(risk["citations"])
        if cited and any(cited <= set(other["citations"]) for other in kept):
            continue
        kept.append(risk)
    return kept, len(risks) - len(kept)


def limits_text(analysis: dict[str, Any]) -> str:
    coverage = analysis.get("coverage") or {}
    summary = analysis.get("summary") or {}
    inventory = analysis.get("inventory") or {}
    tests_read = (coverage.get("by_category") or {}).get("testes", {}).get("analisados", 0)
    lines = [
        f"- Pedaços lidos: {coverage.get('chunks_analyzed', 0)} de {coverage.get('chunks_total', 0)}; "
        f"arquivos lidos por inteiro: {coverage.get('files_analyzed', 0)} de "
        f"{coverage.get('files_analyzable', 0)} analisáveis ({coverage.get('files_in_scope', 0)} no escopo).",
        f"- Constatações verificadas usadas: {summary.get('verified', 0)}; não verificadas "
        f"(fora desta síntese, conferir à mão): {summary.get('unverified', 0)}.",
        f"- Arquivos de teste lidos pelo modelo: {tests_read} de {inventory.get('test_files', 0)} no inventário.",
    ]
    if analysis.get("test_audit"):
        lines.append(f"- Auditoria da suíte de testes (regras, sem modelo): {analysis['test_audit']['overview']}.")
        lines.append("- Referência a uma unidade num teste não é cobertura de linhas; nenhum teste foi executado.")
    not_analyzed = coverage.get("files_not_analyzed") or []
    if not_analyzed:
        rest = len(not_analyzed) - 10
        lines.append(
            "- Arquivos não lidos: " + ", ".join(not_analyzed[:10]) + (f" e mais {rest}." if rest > 0 else ".")
        )
    partial = coverage.get("files_partial") or []
    if partial:
        lines.append("- Arquivos lidos parcialmente: " + ", ".join(partial[:10]) + ".")
    lines.append("- Síntese gerada pelo modelo a partir das constatações; nada foi executado.")
    return "\n".join(lines)


def empty_part_text(part: str, analysis: dict[str, Any]) -> str:
    if part == "testes" and analysis.get("test_audit"):
        return f"A auditoria por regras não apontou problemas: {analysis['test_audit']['overview']}."
    if part == "testes":
        coverage = analysis.get("coverage") or {}
        tests_read = (coverage.get("by_category") or {}).get("testes", {}).get("analisados", 0)
        if not tests_read:
            total = (analysis.get("inventory") or {}).get("test_files", 0)
            return (
                f"Nenhum arquivo de teste foi lido nesta análise ({total} no inventário); "
                "nada se conclui sobre a cobertura."
            )
    if part == "riscos":
        return "Nenhum risco entre as constatações verificadas."
    if part == "recomendacoes":
        return "Sem recomendações: nenhum risco verificado."
    return "Nenhuma constatação verificada sobre este tema."


def render_structured(parts: dict[str, list[dict[str, Any]]], analysis: dict[str, Any]) -> str:
    lines: list[str] = []
    for part, title in STRUCTURED_PARTS.items():
        lines += [f"## {title}", ""]
        items = parts.get(part) or []
        if not items:
            lines += [empty_part_text(part, analysis), ""]
            continue
        if part == "visao_geral":
            lines.append(" ".join(_sentence(i["statement"], i["citations"]) for i in items))
        elif part == "riscos":
            for risk in items:
                label = PRIORITY_LABELS.get(risk.get("priority"), "Sem prioridade")
                confirm = " *(a confirmar)*" if risk.get("to_confirm") else ""
                justification = " ".join(str(risk.get("justification") or "").split()).rstrip(" .")
                body = risk["statement"].strip().rstrip(" .")
                if justification:
                    body += f" — {justification}"
                lines.append(f"- **{label}**{confirm}: {_sentence(body, risk['citations'])}")
        elif part == "recomendacoes":
            lines += [f"- Recomendado, não executado: {_sentence(i['statement'], i['citations'])}" for i in items]
        else:
            lines += [f"- {_sentence(i['statement'], i['citations'])}" for i in items]
        lines.append("")
    lines += ["## Limites desta análise", "", limits_text(analysis)]
    return "\n".join(lines).strip()


def _parse(raw: str) -> dict[str, Any]:
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("a resposta não é um objeto JSON")
    return data


async def _call(
    parts: list[str],
    findings: list[dict[str, Any]],
    context_text: str,
    max_output_tokens: int,
    warnings: list[str],
) -> dict[str, list[dict[str, Any]]]:
    """Uma chamada estruturada; resposta inválida vira aviso, não derruba a síntese."""
    ids = [f["id"] for f in findings]
    raw = await project_analyst.synthesize_structured(
        parts=parts, citation_ids=ids, context_text=context_text, max_output_tokens=max_output_tokens
    )
    try:
        data = _parse(raw)
    except (ValueError, json.JSONDecodeError) as error:
        warnings.append(f"Resposta inválida para {', '.join(parts)}: {str(error)[:120]}")
        return {}
    allowed = set(ids)
    return {part: _clean_items(data.get(part), allowed) for part in parts}


async def run_structured_synthesis(analysis: dict[str, Any], limits: SynthesisLimits) -> dict[str, Any]:
    started = perf_counter()
    verified = [f for f in analysis.get("findings") or [] if f.get("verified")]
    warnings: list[str] = []
    collected: dict[str, list[dict[str, Any]]] = {part: [] for part in STRUCTURED_PARTS}
    calls = 0

    def kinds_present(part: str) -> list[dict[str, Any]]:
        return [f for f in verified if f.get("kind") in PART_KINDS[part]]

    metadata = build_metadata_block(analysis, limits)
    findings_block = "\n".join(format_finding(f) for f in verified)
    single_input = f"{metadata}\n\n## Constatações verificadas\n{findings_block}"

    if not verified:
        mode = "structured_empty"
    elif len(single_input) <= limits.max_input_chars:
        mode = "structured_single"
        parts = ["visao_geral"] + [p for p in STRUCTURED_PARTS if p != "visao_geral" and kinds_present(p)]
        result = await _call(parts, verified, single_input, limits.max_output_tokens, warnings)
        calls += 1
        for part, items in result.items():
            collected[part] += items
    else:
        mode = "structured_groups"
        for group in GROUP_PARTS:
            parts = [p for p in group if kinds_present(p)]
            if not parts:
                continue
            items = list({f["id"]: f for p in parts for f in kinds_present(p)}.values())
            for batch in _chunk_lines([format_finding(f) for f in items], limits.max_input_chars):
                batch_ids = {line.split(" ", 1)[0] for line in batch.splitlines()}
                batch_findings = [f for f in items if f["id"] in batch_ids]
                result = await _call(parts, batch_findings, batch, limits.group_max_output_tokens, warnings)
                calls += 1
                for part, part_items in result.items():
                    collected[part] += part_items

        # Visão geral a partir do que já foi escrito (com citações), cabendo no teto.
        written = [
            f"- {_sentence(i['statement'], i['citations'])}"
            for part in ("arquitetura", "stack", "documentacao", "riscos")
            for i in collected[part]
        ]
        overview_ids = list(dict.fromkeys(c for part in collected.values() for i in part for c in i["citations"]))
        overview_findings = [f for f in verified if f["id"] in overview_ids] or verified
        base = build_metadata_block({**analysis, "chunk_summaries": []}, limits)
        context = f"{base}\n\n## Itens já escritos\n" + "\n".join(written)
        if len(context) > limits.max_input_chars:
            context = context[: limits.max_input_chars].rstrip() + "…"
        result = await _call(["visao_geral"], overview_findings, context, limits.group_max_output_tokens, warnings)
        calls += 1
        collected["visao_geral"] += result.get("visao_geral", [])

    for part in collected:
        collected[part] = _dedupe(collected[part])
    collected["riscos"], merged = merge_risks(collected["riscos"])
    if merged:
        warnings.append(f"{merged} risco(s) repetido(s) descartado(s): citações já cobertas por outro risco.")

    report = render_structured(collected, analysis)
    exempt = frozenset(STRUCTURED_PARTS[part] for part, items in collected.items() if not items)
    citation_check = check_synthesis_citations(report, analysis, exempt)
    return {
        "report": report,
        "sections": split_sections(report),
        "items": collected,
        "citation_check": citation_check,
        "mode": mode,
        "calls": calls,
        "warnings": citation_check["warnings"] + warnings,
        "model": get_llm_provider().model,
        "llm": describe_llm(),
        "duration_seconds": round(perf_counter() - started, 3),
    }
