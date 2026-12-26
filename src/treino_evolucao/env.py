"""Carrega o .env da raiz do projeto para os.environ (só stdlib).

Valores já definidos no ambiente têm prioridade sobre o arquivo.
"""

import os
from pathlib import Path

# Raiz do projeto (onde ficam .env, data/, reports/, examples/ e supabase/).
# Com o pacote em src/treino_evolucao/, é dois níveis acima deste arquivo;
# TREINO_ROOT sobrescreve, por exemplo numa instalação fora do checkout.
ROOT = Path(os.environ.get("TREINO_ROOT") or Path(__file__).resolve().parents[2])


def load_env() -> None:
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def aliases_file() -> Path:
    """CSV de nomes canônicos; EXERCISE_ALIASES_FILE no .env sobrescreve.

    O padrão é o arquivo do repositório, só com exemplos fictícios. Caminho configurado
    que não existe é erro na leitura: nunca cai no exemplo em silêncio.
    """
    load_env()
    return Path(os.environ.get("EXERCISE_ALIASES_FILE") or ROOT / "exercise_aliases.csv")
