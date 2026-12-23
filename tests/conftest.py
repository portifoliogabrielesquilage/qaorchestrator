"""Configuração de testes: banco SQLite temporário e token de aprovação de teste.

Variáveis de ambiente têm precedência sobre o .env, e precisam ser definidas
antes de importar a aplicação.
"""

import os
import tempfile

_TEST_DATA_DIR = tempfile.mkdtemp(prefix="qa-orchestrator-tests-")
os.environ["AUDIT_DB_PATH"] = os.path.join(_TEST_DATA_DIR, "audit.db")
os.environ["APPROVAL_TOKEN"] = "test-approval-token"
os.environ["EXECUTION_TIMEOUT_SECONDS"] = "60"
# Testes não consultam o Ollama para escolher o perfil: usam os valores calibrados do 4B.
os.environ["LLM_PROFILE"] = "pequeno"
