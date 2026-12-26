"""Define a senha do papel dos syncs e do relatório (`treino setup sync-role`, ADR 0017).

Usa a conexão de administração (DATABASE_URL) e a senha de TREINO_SYNC_PASSWORD. A
senha vai ao servidor já como verificador SCRAM: um ALTER ROLE que falha grava o
comando inteiro no log do servidor, e a senha em texto puro ficaria lá.
"""

import os

from psycopg import sql

from .db import connect

ROLE = "treino_sync"
PASSWORD_VAR = "TREINO_SYNC_PASSWORD"


def main(argv=None):
    password = os.environ.get(PASSWORD_VAR, "")
    if len(password) < 16:
        raise SystemExit(f"Defina {PASSWORD_VAR} com pelo menos 16 caracteres.")
    with connect() as conn:
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ROLE,)).fetchone()
        if not exists:
            raise SystemExit(f"Papel {ROLE} não existe; aplique as migrations antes.")
        # Algoritmo fixo: sem ele, a libpq usa o password_encryption do servidor, que pode ser md5.
        verifier = conn.pgconn.encrypt_password(
            password.encode("utf-8"), ROLE.encode("ascii"), b"scram-sha-256").decode("ascii")
        conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(
            sql.Identifier(ROLE), sql.Literal(verifier)))
    print(f"Senha do papel {ROLE} definida.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
