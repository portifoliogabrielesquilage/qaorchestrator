"""Testes gerados pelo Automation Engineer (AP-b7032ef059c7) a partir de TD-cccd6223e66c.

Casos: TC-005, TC-008, TC-015. Framework: pytest.
Código gerado por modelo de linguagem e NÃO executado: revise antes de aplicar.
"""


import pytest
from app.core.metrics import Metrics
from unittest.mock import MagicMock


def test_tc_005(tmp_path):
    """TC-005 (borda): Borda: primeiro uso de start

Esperado: primeiro chamado retorna valor válido"""
    metrics = Metrics()
    start_time = metrics.start()
    assert metrics.requests_total == 1
    assert isinstance(start_time, float)
    assert start_time >= 0


def test_tc_008(tmp_path):
    """TC-008 (negativo): Entrada inválida: started_at como string

Esperado: Exceção TypeError ao passar started_at como string"""
    metrics = Metrics()
    with pytest.raises(TypeError):
        metrics.finish(started_at='abc', success=True)


def test_tc_015(tmp_path):
    """TC-015 (borda): Borda: requests_total zero

Esperado: {..."analysis_average_duration_seconds": 0.0}"""
    metrics = Metrics()
    result = metrics.snapshot()
    assert result['analysis_average_duration_seconds'] == 0.0
