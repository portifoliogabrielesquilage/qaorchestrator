import re

from pydantic import BaseModel, Field

EVIDENCE_ID_PATTERN = re.compile(r"\bEV-[0-9a-f]{12}\b")


class QAAnalysisStructured(BaseModel):
    summary: str = ""
    problems: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    test_scenarios: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    investigations: list[str] = Field(default_factory=list)
    evidence_references: list[str] = Field(default_factory=list)
    raw_text: str


def parse_qa_analysis(text: str) -> QAAnalysisStructured:
    sections = {
        "resumo da análise": "summary",
        "problemas identificados": "problems",
        "riscos de qualidade": "risks",
        "cenários de teste recomendados": "test_scenarios",
        "recomendações": "recommendations",
        "informações que precisam ser investigadas": "investigations",
    }
    parsed: dict[str, str | list[str]] = {
        key: ("" if key == "summary" else []) for key in sections.values()
    }
    current: str | None = None

    for line in text.splitlines():
        if line.startswith("## "):
            current = sections.get(line[3:].strip().casefold())
            continue
        if current is None:
            continue
        content = line.strip()
        if not content:
            continue
        if current == "summary":
            parsed[current] = f"{parsed[current]} {content}".strip()
        else:
            item = content.removeprefix("- ").strip()
            if item:
                parsed[current].append(item)  # type: ignore[union-attr]

    references = list(dict.fromkeys(EVIDENCE_ID_PATTERN.findall(text)))
    return QAAnalysisStructured(**parsed, evidence_references=references, raw_text=text)
