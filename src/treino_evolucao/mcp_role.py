"""Define a senha do papel só leitura do MCP (`treino setup mcp-role`).

Usa a conexão de administração (DATABASE_URL) e a senha de TREINO_MCP_PASSWORD.
A senha nunca é impressa nem gravada no repositório.
"""

import os

from psycopg import sql

from .db import connect

ROLE = "treino_mcp"
PASSWORD_VAR = "TREINO_MCP_PASSWORD"


def main(argv=None):
    password = os.environ.get(PASSWORD_VAR, "")
    if len(password) < 16:
        raise SystemExit(f"Defina {PASSWORD_VAR} com pelo menos 16 caracteres.")
    with connect() as conn:
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ROLE,)).fetchone()
        if not exists:
            raise SystemExit(f"Papel {ROLE} não existe; rode `treino init-db` antes.")
        conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(
            sql.Identifier(ROLE), sql.Literal(password)))
    print(f"Senha do papel {ROLE} definida.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
