from app.schemas.qa_analysis import parse_qa_analysis


def test_parse_qa_analysis_sections() -> None:
    result = parse_qa_analysis(
        """## Resumo da análise
Resumo curto.

## Riscos de qualidade
- Risco a investigar: exemplo.

## Recomendações
- Recomendado, não executado: revisar.
"""
    )

    assert result.summary == "Resumo curto."
    assert result.risks == ["Risco a investigar: exemplo."]
    assert result.recommendations == ["Recomendado, não executado: revisar."]


def test_qa_analyst_prompt_has_no_example_specific_rules() -> None:
    from app.agents.qa_analyst import QAAnalyst

    prompt = QAAnalyst.SYSTEM_PROMPT.casefold()
    for leftover in ("três funcionalidades", "recuperação de senha", "e-mail, link"):
        assert leftover not in prompt
    assert "explicitamente informados no contexto" in prompt
