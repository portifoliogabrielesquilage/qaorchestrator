"""Conferência determinística das afirmações do modelo contra o texto mostrado a ele.

Uma afirmação só é "verificada" se o trecho citado existe, literalmente, no
arquivo e perto da linha citada. O que não se confirma não é apagado: fica
marcado como "não verificado", com o motivo.
"""

import re
from typing import Any

from app.project_analysis.chunking import Chunk

LINE_TOLERANCE = 2
MIN_EVIDENCE_CHARS = 4
# Número de linha copiado junto ("45: cp .env.example .env"), em qualquer linha do trecho.
LINE_NUMBER_PREFIX = re.compile(r"(?m)^\s*\d+:\s?")
# Marcação que o modelo costuma descartar ao copiar (negrito, itálico, código em Markdown).
MARKDOWN_MARKS = re.compile(r"[*_`]+")
TRAILING_ELLIPSIS = re.compile(r"\s*(?:…|\.\.\.)\s*$")


def normalize(text: str) -> str:
    """Compara conteúdo, não formatação: ignora Markdown, aspas nas pontas e espaços repetidos."""
    text = text.replace("\\n", " ").replace("\\t", " ")
    text = MARKDOWN_MARKS.sub("", text)
    return " ".join(text.split()).strip("'\" ").lower()


def compact(text: str) -> str:
    """Sem nenhum espaço: para trechos de várias linhas juntados com outra indentação."""
    return "".join(normalize(text).split())


def verify_finding(finding: dict[str, Any], chunk: Chunk) -> dict[str, Any]:
    """Devolve o achado com ``verified``, ``verification`` e a linha conferida."""
    file = str(finding.get("file") or "")
    evidence = LINE_NUMBER_PREFIX.sub("", str(finding.get("evidence") or ""))
    # Linhas longas são mostradas cortadas com "…"; o modelo às vezes copia o corte.
    wanted = normalize(TRAILING_ELLIPSIS.sub("", evidence))
    result = {**finding, "evidence": evidence.strip(), "verified": False}
    try:
        line = int(finding.get("line"))
    except (TypeError, ValueError):
        line = 0
    result["line"] = line

    segments = [s for s in chunk.segments if s.file == file]
    if not segments:
        return {**result, "verification": "arquivo não estava no trecho analisado"}
    if len(wanted) < MIN_EVIDENCE_CHARS:
        return {**result, "verification": "sem trecho literal para conferir"}

    candidates: list[tuple[int, int]] = []  # (distância da linha citada, linha real)
    for segment in segments:
        for offset, text in enumerate(segment.lines):
            if wanted in normalize(text):
                real = segment.start + offset
                candidates.append((abs(real - line), real))
    if not candidates:
        # Trecho que atravessa linhas: confere no bloco inteiro do arquivo, sem espaços.
        wanted_compact = compact(wanted)
        for segment in segments:
            if wanted_compact in compact(" ".join(segment.lines)):
                return {**result, "verified": True, "verification": "trecho confere (várias linhas)"}
        return {**result, "verification": "trecho não encontrado no arquivo"}

    distance, real = min(candidates)
    if distance == 0:
        return {**result, "verified": True, "verification": "confere"}
    note = "confere, linha ajustada" if distance <= LINE_TOLERANCE else "confere em outra linha do arquivo"
    return {**result, "line": real, "cited_line": line, "verified": True, "verification": note}
