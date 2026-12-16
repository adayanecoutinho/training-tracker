"""Define a senha de um papel só leitura (`treino setup mcp-role | painel-role`).

Usa a conexão de administração (DATABASE_URL) e a senha de TREINO_MCP_PASSWORD
(papel treino_mcp) ou TREINO_PAINEL_PASSWORD (papel treino_painel, ADR 0015).
A senha nunca é impressa nem gravada no repositório.
"""

import os

from psycopg import sql

from .db import connect

ROLE = "treino_mcp"
PASSWORD_VAR = "TREINO_MCP_PASSWORD"


def set_password(role, password_var):
    password = os.environ.get(password_var, "")
    if len(password) < 16:
        raise SystemExit(f"Defina {password_var} com pelo menos 16 caracteres.")
    with connect() as conn:
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        if not exists:
            raise SystemExit(f"Papel {role} não existe; rode `treino init-db` antes.")
        conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(
            sql.Identifier(role), sql.Literal(password)))
    print(f"Senha do papel {role} definida.")
    return 0


def main(argv=None):
    return set_password(ROLE, PASSWORD_VAR)


if __name__ == "__main__":
    raise SystemExit(main())
