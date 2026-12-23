"""Perfis por modelo: quanto cada agente pode ler e escrever numa chamada.

Os limites de cada agente continuam no próprio agente, calibrados para o
modelo pequeno (``qwen3:4b-instruct`` em CPU, contexto de 4.096 tokens). O
perfil só multiplica esses valores: entrada (trechos, pedaços), saída
(``max_output_tokens``), lotes e timeout, e define o ``num_ctx`` do Ollama.

O perfil ``pequeno`` tem todos os fatores em 1 e não envia ``num_ctx``: com
ele o comportamento é exatamente o de antes dos perfis.

``LLM_PROFILE=auto`` escolhe pelo tamanho do modelo que o provedor informa
(no Ollama, ``/api/show``) e desce um nível se o contexto máximo do modelo
não comportar o ``num_ctx`` do perfil. Sem informação, usa ``pequeno``.
"""

import re
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class ModelProfile:
    name: str
    # Contexto pedido ao Ollama (options.num_ctx); None = padrão do servidor.
    num_ctx: int | None
    input_scale: float
    output_scale: float
    batch_scale: float
    timeout_scale: float
    findings_per_chunk: int

    def input(self, base: int) -> int:
        """Limite de entrada (caracteres, bytes, linhas) ajustado ao perfil."""
        return max(1, int(base * self.input_scale))

    def output(self, base: int | None) -> int | None:
        return None if base is None else max(1, int(base * self.output_scale))

    def batch(self, base: int) -> int:
        return max(1, round(base * self.batch_scale))

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


PROFILES: dict[str, ModelProfile] = {
    # Valores atuais, calibrados com qwen3:4b-instruct em CPU.
    "pequeno": ModelProfile("pequeno", None, 1.0, 1.0, 1.0, 1.0, 6),
    # 7B–13B: o dobro do contexto, lê o dobro por chamada.
    "medio": ModelProfile("medio", 8_192, 2.0, 1.5, 2.0, 1.5, 8),
    # 14B ou mais: arquivos e funções inteiros sem cortes que escondem validações.
    "grande": ModelProfile("grande", 16_384, 4.0, 2.0, 3.0, 2.0, 10),
}
PROFILE_ORDER = ("pequeno", "medio", "grande")
DEFAULT_PROFILE = PROFILES["pequeno"]
MEDIUM_MIN_BILLIONS = 7.0
LARGE_MIN_BILLIONS = 13.5
PARAMETER_SIZE = re.compile(r"^\s*([\d.]+)\s*([KMBT])\s*$", re.IGNORECASE)
UNITS = {"K": 1e-6, "M": 1e-3, "B": 1.0, "T": 1e3}


def parse_parameter_size(value: Any) -> float | None:
    """'4.0B' → 4.0; '494.03M' → 0.494 (bilhões de parâmetros)."""
    match = PARAMETER_SIZE.match(str(value or ""))
    if not match:
        return None
    return float(match.group(1)) * UNITS[match.group(2).upper()]


def choose_profile(capacity: dict[str, Any] | None) -> tuple[ModelProfile, str]:
    """Perfil automático a partir do tamanho e do contexto máximo do modelo."""
    if not capacity:
        return DEFAULT_PROFILE, "capacidade do modelo desconhecida; perfil conservador"
    billions = capacity.get("parameters_billions")
    if billions is None:
        return DEFAULT_PROFILE, "tamanho do modelo desconhecido; perfil conservador"
    if billions >= LARGE_MIN_BILLIONS:
        name = "grande"
    elif billions >= MEDIUM_MIN_BILLIONS:
        name = "medio"
    else:
        name = "pequeno"
    reason = f"modelo de {billions:g}B parâmetros"
    max_context = capacity.get("context_length")
    while name != "pequeno" and max_context and PROFILES[name].num_ctx and max_context < PROFILES[name].num_ctx:
        name = PROFILE_ORDER[PROFILE_ORDER.index(name) - 1]
        reason += f"; contexto máximo de {max_context} tokens"
    return PROFILES[name], reason


def resolve_profile(setting: str, capacity: dict[str, Any] | None) -> tuple[ModelProfile, str, str]:
    """(perfil, origem, motivo). ``setting`` é o valor de LLM_PROFILE."""
    name = (setting or "auto").strip().lower()
    if name != "auto":
        if name not in PROFILES:
            raise ValueError(
                f"LLM_PROFILE inválido: {setting!r}. Use auto, {', '.join(PROFILE_ORDER)}."
            )
        return PROFILES[name], "configurado", "definido em LLM_PROFILE"
    profile, reason = choose_profile(capacity)
    return profile, "automatico", reason
