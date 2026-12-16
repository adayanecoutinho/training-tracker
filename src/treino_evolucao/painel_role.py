"""Define a senha do papel só leitura do painel (`treino setup painel-role`, ADR 0015).

Mesmo caminho do `treino setup mcp-role`, com TREINO_PAINEL_PASSWORD.
"""

from .mcp_role import set_password

ROLE = "treino_painel"
PASSWORD_VAR = "TREINO_PAINEL_PASSWORD"


def main(argv=None):
    return set_password(ROLE, PASSWORD_VAR)


if __name__ == "__main__":
    raise SystemExit(main())
