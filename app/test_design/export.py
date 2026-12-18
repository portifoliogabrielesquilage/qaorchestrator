"""Exportação de desenhos de teste em Markdown."""

from typing import Any

from app.test_design.service import CASE_STATUS

TYPE_LABEL = {"positivo": "Positivo", "negativo": "Negativo", "borda": "Borda", "seguranca": "Segurança"}


def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def to_markdown(design: dict[str, Any]) -> str:
    s = design["summary"]
    lines = [
        f"# Casos de teste — {design['id']}",
        "",
        f"- **Repositório:** `{design['repository_path']}`",
        f"- **Gerado em:** {design['created_at']} por {design['requested_by']}",
        f"- **Status:** {design['status']} · **Modelo:** {design.get('model') or '—'}"
        f" · **Modo:** {design.get('options', {}).get('mode', 'batch')}",
        f"- **Unidades:** {s['units_selected']} de {s['units_found']} encontradas"
        f" · **Casos:** {s['cases']} · **Rejeitados:** {s['rejected_cases']}",
        "",
        f"> {design['source_note']}",
        "",
    ]
    if design["batch_errors"]:
        lines += ["## Falhas de geração", ""]
        lines += [
            f"- Chamada {e['batch']} ({', '.join(e['unit_ids'])}"
            + (f", {e['case_type']}" if e.get("case_type") else "") + f"): {e['error']}"
            for e in design["batch_errors"]
        ]
        lines.append("")
    if design.get("batch_warnings"):
        lines += ["## Avisos de geração", ""]
        lines += [
            f"- Chamada {w['batch']} ({', '.join(w['unit_ids'])}"
            + (f", {w['case_type']}" if w.get("case_type") else "") + f"): {w['warning']}"
            for w in design["batch_warnings"]
        ]
        lines.append("")
    if design["gaps"]:
        lines += ["## Lacunas", ""]
        lines += [f"- `{g['unit_id']}`: {g['gap']}" for g in design["gaps"]]
        lines.append("")

    cases_by_unit: dict[str, list[dict[str, Any]]] = {}
    for case in design["cases"]:
        cases_by_unit.setdefault(case["unit_id"], []).append(case)

    for unit in design["units"]:
        target = unit["route"] or unit["symbol"]
        lines += [
            f"## {unit['id']} — `{target}`",
            "",
            f"`{unit['file']}:{unit['line_start']}-{unit['line_end']}` · `{_cell(unit['signature'])}`",
            "",
            "Testes existentes que mencionam a unidade: "
            + (", ".join(f"`{t}`" for t in unit["existing_test_references"]) or "nenhum"),
            "",
        ]
        unit_cases = cases_by_unit.get(unit["id"], [])
        if not unit_cases:
            lines += ["_Nenhum caso proposto._", ""]
            continue
        lines += ["| ID | Tipo | Prioridade | Título |", "|---|---|---|---|"]
        lines += [
            f"| {c['id']} | {TYPE_LABEL[c['type']]} | {c['priority']} | {_cell(c['title'])} |"
            for c in unit_cases
        ]
        lines.append("")
        for c in unit_cases:
            lines += [f"### {c['id']} — {c['title']}", ""]
            if c["preconditions"]:
                lines += ["**Pré-condições:**", ""] + [f"- {p}" for p in c["preconditions"]] + [""]
            lines += ["**Passos:**", ""] + [f"{i}. {step}" for i, step in enumerate(c["steps"], 1)] + [""]
            if c["test_data"]:
                lines += ["**Dados:**", ""] + [f"- {d}" for d in c["test_data"]] + [""]
            lines += [f"**Resultado esperado:** {c['expected_result']}", "", f"_Status: {c.get('status', CASE_STATUS)}_", ""]
    return "\n".join(lines).rstrip() + "\n"
